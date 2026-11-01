"""One-command collection, comparison and reporting for the agreed pilot."""

import argparse
import hashlib
import json
import platform
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import ijson

from .client import (
    PUBLICATION_TYPES,
    AuthenticationError,
    CollectionError,
    OpenAlexClient,
    QueryError,
    RateLimitError,
    load_api_key,
    publication_start_date,
    write_json,
)
from .data import build_doi_index, load_population, load_selected_profiles, sample_pairs
from .metrics import compare_works, summarize
from .normalization import name_similarity, normalize_doi, normalize_title
from .reports import write_csv, write_report

@dataclass
class Options:
    openalex_path: Path
    orcid_path: Path
    output_dir: Path
    cache_dir: Path
    env_file: Path
    sample_size: int = 200
    seed: int = 42
    as_of: date = field(default_factory=date.today)
    limits: tuple[int, ...] = (5, 10, 20, 50)
    name_threshold: float = 0.8
    offline: bool = False
    years: int = 10


def _fingerprint(path: Path) -> dict:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    stat = path.stat()
    return {"path": str(path.resolve()), "bytes": stat.st_size,
            "modified_ns": stat.st_mtime_ns, "sha256": digest.hexdigest()}


def run_experiment(options: Options, api: OpenAlexClient | None = None) -> dict:
    if not options.limits or any(not 1 <= k <= 100 for k in options.limits):
        raise ValueError("Publication limits must be between 1 and 100")
    if options.sample_size < 1 or not 0 <= options.name_threshold <= 1:
        raise ValueError("Sample size must be positive and name threshold must be between 0 and 1")
    limits = tuple(sorted(set(options.limits)))
    from_date = publication_start_date(options.as_of, options.years)
    for path in (options.openalex_path, options.orcid_path):
        if not path.is_file():
            raise ValueError(f"Input file not found: {path}")
    if api is None:
        key = "" if options.offline else load_api_key(options.env_file)
        api = OpenAlexClient(key, options.cache_dir, options.as_of,
                            max_works=max(limits), offline=options.offline, years=options.years)

    print("Reading author exports and selecting reference pairs...", flush=True)
    population = load_population(options.openalex_path, options.orcid_path)
    sample = sample_pairs(population, options.sample_size, options.seed)
    print(f"Eligible pairs: {len(population.pairs):,}; sampled: {len(sample)}. "
          "Reading sampled ORCID publications...", flush=True)
    profiles = load_selected_profiles(options.orcid_path, {pair.orcid for pair in sample})
    options.output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "python_version": platform.python_version(), "seed": options.seed,
        "as_of": options.as_of.isoformat(), "limits": list(limits),
        "years": options.years,
        "from_publication_date": from_date.isoformat() if from_date else None,
        "max_works": max(limits),
        "publication_types": list(PUBLICATION_TYPES), "corpus": "core",
        "name_threshold": options.name_threshold,
        "inputs": {"openalex": _fingerprint(options.openalex_path),
                   "orcid": _fingerprint(options.orcid_path)},
        "population": population.statistics, "sample": [asdict(pair) for pair in sample],
    }
    write_json(options.output_dir / "manifest.json", manifest)
    write_csv(options.output_dir / "sample_pairs.csv", [asdict(pair) for pair in sample])

    fetched, errors = {}, {}
    stop_reason = None
    consecutive_failures = 0
    for number, pair in enumerate(sample, 1):
        try:
            result = api.fetch(pair.openalex_id)
            fetched[pair.openalex_id] = result
            consecutive_failures = 0
            source = "cache" if result.from_cache else "API"
            print(f"[{number:03}/{len(sample)}] {pair.openalex_id}: "
                  f"{len(result.works)} publications ({source})", flush=True)
        except (AuthenticationError, RateLimitError, QueryError) as error:
            errors[pair.openalex_id] = str(error)
            stop_reason = str(error)
            print(f"Collection stopped: {stop_reason}", flush=True)
            break
        except CollectionError as error:
            errors[pair.openalex_id] = str(error)
            consecutive_failures += 1
            print(f"[{number:03}/{len(sample)}] {pair.openalex_id}: {error}", flush=True)
            if consecutive_failures >= 3:
                stop_reason = "Three consecutive retrieval failures; stopping to preserve progress"
                break
        except KeyboardInterrupt:
            stop_reason = "Collection interrupted; successful responses are cached"
            break

    targets = {doi for result in fetched.values() for work in result.works
               if (doi := normalize_doi(work.get("doi")))}
    print("Checking publication-sharing candidates across the local ORCID dataset...", flush=True)
    doi_index = build_doi_index(options.orcid_path, targets)
    rows, candidates, publication_rows = [], [], []
    for pair in sample:
        stored = profiles[pair.orcid]
        reference_similarity = name_similarity(pair.openalex_aliases, pair.orcid_aliases)
        result = fetched.get(pair.openalex_id)
        status = "ok" if result else (
            "fetch_error" if pair.openalex_id in errors else "not_attempted"
        )
        base = {
            "openalex_id": pair.openalex_id, "openalex_name": pair.openalex_name,
            "expected_orcid": pair.orcid, "orcid_name": pair.orcid_name, "status": status,
            "error": errors.get(pair.openalex_id, ""),
            "orcid_work_entries": stored.work_entries, "orcid_unique_dois": len(stored.dois),
            "orcid_unique_titles": len(stored.titles),
            "orcid_duplicate_doi_entries": stored.duplicate_doi_entries,
            "orcid_missing_doi_entries": stored.missing_doi_entries,
            "orcid_invalid_doi_entries": stored.invalid_doi_entries,
            "observed_orcid_count": pair.observed_orcid_count,
            "label_review_needed": pair.observed_orcid_count > 1,
            "reference_name_similarity": round(reference_similarity, 4),
            "reference_name_pass": reference_similarity >= options.name_threshold,
            "from_cache": result.from_cache if result else None,
            "derived_from_unbounded_cache": result.derived_from_unbounded if result else None,
            "fetched_at": result.fetched_at if result else "",
            "total_matching_openalex_publications": result.total_matching_works if result else None,
        }
        if result:
            for position, work in enumerate(result.works, 1):
                publication_rows.append({
                    "openalex_author_id": pair.openalex_id, "position": position, **work,
                    "normalized_doi": normalize_doi(work.get("doi")),
                    "doi_in_expected_orcid": normalize_doi(work.get("doi")) in stored.dois,
                    "title_in_expected_orcid": normalize_title(work.get("title")) in stored.titles,
                })
        for k in limits:
            row = {**base, "k": k}
            if result is None:
                row.update({key: None for key in compare_works([], stored, k)})
                row.update({"doi_competitors": None, "similar_name_competitors": None})
            else:
                row.update(compare_works(result.works, stored, k))
                recent_dois = {doi for work in result.works[:k]
                               if (doi := normalize_doi(work.get("doi")))}
                counts: Counter = Counter()
                for doi in recent_dois:
                    counts.update(doi_index.get(doi, set()))
                others = set(counts) - {pair.orcid}
                similar = 0
                for candidate in sorted(others | {pair.orcid}):
                    names = population.orcid_names.get(candidate, ())
                    similarity = name_similarity(pair.openalex_aliases, names)
                    expected = candidate == pair.orcid
                    if not expected and similarity < options.name_threshold:
                        continue
                    similar += not expected
                    candidates.append({
                        "openalex_id": pair.openalex_id, "openalex_name": pair.openalex_name,
                        "expected_orcid": pair.orcid, "k": k, "candidate_orcid": candidate,
                        "candidate_name": names[0] if names else "", "same_orcid": expected,
                        "name_similarity": round(similarity, 4), "shared_dois": counts[candidate],
                    })
                row.update({"doi_competitors": len(others), "similar_name_competitors": similar})
            rows.append(row)

    summary = {
        "complete": len(fetched) == len(sample), "sample_size": len(sample), "seed": options.seed,
        "as_of": options.as_of.isoformat(), "publication_types": list(PUBLICATION_TYPES),
        "years": options.years,
        "from_publication_date": from_date.isoformat() if from_date else None,
        "max_works": max(limits),
        "name_threshold": options.name_threshold, "population": population.statistics,
        "authors_fetched": sum(not result.from_cache for result in fetched.values()),
        "authors_from_cache": sum(result.from_cache for result in fetched.values()),
        "authors_from_unbounded_cache": sum(
            result.derived_from_unbounded for result in fetched.values()
        ),
        "stop_reason": stop_reason, "metrics": summarize(rows),
    }
    manifest["retrievals"] = {
        pair.openalex_id: {
            "status": "ok" if pair.openalex_id in fetched else (
                "fetch_error" if pair.openalex_id in errors else "not_attempted"
            ),
            "fetched_at": fetched[pair.openalex_id].fetched_at if pair.openalex_id in fetched else None,
            "derived_from_unbounded_cache": (
                fetched[pair.openalex_id].derived_from_unbounded if pair.openalex_id in fetched else None
            ),
        } for pair in sample
    }
    write_json(options.output_dir / "manifest.json", manifest)
    write_json(options.output_dir / "summary.json", summary)
    write_csv(options.output_dir / "per_author.csv", rows)
    write_csv(options.output_dir / "publications.csv", publication_rows,
              ("openalex_author_id", "position", "id", "title", "doi", "type"))
    write_csv(options.output_dir / "candidate_pairs.csv", candidates,
              ("openalex_id", "expected_orcid", "candidate_orcid", "same_orcid"))
    last_rows = [row for row in rows if row["k"] == max(limits)]
    review = []
    for category, selected in (
        ("shared_doi", [r for r in last_rows if r["status"] == "ok" and r["shared_doi_count"]]),
        ("zero_overlap_with_dois", [r for r in last_rows if r["status"] == "ok"
                                   and r["orcid_unique_dois"] and r["openalex_unique_dois"]
                                   and not r["shared_doi_count"]]),
        ("missing_orcid_evidence", [r for r in last_rows if not r["orcid_unique_dois"]]),
        ("similar_name_competitor", [r for r in last_rows if r["similar_name_competitors"]]),
        ("retrieval_incomplete", [r for r in last_rows if r["status"] != "ok"]),
    ):
        review.extend({"review_reason": category, **row} for row in selected[:5])
    write_csv(options.output_dir / "review_cases.csv", review, ("review_reason", "openalex_id"))
    with (options.output_dir / "openalex_works.jsonl").open("w", encoding="utf-8") as stream:
        for pair in sample:
            if result := fetched.get(pair.openalex_id):
                stream.write(json.dumps({"openalex_author_id": pair.openalex_id,
                                         "fetched_at": result.fetched_at, "works": result.works},
                                        ensure_ascii=False) + "\n")
    write_report(options.output_dir / "report.md", summary)
    print(f"Reports written to {options.output_dir.resolve()}", flush=True)
    return summary


def main(argv: list[str] | None = None, *, project_dir: Path | None = None) -> int:
    # run.py supplies its checkout; installed/module commands use the caller's workspace.
    root = project_dir.resolve() if project_dir is not None else Path.cwd()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample-size", type=int, default=None,
                        help="Pilot sample size, default 200; not used with --works-collection")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--limits", type=int, nargs="+", default=[5, 10, 20, 50],
                        help="Compare these prefixes; the largest is the per-author cap (max 100)")
    parser.add_argument("--years", type=int, default=None,
                        help="Rolling publication-year window, default 10; use 0 for no lower bound")
    parser.add_argument("--as-of", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD")
    parser.add_argument("--name-threshold", type=float, default=0.8)
    parser.add_argument("--offline", action="store_true", help="Use successful cached responses only")
    parser.add_argument("--openalex", type=Path,
                        default=root / "datasets/high_profile_ai_authors.json")
    parser.add_argument("--orcid", type=Path,
                        default=root / "datasets/orcid_ai_researchers_dataset.json")
    parser.add_argument("--output-dir", type=Path,
                        help="Output folder; by default includes the year window and work cap")
    parser.add_argument("--cache-dir", type=Path, default=root / "cache/openalex")
    parser.add_argument("--env-file", type=Path, default=root / ".env")
    parser.add_argument("--works-collection", type=Path,
                        help="Completed collector folder: compare all eligible pairs offline; write only report.md")
    try:
        args = parser.parse_args(argv)
        if args.works_collection is not None:
            if args.sample_size is not None:
                raise ValueError("--works-collection compares all eligible pairs; omit --sample-size")
            from .collection_report import run_collection_report
            summary = run_collection_report(
                args.works_collection, args.openalex, args.orcid,
                args.output_dir or root / "outputs/orcid_openalex_overlap_full",
                limits=tuple(args.limits), name_threshold=args.name_threshold,
                as_of=args.as_of, years=args.years,
            )
            return 0 if summary["complete"] else 2
        args.years = 10 if args.years is None else args.years
        args.as_of = date.today() if args.as_of is None else args.as_of
        args.sample_size = 200 if args.sample_size is None else args.sample_size
        period = f"{args.years}y" if args.years else "all_years"
        output = args.output_dir or root / "outputs" / f"orcid_openalex_overlap_{period}_{max(args.limits)}"
        options = Options(
            openalex_path=args.openalex, orcid_path=args.orcid, output_dir=output,
            cache_dir=args.cache_dir, env_file=args.env_file, sample_size=args.sample_size,
            seed=args.seed, as_of=args.as_of, limits=tuple(args.limits),
            name_threshold=args.name_threshold, offline=args.offline, years=args.years,
        )
        summary = run_experiment(options)
    except SystemExit as error:
        return int(error.code)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except ijson.JSONError:
        print("Error: an input file is not a complete, valid JSON array", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Existing saved data are retained; rerun the same command.", file=sys.stderr)
        return 130
    return 0 if summary["complete"] else 2
