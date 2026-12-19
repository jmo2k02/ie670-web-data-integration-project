"""Offline, atomic export to the pipeline's author-keyed JSON Lines format."""

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import ijson

from .merge import _read_result
from .storage import Collection, read_authors, sha256_file


def export_pipeline(authors_path: Path, collection_dir: Path, output_dir: Path) -> dict:
    """Create a new bundle; never change source files, fetch data, or overwrite an export."""
    source, root, output = (p.resolve() for p in (authors_path, collection_dir, output_dir))
    if output.exists() or output_dir.is_symlink():
        raise ValueError("Output directory already exists; choose another --output-dir")
    if output == root or root in output.parents or output == source or output in source.parents:
        raise ValueError("Choose an output directory outside the source collection and author file")
    if not (root / "manifest.json").is_file():
        raise ValueError("Supply an existing completed collection with manifest.json")
    state = Collection.open(root, source)
    identity = {key: state.manifest[key] for key in (
        "schema_version", "source_sha256", "index_sha256", "policy",
    )}
    if hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest() != state.manifest["collection_id"]:
        raise ValueError("Collection identity does not match its manifest")
    if state.authors != read_authors(source):
        raise ValueError("Original author file does not match the collection index")
    expected = {a["id"].split("/")[-1] + ".json" for a in state.authors}
    if not expected or {p.name for p in (root / "authors").glob("*.json")} != expected:
        raise ValueError("Collection author results are missing or unexpected")
    if state.policy.years != 10 or state.policy.max_works != 50:
        raise ValueError("This pipeline variant requires a 10-year window and a 50-work cap")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".pipeline-", dir=output.parent))
    counts = {"authors": 0, "works": 0, "authors_without_recent_works": 0}
    print(f"Exporting {len(state.authors):,} authors offline...", flush=True)
    try:
        with (temporary / "works.jsonl").open("w", encoding="utf-8") as stream:
            for author in state.authors:
                saved = _read_result(state, author)
                works = []
                for work in saved["works"]:
                    raw_doi = work.get("doi")
                    doi = re.search(r"(10\.\d{4,9}/\S+)", raw_doi) if isinstance(raw_doi, str) else None
                    venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
                    works.append({
                        "id": work["id"].split("/")[-1], "title": work.get("title"),
                        "doi": doi.group(1).lower() if doi else None,
                        "year": work["publication_year"], "venue": venue, "coauthors": None,
                        "publication_date": work["publication_date"], "type": work["type"],
                    })
                json.dump({"author_id": author["id"].split("/")[-1], "works": works},
                          stream, ensure_ascii=False, allow_nan=False)
                stream.write("\n")
                counts["authors"] += 1
                counts["works"] += len(works)
                counts["authors_without_recent_works"] += not works
                if counts["authors"] % 5000 == 0:
                    print(f"Exported {counts['authors']:,} authors...", flush=True)
        if sha256_file(source) != state.manifest["source_sha256"]:
            raise ValueError("Original author input changed during export")
        manifest = {
            "schema_version": 1, "scope": "collection", "collection_manifest": state.manifest,
            "author_source_sha256": state.manifest["source_sha256"],
            "works_sha256": sha256_file(temporary / "works.jsonl"), "counts": counts,
            "coauthors_collected": False,
        }
        (temporary / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        repo = Path(__file__).resolve().parents[2]
        def relative(path: Path) -> str:
            return path.relative_to(repo).as_posix() if path.is_relative_to(repo) else str(path)
        registration = {"ops": {"register_dataset_op": {"config": {
            "dataset": "prod/openalex_recent_works",
            "files": {name: relative(output / name) for name in ("works.jsonl", "manifest.json")},
            "origin": f"Saved OpenAlex core publications, {state.policy.from_date} through "
                      f"{state.policy.as_of}, newest 50 per author; collection {state.manifest['collection_id']}",
            "inputs": {"prod/openalex_export": "prod/openalex_export@REPLACE_WITH_OFFICIAL_VERSION_ID"},
            "note": "Separate recent-works variant; six publication types; coauthors were not collected.",
        }}}}
        # JSON is valid YAML, and needs no extra dependency in the standalone collector.
        (temporary / "register_dataset.yaml").write_text(
            json.dumps(registration, indent=2) + "\n", encoding="utf-8")
        temporary.rename(output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    print(f"Created {output}: {counts}", flush=True)
    print("Nothing was uploaded. Replace the author-version placeholder before registration.", flush=True)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authors", required=True, type=Path)
    parser.add_argument("--collection", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        export_pipeline(args.authors, args.collection, args.output_dir)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, ijson.JSONError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. No partial bundle was published; rerun the command.", file=sys.stderr)
        return 130
    return 0
