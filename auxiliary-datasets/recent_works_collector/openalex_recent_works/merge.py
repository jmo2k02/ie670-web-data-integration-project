"""Stream original OpenAlex author attributes and saved recent works into one JSON array."""

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import ijson

from .api import CollectionError, request_parameters, validate_works
from .storage import Collection, atomic_text

def _read_result(state: Collection, author: dict) -> dict:
    identifier = author["id"].split("/")[-1]
    try:
        result = json.loads(
            (state.root / "authors" / f"{identifier}.json").read_text(encoding="utf-8")
        )
        if not isinstance(result, dict):
            raise ValueError("Expected an author object")
        identity = {
            "schema_version": 1, "collection_id": state.manifest["collection_id"],
            "author_index": author["index"], "id": author["id"],
            "display_name": author["display_name"], "orcid": author["orcid"],
            "collection_from_date": state.policy.from_date.isoformat(),
            "collection_as_of": state.policy.as_of.isoformat(),
            "source_request": request_parameters(identifier, state.policy),
        }
        if any(result.get(key) != value for key, value in identity.items()):
            raise ValueError("Author identity or collection settings differ")
        if datetime.fromisoformat(result["fetched_at"]).tzinfo is None:
            raise ValueError("Missing fetch timezone")
        validate_works(result["works"], state.policy)
        total = result["total_matching_recent_works"]
        if type(total) is not int or total < 0:
            raise ValueError("Invalid matching work count")
        if result["recent_works_count"] != len(result["works"]) or len(result["works"]) != min(
            total, state.policy.max_works
        ):
            raise ValueError("Saved work counts are inconsistent")
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, CollectionError):
        raise ValueError(
            f"Missing or invalid saved result for {identifier}; repair or resume the collection first"
        ) from None


def merge_authors(authors_path: Path, collection_dir: Path, output_path: Path) -> dict:
    """Preserve input records, adding only works; never modify either source."""
    source, root, output = (
        path.resolve() for path in (authors_path, collection_dir, output_path)
    )
    if output == source or output == root or root in output.parents:
        raise ValueError("Choose an output outside the collection and different from the author input")
    if output_path.exists() or output_path.is_symlink():
        raise ValueError("Output already exists; choose another --output path")
    if not (root / "manifest.json").is_file():
        raise ValueError("Supply an existing recent-works collection with manifest.json")
    print("Checking the original author input and saved collection...", flush=True)
    state = Collection.open(root, source)
    identity = {key: state.manifest[key] for key in (
        "schema_version", "source_sha256", "index_sha256", "policy",
    )}
    expected_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if state.manifest["collection_id"] != expected_id:
        raise ValueError("Collection identity does not match its manifest")
    expected = {a["id"].split("/")[-1] + ".json" for a in state.authors}
    if (len(expected) != len(state.authors) or not expected
            or {p.name for p in (root / "authors").glob("*.json")} != expected):
        raise ValueError("Collection has missing, duplicate or unexpected author results")
    initial_stat = source.stat()
    counts = {"authors": 0, "author_work_records": 0, "authors_without_recent_works": 0}
    seen = set()
    print(f"Merging {len(state.authors):,} authors, one record at a time...", flush=True)
    with atomic_text(output) as stream:
        stream.write("[\n")
        separator = ""
        with source.open("rb") as author_stream:
            # Match ordinary Python JSON number semantics while streaming decimal-valued attributes.
            for position, original in enumerate(
                ijson.items(author_stream, "item", use_float=True), 1
            ):
                if not isinstance(original, dict) or position > len(state.authors):
                    raise ValueError("Original author input does not match the collection index")
                author = state.authors[position - 1]
                raw_id = original.get("id")
                identifier = raw_id.split("/")[-1] if isinstance(raw_id, str) else None
                if (identifier != author["id"].split("/")[-1] or identifier in seen
                        or author["index"] != position
                        or (original.get("display_name") or "") != author["display_name"]
                        or original.get("orcid") != author["orcid"]):
                    raise ValueError(f"Original author/index mismatch at position {position}")
                seen.add(identifier)
                if "works" in original:
                    raise ValueError(
                        f"Author at position {position} already contains a works attribute"
                    )
                saved = _read_result(state, author)
                enriched = {**original, "works": saved["works"]}
                stream.write(separator)
                json.dump(enriched, stream, ensure_ascii=False, indent=2, allow_nan=False)
                separator = ",\n"
                counts["authors"] += 1
                counts["author_work_records"] += len(saved["works"])
                counts["authors_without_recent_works"] += not saved["works"]
                if position % 5000 == 0:
                    print(f"Merged {position:,}/{len(state.authors):,} authors...", flush=True)
        if counts["authors"] != len(state.authors):
            raise ValueError("Original author input ended before all collection authors were merged")
        final_stat = source.stat()
        if (initial_stat.st_size, initial_stat.st_mtime_ns) != (
            final_stat.st_size, final_stat.st_mtime_ns
        ):
            raise ValueError("Original author input changed during the merge; rerun with stable inputs")
        stream.write("\n]\n")
    print(f"Complete: {counts['authors']:,} authors; "
          f"{counts['author_work_records']:,} author–work records; "
          f"{counts['authors_without_recent_works']:,} authors with no recent works.", flush=True)
    print(f"Merged JSON: {output}", flush=True)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authors", type=Path, required=True, help="Original OpenAlex author JSON")
    parser.add_argument("--collection", type=Path, required=True, help="Completed recent-works folder")
    parser.add_argument("--output", type=Path, required=True, help="New merged JSON file to create")
    try:
        args = parser.parse_args(argv)
        merge_authors(args.authors, args.collection, args.output)
    except SystemExit as error:
        return int(error.code)
    except (ValueError, OSError, KeyError, TypeError, OverflowError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except ijson.JSONError:
        print("Error: input must be a complete valid JSON author array", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. No partial merged result was published; rerun the same command.",
              file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
