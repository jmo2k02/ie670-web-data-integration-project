"""Compare PyDI standard and sorted-neighbourhood blocking with a fixed matcher."""

import argparse
import csv
import json
import platform
import sqlite3
from importlib.metadata import version
from pathlib import Path
from collections.abc import Iterable
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd
import yaml

from wdi import ROOT
from wdi.core.schema import read
from wdi.identity_resolution import blocking, combine_scores, decide_matches, gold_standard, similarity_metrics
from wdi.identity_resolution.records import person


STANDARD = "StandardBlocker"
SORTED = "SortedNeighbourhoodBlocker"
WINDOWS = (5, 15, 30)
SELECTION = "greedy"


def key_frame(records: dict[str, blocking.Record], keys=blocking.surname_initial) -> pd.DataFrame:
    """Expand the record keys while keeping positions in the original input."""
    return pd.DataFrame.from_records(
        ((position, key) for position, record in enumerate(records.values())
         for key in sorted(keys(record))), columns=["record", "key"]
    )


def candidates(key_frames: Iterable[tuple[pd.DataFrame, pd.DataFrame]], window: int | None,
               scratch: Path) -> tuple[pd.DataFrame, float]:
    from PyDI.entitymatching import SortedNeighbourhoodBlocker, StandardBlocker

    start = perf_counter()
    with TemporaryDirectory(dir=scratch) as tmp:
        args = {"id_column": "record", "output_dir": tmp}
        with sqlite3.connect(Path(tmp) / "pairs.sqlite3") as db:
            db.execute("CREATE TABLE pairs (s INTEGER, t INTEGER, PRIMARY KEY (s, t)) WITHOUT ROWID")
            for left, right in key_frames:
                if window is None:
                    blocker = StandardBlocker(left, right, on=["key"], **args)
                else:
                    blocker = SortedNeighbourhoodBlocker(left, right, key="key", window=window, **args)
                for batch in blocker:
                    db.executemany("INSERT OR IGNORE INTO pairs VALUES (?, ?)",
                                   batch[["id1", "id2"]].itertuples(index=False, name=None))
                del blocker
            table = pd.read_sql_query("SELECT s, t FROM pairs ORDER BY s, t", db)
    return table.astype("int64"), perf_counter() - start


def standard_keys(name_frames, seed, target, mask: int, config: dict):
    """Yield each enabled route separately so sharing any one route is sufficient."""
    yield name_frames
    for bit, keys, cap in blocking.blocking_specs(config):
        if bit == 1 or not mask & bit:
            continue
        left, right = key_frame(seed, keys), key_frame(target, keys)
        left_counts, right_counts = left.key.value_counts(), right.key.value_counts()
        shared_counts = left_counts + right_counts
        retained = shared_counts.index[shared_counts <= cap]
        yield left[left.key.isin(retained)], right[right.key.isin(retained)]


def encoded_pairs(table: pd.DataFrame, target_count: int) -> np.ndarray:
    return table.s.to_numpy(dtype="int64") * target_count + table.t.to_numpy(dtype="int64")


def candidate_metrics(table: pd.DataFrame, references: np.ndarray, left_count: int, right_count: int) -> dict:
    retained = int(np.isin(references, encoded_pairs(table, right_count)).sum())
    return {"candidate_pairs": len(table), "reduction_ratio": 1 - len(table) / (left_count * right_count),
            "known_pairs": len(references), "retained_known_pairs": retained,
            "pair_completeness": retained / len(references) if len(references) else None}


def matching_records(path: Path, records: dict[str, blocking.Record], config: dict) -> list:
    """Use the same audited records and publication title keys for every experiment."""
    stopwords = set(config["affiliation_stopwords"])
    people = {}
    for row in read(path):
        identifier = row.get("source_id")
        if identifier in records and identifier not in people:
            p = person({**row, "works": []}, stopwords, config["min_title_tokens"])
            p.titles = frozenset(map(hash, records[identifier].titles))
            people[identifier] = p
    return [people[identifier] for identifier in records]


def score_candidates(table: pd.DataFrame, left: list, right: list, weights: dict) -> tuple[pd.DataFrame, float]:
    start = perf_counter()
    features = similarity_metrics.features(left, right, table) if len(table) else table
    scores = (combine_scores.rule_score(features, similarity_metrics.FEATURE_SETS["all"], weights)
              if len(features) else np.array([], dtype=float))
    return table.assign(score=scores), perf_counter() - start


def match_metrics(final: pd.DataFrame, left_orcids: np.ndarray, right_orcids: np.ndarray,
                  target_splits: np.ndarray, references: np.ndarray, split: str) -> dict:
    selected = final[target_splits[final.t.to_numpy(dtype="int64")] == split]
    retained = int(np.isin(references, encoded_pairs(selected, len(right_orcids))).sum())
    left = left_orcids[selected.s.to_numpy(dtype="int64")]
    right = right_orcids[selected.t.to_numpy(dtype="int64")]
    labelled = (left != None) & (right != None)  # noqa: E711, elementwise comparison
    false_positives = int((labelled & (left != right)).sum())
    unverified = int((~labelled).sum())
    return {**gold_standard.f1_of(retained, false_positives, len(references) - retained),
            "true_positives": retained, "false_positives": false_positives, "unverified": unverified}


def select_matches(scored: pd.DataFrame, threshold: float) -> pd.DataFrame:
    return decide_matches.select(scored[scored.score >= threshold], SELECTION)


def compare_target(seed: dict[str, blocking.Record], target: dict[str, blocking.Record], left_keys: pd.DataFrame,
                   left_people: list, target_path: Path, config: dict, windows: tuple[int, ...],
                   scratch: Path, say) -> dict:
    right_keys = key_frame(target)
    left_pos = {identifier: i for i, identifier in enumerate(seed)}
    right_pos = {identifier: i for i, identifier in enumerate(target)}
    split_seed = config["blocking"]["split_seed"]
    known, ambiguous = blocking.reference_pairs(seed, target, split_seed)
    refs = {split: np.array([left_pos[a] * len(target) + right_pos[b] for a, b, group in known if group == split],
                            dtype="int64") for split in ("validation", "test")}
    left_orcids = np.array([r.orcid for r in seed.values()], dtype=object)
    right_orcids = np.array([r.orcid for r in target.values()], dtype=object)
    target_splits = np.array([gold_standard.split_of(identifier, split_seed) for identifier in right_orcids], dtype=object)
    counts = (len(seed), len(target))
    name_frames = (left_keys, right_keys)
    standard, standard_seconds = candidates([name_frames], None, scratch)
    say(f"  {STANDARD}: {len(standard):,} candidate pairs in {standard_seconds:.1f}s")

    validation = {}
    for window in windows:
        pairs, seconds = candidates([name_frames], window, scratch)
        metrics = candidate_metrics(pairs, refs["validation"], *counts)
        validation[window] = {**metrics, "blocking_seconds": seconds}
        completeness = metrics["pair_completeness"]
        say(f"  {SORTED} window {window}: {len(pairs):,} candidate pairs, "
            f"validation completeness {completeness if completeness is not None else 'unavailable'} in {seconds:.1f}s")
        del pairs
    window = blocking.choose_configuration(validation, config["blocking"]["target_pair_completeness"])
    say(f"  Selected sorted-neighbourhood window {window}")

    right_people = matching_records(target_path, target, config["similarity_metrics"])
    weights = config["combine_scores"]["rule_weights"]
    scored, scoring_seconds = score_candidates(standard, left_people, right_people, weights)
    del standard
    thresholds = config["decide_matches"]["thresholds"]
    threshold = max(thresholds, key=lambda t: match_metrics(
        select_matches(scored, t), left_orcids, right_orcids, target_splits, refs["validation"], "validation")["f1"])
    say(f"  Fixed rule and greedy matching at threshold {threshold} (chosen on standard validation)")

    def result(scored: pd.DataFrame, block_seconds: float, score_seconds: float) -> dict:
        start = perf_counter()
        final = select_matches(scored, threshold)
        match_seconds = perf_counter() - start
        return {"blocking_seconds": round(block_seconds, 3), "scoring_seconds": round(score_seconds, 3),
                "selection_seconds": round(match_seconds, 3),
                "total_seconds": round(block_seconds + score_seconds + match_seconds, 3),
                "correspondences": len(final),
                "validation_blocking": candidate_metrics(scored, refs["validation"], *counts),
                "test_blocking": candidate_metrics(scored, refs["test"], *counts),
                "test_matching": match_metrics(final, left_orcids, right_orcids, target_splits, refs["test"], "test")}

    baseline = result(scored, standard_seconds, scoring_seconds)
    del scored
    standard_results = {"surname_initial": baseline}
    for configuration, mask in blocking.CONFIGS.items():
        if configuration == "surname_initial":
            continue
        pairs, block_seconds = candidates(standard_keys(name_frames, seed, target, mask, config["blocking"]),
                                          None, scratch)
        say(f"  {STANDARD} {configuration}: {len(pairs):,} candidate pairs in {block_seconds:.1f}s")
        scored, scoring_seconds = score_candidates(pairs, left_people, right_people, weights)
        del pairs
        standard_results[configuration] = result(scored, block_seconds, scoring_seconds)
        del scored

    sorted_pairs, sorted_seconds = candidates([name_frames], window, scratch)
    scored, scoring_seconds = score_candidates(sorted_pairs, left_people, right_people, weights)
    del sorted_pairs
    alternative = result(scored, sorted_seconds, scoring_seconds)
    return {"threshold": threshold, "window_validation": validation, "selected_window": window,
            "ambiguous_shared_orcids_excluded": ambiguous, STANDARD: standard_results, SORTED: alternative}


def run(seed_path: Path, targets: dict[str, Path], out_dir: Path, config_path: Path,
        windows: tuple[int, ...] = WINDOWS, say=print) -> dict:
    if not windows or min(windows) < 1 or len(set(windows)) != len(windows):
        raise ValueError("Provide distinct positive window sizes")
    config = yaml.safe_load(config_path.read_text())
    minimum = config["similarity_metrics"]["min_title_tokens"]
    out_dir.mkdir(parents=True, exist_ok=False)
    seed, audit = blocking.read_records(seed_path, minimum)
    left_keys = key_frame(seed)
    left_people = matching_records(seed_path, seed, config["similarity_metrics"])
    vocabulary = {title for record in seed.values() for title in record.titles}
    summary = {"pydi": version("uma-pydi"), "pandas": pd.__version__, "platform": platform.platform(),
               "seed": {"file": str(seed_path), **audit}, "targets": {}, "windows": windows,
               "split_seed": config["blocking"]["split_seed"],
               "validation_target": config["blocking"]["target_pair_completeness"],
               "matcher": {"weights": config["combine_scores"]["rule_weights"], "selection": SELECTION,
                           "thresholds": config["decide_matches"]["thresholds"]}}
    rows = []
    for name, path in targets.items():
        say(f"OpenAlex → {name.upper()}")
        target, audit = blocking.read_records(path, minimum, vocabulary)
        comparison = compare_target(seed, target, left_keys, left_people, path, config, windows, out_dir, say)
        summary["targets"][name] = {"file": str(path), **audit, **comparison}
        settings = [(STANDARD, keys, result) for keys, result in comparison[STANDARD].items()]
        settings.append((SORTED, "surname_initial", comparison[SORTED]))
        for method, keys, result in settings:
            rows.append({"target": name, "blocker": method, "key_configuration": keys,
                         "window": comparison["selected_window"] if method == SORTED else "",
                         "threshold": comparison["threshold"],
                         **{key: result[key] for key in ("blocking_seconds", "scoring_seconds", "selection_seconds",
                                                         "total_seconds", "correspondences")},
                         **{f"test_{k}" if k in ("known_pairs", "retained_known_pairs") else k: v
                            for k, v in result["test_blocking"].items()},
                         **{f"test_{k}": v for k, v in result["test_matching"].items()}})
        del target
        (out_dir / "comparison.json").write_text(json.dumps(summary, indent=2) + "\n")
        with (out_dir / "comparison.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--dblp", type=Path)
    parser.add_argument("--orcid", type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--config", type=Path, default=ROOT / "config.example.yaml")
    parser.add_argument("--windows", nargs="+", type=int, default=WINDOWS)
    args = parser.parse_args()
    targets = {name: path for name in ("dblp", "orcid") if (path := getattr(args, name))}
    if not targets:
        parser.error("provide --dblp, --orcid, or both")
    run(args.seed, targets, args.out_dir, args.config, tuple(args.windows), lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
