"""Batch and resume orchestration; completed author files are the source of truth."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from .api import (
    AllowanceError,
    AuthenticationError,
    CollectionError,
    OpenAlexClient,
    QueryError,
    RateLimitError,
    load_api_keys,
)
from .storage import Collection, write_json, writer_lock


@dataclass
class Options:
    output_dir: Path
    authors_path: Path | None = None
    env_file: Path = Path(".env")
    as_of: date | None = None
    years: int | None = None
    max_works: int | None = None
    start: int = 1
    end: int | None = None
    max_new_authors: int | None = None
    export_only: bool = False


def collect(options: Options, client: OpenAlexClient | None = None) -> dict:
    if options.max_new_authors is not None and options.max_new_authors < 1:
        raise ValueError("max-new-authors must be positive")
    with writer_lock(options.output_dir):
        print("Opening author index and saved collection...", flush=True)
        state = Collection.open(options.output_dir, options.authors_path, as_of=options.as_of,
                                years=options.years, max_works=options.max_works)
        total = len(state.authors)
        end = options.end if options.end is not None else total
        if not 1 <= options.start <= end <= total:
            raise ValueError(f"Author range must satisfy 1 <= start <= end <= {total}")
        selected = state.authors[options.start - 1:end]
        done = state.completed()
        initial_done = len(done)
        range_done = sum(a["id"].split("/")[-1] in done for a in selected)
        new_count = attempts = consecutive_failures = 0
        failures = []
        status, stop_reason = "running", None
        global_position, range_position = 0, options.start - 1

        def checkpoint() -> dict:
            nonlocal global_position, range_position
            while global_position < total and state.authors[global_position]["id"].split("/")[-1] in done:
                global_position += 1
            while range_position < end and state.authors[range_position]["id"].split("/")[-1] in done:
                range_position += 1
            result = {
                "schema_version": 1, "collection_id": state.manifest["collection_id"],
                "updated_at": datetime.now(timezone.utc).isoformat(), "status": status,
                "policy": state.policy.to_dict(), "authors_total": total,
                "total_completed": len(done), "remaining_total": total - len(done),
                "collection_complete": len(done) == total,
                "requested_range": {"start": options.start, "end": end},
                "completed_in_range": range_done, "remaining_in_range": len(selected) - range_done,
                "range_complete": range_done == len(selected),
                "next_unfinished_author_index": global_position + 1 if global_position < total else None,
                "next_unfinished_index_in_range": range_position + 1 if range_position < end else None,
                "already_completed_before_run": initial_done, "newly_completed_this_run": new_count,
                "authors_attempted_this_run": attempts, "failures_this_run": failures,
                "max_new_authors": options.max_new_authors, "stop_reason": stop_reason,
                "json_output": "authors_with_recent_works.json",
            }
            write_json(state.root / "checkpoint.json", result)
            return result

        checkpoint()
        print(f"Authors: {total:,}; already completed: {len(done):,}; "
              f"range: {options.start:,}–{end:,}; window: {state.policy.from_date}–{state.policy.as_of}; "
              f"cap: {state.policy.max_works}", flush=True)
        try:
            if options.export_only:
                status = "export_only"
            else:
                for author in selected:
                    identifier = author["id"].split("/")[-1]
                    if identifier in done:
                        continue
                    if options.max_new_authors is not None and new_count >= options.max_new_authors:
                        status = "batch_limit_reached"
                        break
                    try:
                        if client is None:
                            client = OpenAlexClient(load_api_keys(options.env_file), state.policy)
                        attempts += 1
                        payload = client.fetch(identifier)
                        state.save(author, payload)  # Commit before advancing the checkpoint.
                        done.add(identifier)
                        new_count += 1
                        range_done += 1
                        consecutive_failures = 0
                        print(f"[{author['index']:,}/{total:,}] {identifier}: "
                              f"saved {len(payload['works'])} works; total completed {len(done):,}", flush=True)
                    except (AuthenticationError, AllowanceError, RateLimitError, QueryError) as error:
                        state.save_error(author, str(error))
                        failures.append({"author_index": author["index"], "id": identifier, "error": str(error)})
                        status, stop_reason = "stopped_api_error", str(error)
                        break
                    except CollectionError as error:
                        state.save_error(author, str(error))
                        failures.append({"author_index": author["index"], "id": identifier, "error": str(error)})
                        consecutive_failures += 1
                        print(f"[{author['index']:,}/{total:,}] {identifier}: remains pending ({error})", flush=True)
                        if consecutive_failures >= 3:
                            status = "stopped_api_error"
                            stop_reason = "Three consecutive failures; resume after checking connectivity or API status"
                            break
                    finally:
                        checkpoint()
                if status == "running":
                    status = "completed_with_errors" if failures else (
                        "complete" if len(done) == total else "range_complete"
                    )
        except KeyboardInterrupt:
            status, stop_reason = "interrupted", "Interrupted; committed author files are retained"
        except (ValueError, OSError) as error:
            status, stop_reason = "stopped_error", str(error)
            raise
        finally:
            result = checkpoint()
            print("Exporting completed authors as a JSON array...", flush=True)
            state.export(done)
            write_json(state.root / "summary.json", result)
        print(f"Status: {status}; completed: {len(done):,}/{total:,}; "
              f"next unfinished: {result['next_unfinished_author_index']}", flush=True)
        print(f"JSON: {(state.root / 'authors_with_recent_works.json').resolve()}", flush=True)
        return result
