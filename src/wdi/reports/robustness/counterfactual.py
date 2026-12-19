"""Counterfactual matching execution for robustness: control verification, fixed model (b), and retrained (a)."""

import gc
import json
from pathlib import Path

import pandas as pd

from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import decide_matches as dm
from wdi.identity_resolution import evaluation as ev
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm
from wdi.reports.robustness.prepare import Baseline, Configs, ControlFailed, labelled_pairs


def decided(table: pd.DataFrame, scores, threshold: float, selection: str) -> pd.DataFrame:
    scored = table[cs.PAIR].assign(score=scores)
    return dm.select(scored[scored.score >= threshold], selection)


def control_differences(expected: list[dict], got: list[dict]) -> dict:
    """What differs between the baseline's correspondences and the control's (pairs, then scores)."""
    old, new = ({r["pair_id"]: r["score"] for r in rows} for rows in (expected, got))
    scores = [p for p in old.keys() & new.keys() if old[p] != new[p]]
    return {
        "baseline": len(old),
        "control": len(new),
        "only_baseline": sorted(old.keys() - new.keys())[:20],
        "only_control": sorted(new.keys() - old.keys())[:20],
        "missing": len(old.keys() - new.keys()),
        "extra": len(new.keys() - old.keys()),
        "other_score": len(scores),
        "other_score_examples": [(p, old[p], new[p]) for p in sorted(scores)[:20]],
    }


def test_scores(test: pd.DataFrame, final: pd.DataFrame, world: gs.AllPairs) -> dict:
    """The test-set measures of matching_evaluation (PyDI's evaluator) and the F1 on all pairs of the test people."""
    is_final = pd.Series(test.index.isin(final.index), index=test.index)
    return {"pairs": len(test), **ev.gold_test(test, is_final), "all_pairs": world.score(final, "test")}


def evaluate_target(
    source: str,
    base: Baseline,
    records: dict[str, Path],
    blocked: dict,
    candidates: dict[str, Path],
    work: Path,
    models: dict,
    decision: dict,
    baseline_correspondences: list[dict],
    c: Configs,
    out_dir: Path,
    result: dict,
    say,
) -> tuple[dict, dict]:
    """Run control, fixed-model (b), and retrained (a) matching for one target, releasing large tables via gc."""
    say(f"{source}: control and matching")
    winner, chosen = models[source]["winner"], decision[source]
    old_table = pd.read_parquet(base.similarities[source])
    new_table = pd.read_parquet(work / sm.file(source))
    old_world = gs.AllPairs.read(*(base.gold[f] for f in gs.files(source).values()))
    world = gs.build_world(base.openalex, records[source], candidates[source], c.blocking["split_seed"])
    old_pairs, old_test, _ = labelled_pairs(source, old_table, base.gold)
    pairs, test, lost = labelled_pairs(source, new_table, base.gold)
    matcher = f"{winner['matcher']}/{winner['features']}"

    # 4. control: the baseline's winner refitted on the old data must give the baseline's correspondences
    model = cs.fit_fixed_matcher(
        winner, old_pairs[old_pairs.split == "train"], c.combine_scores["rule_weights"], c.combine_scores["seed"]
    )
    control = decided(old_table, model(old_table), chosen["threshold"], chosen["selection"])
    expected = [r for r in baseline_correspondences if r["source"] == source]
    got = dm.format_correspondences(source, control, matcher)
    if sorted((r["pair_id"], r["score"]) for r in got) != sorted((r["pair_id"], r["score"]) for r in expected):
        result["control"] = {"reproduced": False, source: control_differences(expected, got)}
        (out_dir / "robustness.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
        raise ControlFailed(
            f"{source}: the control does not reproduce the baseline: "
            f"{json.dumps(result['control'][source], default=str)[:1500]}"
        )
    result["control"][source] = {"correspondences": len(got)}

    # 5. (b) the same model on the new values
    final_b = decided(new_table, model(new_table), chosen["threshold"], chosen["selection"])
    # 6. (a) combine_scores and decide_matches again on the new values
    grid, won = cs.compare_models(new_table, pairs, world, c.combine_scores, lambda m: say(f"{source}: {m}"))
    row = won["row"]
    scored = new_table[cs.PAIR].assign(score=won["score"](new_table))
    decided_a, final_a = dm.decide(scored, row["threshold"], world, c.decide_matches)
    say(
        f"{source}: (a) {row['matcher']}/{row['features']}, threshold {decided_a['threshold']}, "
        f"{decided_a['selection']}: {len(final_a):,} correspondences; (b) {len(final_b):,}"
    )

    # 8. the test pairs that still exist
    kept = gs.pair_ids(source, old_test).isin(set(gs.pair_ids(source, test)))
    tests = {
        "baseline": test_scores(old_test[kept], control, old_world),
        "baseline_all_test_pairs": test_scores(old_test, control, old_world),
        "a": test_scores(test, final_a, world),
        "b": test_scores(test, final_b, world),
    }
    target_correspondences = {
        "old": {r["openalex_id"]: r for r in expected},
        "a": {
            r["openalex_id"]: r
            for r in dm.format_correspondences(source, final_a, f"{row['matcher']}/{row['features']}")
        },
        "b": {r["openalex_id"]: r for r in dm.format_correspondences(source, final_b, matcher)},
        "candidate_ids": set(old_table.source_id) | set(new_table.source_id),
    }
    target_summary = {
        "blocking": {
            "configuration": blocked["pairs"][source]["selected"],
            "candidate_pairs": len(new_table),
            "candidate_pairs_before": len(old_table),
            "held_out_test": blocked["pairs"][source]["held_out_test"],
        },
        "labelled_pairs_lost": sum(lost.values()),
        "labelled_pairs_lost_per_split": lost,
        "labelled_pairs": {"train_validation": len(pairs), "test": len(test)},
        "winner": {
            "baseline": {k: winner[k] for k in ("features", "matcher", "params", "threshold")},
            "a": {k: row[k] for k in ("features", "matcher", "params", "threshold")},
        },
        "decision": {
            "baseline": {k: chosen[k] for k in ("threshold", "selection", "correspondences")},
            "a": {k: decided_a[k] for k in ("threshold", "selection", "correspondences")},
            "b": {
                "threshold": chosen["threshold"],
                "selection": chosen["selection"],
                "correspondences": len(final_b),
            },
        },
        "winner_changed": (row["features"], row["matcher"]) != (winner["features"], winner["matcher"]),
        "params_changed": row["params"] != winner["params"],
        "threshold_changed": decided_a["threshold"] != chosen["threshold"],
        "selection_changed": decided_a["selection"] != chosen["selection"],
        "models_a": grid,
        "test": tests,
    }
    # the similarity tables and models of a target take gigabytes; the fusion needs the memory
    del old_table, new_table, world, old_world, old_pairs, old_test, pairs, test, model, control, won, scored
    del final_a, final_b
    gc.collect()
    return target_summary, target_correspondences
