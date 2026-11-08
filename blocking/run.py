"""Run the offline blocking experiment for OpenAlex, DBLP, and ORCID."""

import argparse
import csv
import json
import random
import sqlite3
import tempfile
import time
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path

from .candidates import (
    CONFIGS,
    TARGET,
    TITLE_CAP,
    TOKEN_CAP,
    blocking_metrics,
    build_candidates,
    choose_configuration,
    init_db,
    write_candidates,
)
from .records import MIN_TITLE_TOKENS, SPLIT_SEED, orcid_groups, read_records, reference_pairs, split_for


ROOT = Path(__file__).resolve().parents[1]
INPUTS = {
    "openalex": ("openalex_recent_unified", "20261104-164833-31b835db", "openalex_recent.jsonl"),
    "dblp": ("dblp_unified", "20261025-153732-b95a21c0", "dblp.jsonl"),
    "orcid": ("orcid_unified", "20261104-190725-bdf4f0c0", "orcid.jsonl"),
}


def review_candidates(db, left, right, mask: int, path: Path) -> None:
    """Make a review queue with independent reference, near-miss and random examples."""
    rng = random.Random(SPLIT_SEED)
    left_groups, right_groups = orcid_groups(left), orcid_groups(right)
    right_by_split = defaultdict(list)
    for identifier, ids in right_groups.items():
        if len(ids) == 1:
            right_by_split[split_for(identifier)].append(ids[0])
    cases = []
    for split in ("train", "validation", "test"):
        positives = db.execute("""
            SELECT r.id1, r.id2, coalesce(c.routes & ?, 0)
            FROM reference r LEFT JOIN candidates c USING (id1, id2)
            WHERE r.split = ? ORDER BY r.id1
        """, (mask, split)).fetchall()
        selected = rng.sample(positives, min(60, len(positives)))
        cases.extend((split, a, b, "same_orcid_reference") for a, b, _ in selected)
        selected_pairs = {(a, b) for a, b, _ in selected}
        misses = [(a, b) for a, b, kept in positives if not kept and (a, b) not in selected_pairs]
        cases.extend((split, a, b, "missed_reference") for a, b in rng.sample(misses, min(50, len(misses))))
        anchors = [ids[0] for identifier, ids in left_groups.items()
                   if len(ids) == 1 and split_for(identifier) == split]
        rng.shuffle(anchors)
        hard = []
        for a in anchors:
            options = [
                b for (b,) in db.execute(
                    "SELECT id2 FROM candidates WHERE id1 = ? AND routes & ? AND routes & 1 ORDER BY id2",
                    (a, mask),
                )
                if right[b].orcid and right[b].orcid != left[a].orcid
                and len(right_groups[right[b].orcid]) == 1 and split_for(right[b].orcid) == split
            ]
            if options:
                hard.append((a, rng.choice(options)))
            if len(hard) >= 150:
                break
        cases.extend((split, a, b, "similar_name_needs_review") for a, b in hard)
        negatives = set()
        forbidden = {(a, b) for s, a, b, _ in cases if s == split}
        for _ in range(900):
            if not anchors or not right_by_split[split] or len(negatives) >= 90:
                break
            a, b = rng.choice(anchors), rng.choice(right_by_split[split])
            if left[a].orcid != right[b].orcid and (a, b) not in forbidden:
                negatives.add((a, b))
        cases.extend((split, a, b, "random_needs_review") for a, b in sorted(negatives))
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["split", "id1", "id2", "sample_reason", "openalex_name", "target_name",
                         "shared_title_count", "manual_label"])
        for split, a, b, reason in cases:
            writer.writerow([split, a, b, reason, next(iter(left[a].names), ""),
                             next(iter(right[b].names), ""), len(left[a].titles & right[b].titles), ""])


def run_pair(out: Path, left, right, *, target_source: str) -> dict:
    out.mkdir()
    pairs, ambiguous = reference_pairs(left, right)
    total = len(left) * len(right)
    with tempfile.TemporaryDirectory(prefix="work-", dir=out) as temporary:
        scratch = Path(temporary)
        with sqlite3.connect(scratch / "pairs.sqlite3") as db:
            init_db(db)
            db.executemany("INSERT INTO reference VALUES (?, ?, ?)", pairs)
            routes, retained_by_route = build_candidates(db, left, right, scratch)
            validation = {key: blocking_metrics(db, mask, "validation", total) for key, mask in CONFIGS.items()}
            chosen = choose_configuration(validation)
            mask = CONFIGS[chosen]
            test = blocking_metrics(db, mask, "test", total)
            with (out / "orcid_reference_pairs.csv").open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(["id1", "id2", "split", "reference", "candidate_retained"])
                writer.writerows((a, b, split, "same_unambiguous_orcid", bool(kept)) for a, b, split, kept in
                                 db.execute("""SELECT r.id1, r.id2, r.split, coalesce(c.routes & ?, 0)
                                              FROM reference r LEFT JOIN candidates c USING (id1, id2)
                                              ORDER BY r.split, r.id1, r.id2""", (mask,)))
            candidate_path = out / f"openalex_{target_source}_candidate_pairs.csv"
            write_candidates(db, mask, candidate_path, left, right, retained_by_route)
            review_candidates(db, left, right, mask, out / "manual_review_queue.csv")
    return {"left_records": len(left), "right_records": len(right), "ambiguous_shared_orcids_excluded": ambiguous,
            "reference_split_counts": dict(Counter(split for _, _, split in pairs)), "route_diagnostics": routes,
            "validation": validation, "selected": chosen, "held_out_test": test}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=ROOT / "data" / "blocking-inputs" / "prod")
    parser.add_argument("--output-dir", type=Path, required=True, help="A new local results directory")
    args = parser.parse_args()
    input_paths = {source: args.input_dir.joinpath(*parts) for source, parts in INPUTS.items()}
    for path in input_paths.values():
        if not path.is_file():
            parser.error(f"Missing local input: {path}")
    args.output_dir.mkdir(parents=True)
    started = time.perf_counter()
    left, audit = read_records(input_paths["openalex"])
    print(f"OpenAlex: {len(left):,} usable IDs", flush=True)
    titles = {title for record in left.values() for title in record.titles}
    summary = {
        "pydi_version": version("uma-pydi"), "inputs": {source: str(path.resolve()) for source, path in input_paths.items()},
        "input_audit": {"openalex": audit}, "pairs": {},
        "policy": {"target_pair_completeness_strictly_above": TARGET, "split_seed": SPLIT_SEED,
                   "reference": "unambiguous checksum-valid ORCID agreement; weak positive labels",
                   "split_percent": {"train": 60, "validation": 20, "test": 20},
                   "min_title_tokens": MIN_TITLE_TOKENS, "title_key_combined_cap": TITLE_CAP,
                   "rare_name_key_combined_cap": TOKEN_CAP, "configuration_masks": CONFIGS},
    }
    for source in ("dblp", "orcid"):
        right, audit = read_records(input_paths[source], titles)
        summary["input_audit"][source] = audit
        print(f"OpenAlex → {source.upper()}: {len(right):,} usable target IDs", flush=True)
        summary["pairs"][source] = run_pair(
            args.output_dir / f"openalex_{source}", left, right, target_source=source,
        )
        print(json.dumps(summary["pairs"][source]["held_out_test"]), flush=True)
        del right
    summary["wall_seconds"] = round(time.perf_counter() - started, 3)
    (args.output_dir / "metrics.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
