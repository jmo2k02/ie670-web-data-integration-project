"""Measure PyDI record group sizes for OpenAlex and its accepted correspondences."""

import argparse
import csv
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd


TARGET_SOURCES = ("dblp", "orcid")
SOURCES = ("openalex", *TARGET_SOURCES)
MEMBERSHIP_FILE = "clusters.jsonl"
DISTRIBUTION_FILE = "cluster_size_distribution.csv"


def read_jsonl(path: Path) -> Iterator[tuple[str, dict]]:
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            location = f"{path}:{number}"
            try:
                row = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"{location}: {error.msg}") from error
            if not isinstance(row, dict):
                raise ValueError(f"{location}: expected a JSON object")
            yield location, row


def record_id(row: dict, field: str, location: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location}: expected a non-empty {field}")
    return value


def grouping_inputs(seed: Path, correspondences: Path) -> tuple[list[pd.DataFrame], pd.DataFrame]:
    ids_by_source: dict[str, set[str]] = {source: set() for source in SOURCES}
    for location, row in read_jsonl(seed):
        if row.get("source") != "openalex":
            raise ValueError(f"{location}: expected an OpenAlex seed record")
        ids_by_source["openalex"].add(record_id(row, "source_id", location))

    edges = {}
    for location, row in read_jsonl(correspondences):
        seed_id = record_id(row, "openalex_id", location)
        if seed_id not in ids_by_source["openalex"]:
            raise ValueError(f"{location}: unknown OpenAlex seed {seed_id!r}. "
                             "Use the seed version that produced these correspondences.")
        source = row.get("source")
        if source not in TARGET_SOURCES:
            raise ValueError(f"{location}: expected target source 'dblp' or 'orcid'")
        target_id = record_id(row, "source_id", location)
        ids_by_source[source].add(target_id)
        edges[f"openalex:{seed_id}", f"{source}:{target_id}"] = row.get("score")

    datasets = []
    for source, source_ids in ids_by_source.items():
        # PyDI uses a single ID namespace across all datasets.
        ids = sorted(source_ids)
        dataset = pd.DataFrame({"id": [f"{source}:{record_id}" for record_id in ids], "source_id": ids})
        dataset.attrs["dataset_name"] = source
        datasets.append(dataset)

    links = pd.DataFrame.from_records(
        [(left, right, score) for (left, right), score in edges.items()], columns=["id1", "id2", "score"]
    )
    return datasets, links


def write_reports(seed: Path, correspondences: Path, out_dir: Path) -> dict:
    """Write membership and size distribution files and return their summary."""
    from PyDI.fusion.engine import build_record_groups_from_correspondences
    from PyDI.utils.cluster_stats import cluster_size_distribution_from_sizes

    inputs = {seed.resolve(), correspondences.resolve()}
    if any((out_dir / name).resolve() in inputs for name in (MEMBERSHIP_FILE, DISTRIBUTION_FILE)):
        raise ValueError("choose an output directory where reports will not overwrite an input file")

    datasets, links = grouping_inputs(seed, correspondences)
    groups = build_record_groups_from_correspondences(datasets, links, id_column="id")
    appearances = Counter(links["id2"])
    distribution = cluster_size_distribution_from_sizes(len(group.records) for group in groups)
    size_rows = [{"cluster_size": size, "cluster_count": count, "percentage": percentage}
                 for size, count, percentage in distribution.itertuples(index=False, name=None)]
    multi_seed_clusters = 0

    out_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out_dir) as staging_dir:
        staging = Path(staging_dir)
        with (staging / MEMBERSHIP_FILE).open("w", encoding="utf-8") as stream:
            for group in groups:
                members = []
                seed_ids = []
                counts = dict.fromkeys(SOURCES, 0)
                shared_targets = []
                for record in group.records:
                    key = record["_id"]
                    source = group.source_datasets[key]
                    member = {"source": source, "source_id": record["source_id"]}
                    members.append(member)
                    counts[source] += 1
                    if source == "openalex":
                        seed_ids.append(record["source_id"])
                    if appearances[key] > 1:
                        shared_targets.append(member)
                row = {"openalex_id": seed_ids[0] if len(seed_ids) == 1 else None, "openalex_ids": seed_ids,
                       "cluster_size": len(members), "counts_by_source": counts,
                       "members": members, "shared_targets": shared_targets}
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                multi_seed_clusters += len(seed_ids) > 1

        with (staging / DISTRIBUTION_FILE).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("cluster_size", "cluster_count", "percentage"))
            for row in size_rows:
                writer.writerow((row["cluster_size"], row["cluster_count"], f"{row['percentage']:.2f}"))

        for name in (MEMBERSHIP_FILE, DISTRIBUTION_FILE):
            (staging / name).replace(out_dir / name)

    return {"clusters": len(groups), "largest_cluster": size_rows[-1]["cluster_size"] if size_rows else 0,
            "multi_seed_clusters": multi_seed_clusters, "record_preview": size_rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=Path, help="openalex_recent.jsonl from the correspondence run's seed version")
    parser.add_argument("correspondences", type=Path, help="correspondences.jsonl from decide_matches")
    parser.add_argument("--out-dir", type=Path, required=True, help="directory for the two report files")
    args = parser.parse_args()
    try:
        write_reports(args.seed, args.correspondences, args.out_dir)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print((args.out_dir / DISTRIBUTION_FILE).read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    main()
