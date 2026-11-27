"""Evaluation of matching (WDI05, section 4), the stage matching_evaluation: the only reader of the test split.

Per target, evaluation.json holds the baseline (the title partner of CONTEXT.md), every model of combine_scores, the
threshold sweep and the selections of decide_matches, and the final matcher on the test people: on the shared test set
of gold_standard (with PyDI's evaluator; the same pairs whatever the strategy of the gold standard) and on all their
pairs (slide 36), plus what it gets wrong. hand_check.jsonl lists
correspondences of target records without an iD, which no label can check, for checking by hand (same_person).

Reads similarity_metrics, gold_standard and decide_matches; the models of combine_scores come from decision.json,
the scores of the correspondences from correspondences.jsonl.
"""

import json
import random
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import decide_matches as dm
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm
from wdi.core.schema import read

OUTPUTS = ("hand_check.jsonl", "evaluation.json")


def title_partners(table: pd.DataFrame, min_shared: int) -> pd.Series:
    """The baseline: the title partner of CONTEXT.md, the rule of overlap.DoiMatcher on titles instead of DOIs."""
    return table.mutual_best & (table.shared_titles >= min_shared)


def gold_test(test: pd.DataFrame, is_final: pd.Series) -> dict:
    """The read of the test set, with PyDI's evaluator."""
    from PyDI.entitymatching import EntityMatchingEvaluator

    ids = lambda f: pd.DataFrame({"id1": f.s.astype(str), "id2": f.t.astype(str)}).reset_index(drop=True)
    found = ids(test[is_final]).assign(score=1.0, notes="")
    truth = ids(test).assign(label=test.label.astype(int).to_numpy())
    with tempfile.TemporaryDirectory() as tmp:
        r = EntityMatchingEvaluator.evaluate_matching(found, truth, out_dir=tmp)
    return {k: round(float(r[k]), 4) for k in ("precision", "recall", "f1")}


def errors(table: pd.DataFrame, final: pd.DataFrame, world: gs.AllPairs, seed: int, n: int = 25) -> dict:
    """What the final matcher gets wrong, by likely cause, with examples for reading by hand."""
    rng = random.Random(seed)
    described = table.set_index(["s", "t"])
    found = set(zip(final.s, final.t))
    wrong = [p for p, label in zip(zip(final.s, final.t), world.pairs.label.loc[final.index]) if label == 0]
    known = {(k.s, k.t): k for k in world.known.itertuples()}
    missed = set(known) - found
    compared = set(zip(table.s, table.t))

    def show(p) -> dict:
        if p in compared:
            d = described.loc[p]
            return {"openalex": d.openalex_name, "openalex_id": d.openalex_id, "target": d.target_name,
                    "target_id": d.source_id, "shared_titles": int(d.shared_titles),
                    "name_jaro_winkler": round(float(d.name_jaro_winkler), 3)}
        k = known[p]
        return {"openalex": k.openalex_name, "openalex_id": k.openalex_id, "target": k.target_name,
                "target_id": k.source_id, "shared_titles": 0, "name_jaro_winkler": None}

    same_name = sum(described.loc[p, "name_jaro_winkler"] >= 0.9 for p in wrong)
    return {"false_positives": len(wrong), "false_positives_same_name": int(same_name),
            "false_positives_other_name": len(wrong) - int(same_name),
            "false_negatives": len(missed), "false_negatives_not_compared": len(missed - compared),
            "false_negatives_no_shared_title": int(sum(p in compared and described.loc[p, "shared_titles"] == 0
                                                       for p in missed)),
            "sample_false_positives": [show(p) for p in rng.sample(sorted(wrong), min(n, len(wrong)))],
            "sample_false_negatives": [show(p) for p in rng.sample(sorted(missed), min(n, len(missed)))]}


def counted(pairs: pd.DataFrame) -> dict:
    return {"pairs": len(pairs),
            "split": pairs.groupby("split").label.agg(["size", "sum"]).astype(int).to_dict("index"),
            "kind": pairs.kind.value_counts().to_dict()}


def evaluate(records: dict, table: pd.DataFrame, pairs: pd.DataFrame, test: pd.DataFrame, world: gs.AllPairs,
             decision: dict, final: pd.DataFrame, c: dict) -> dict:
    """The evaluation of one target. records: its counts in similarity_metrics.json; table: its similarity table;
    pairs: its gold pairs, test: its test set (gold_standard.labelled); decision: its entry in decision.json, with
    the models of combine_scores; final: the rows of table that became correspondences, with their score."""
    baseline = title_partners(table, c["baseline_min_shared_titles"])
    is_final = pd.Series(test.index.isin(final.index), index=test.index)
    winner, known = decision["winner"], world.known
    evaluation = {
        "records": {"seed": records["seed_records"], "target": records["target_records"], "candidates": len(table),
                    "known_pairs": len(known),
                    "known_pairs_per_split": {k: int((known.target_split == k).sum()) for k in gs.SPLITS}},
        "gold": counted(pairs),
        "test_set": counted(test),
        "baseline": {"name": "title partner", "min_shared_titles": c["baseline_min_shared_titles"],
                     "pairs": int(baseline.sum()), "test_all_pairs": world.score(table[baseline], "test"),
                     "test": gs.on_gold(test.label.to_numpy(), baseline.loc[test.index].to_numpy()),
                     "all_records": world.score(table[baseline])},
        "models": decision["models"],
        "threshold": decision["sweep"],
        "selection": decision["selections"],
        "final": {"features": winner["features"], "matcher": winner["matcher"], "params": winner["params"],
                  "threshold": decision["threshold"], "selection": decision["selection"],
                  "correspondences": len(final), "test_all_pairs": world.score(final, "test"),
                  "all_records": world.score(final), "test": gold_test(test, is_final),
                  "importance": winner["importance"]},
    }
    evaluation["errors"] = errors(table, final, world, c["seed"])
    return evaluation


def hand_check(source: str, final: pd.DataFrame, world: gs.AllPairs, n: int, rng: np.random.Generator):
    """n random correspondences whose target record has no iD (no target split)."""
    unchecked = final[world.pairs.target_split.loc[final.index].isna().to_numpy()]
    picked = unchecked.loc[rng.choice(unchecked.index, min(n, len(unchecked)), replace=False)]
    text = lambda v: None if pd.isna(v) else v
    for p in picked.itertuples():
        yield {"source": source, "openalex_id": p.openalex_id, "openalex_name": p.openalex_name,
               "openalex_affiliation": text(p.openalex_affiliation), "source_id": p.source_id,
               "target_name": p.target_name, "target_affiliation": text(p.target_affiliation),
               "score": round(float(p.score), 4), "shared_titles": int(p.shared_titles), "same_person": None}


def final_pairs(source: str, table: pd.DataFrame, correspondences: Path) -> pd.DataFrame:
    """The rows of the similarity table that became correspondences, in their order, with the combined score (rounded
    as in correspondences.jsonl)."""
    found = [r for r in read(correspondences) if r["source"] == source]
    row = pd.Series(table.index, index=gs.pair_ids(source, table))
    return table.loc[row.loc[[r["pair_id"] for r in found]].to_numpy()].assign(score=[r["score"] for r in found])


def run(similarities: dict[str, Path], gold: dict[str, Path], decided: dict[str, Path], out_dir: Path, c: dict,
        say=lambda m: None) -> dict:
    """The evaluation of every target from the files of similarity_metrics, gold_standard and decide_matches. Writes
    OUTPUTS into out_dir and returns evaluation.json."""
    records = json.loads(similarities["similarity_metrics.json"].read_text(encoding="utf-8"))
    decisions = json.loads(decided["decision.json"].read_text(encoding="utf-8"))
    evaluation, rng = {}, np.random.default_rng(c["seed"])
    with open(out_dir / "hand_check.jsonl", "w", encoding="utf-8") as out:
        for source, decision in decisions.items():
            if "skipped" in decision:
                evaluation[source] = decision
                continue
            table = pd.read_parquet(similarities[sm.file(source)])
            pairs = gs.labelled(source, table, gs.read_gold(gold[gs.GOLD], source, ("train", "validation")))
            test = gs.labelled(source, table, gs.read_gold(gold[gs.TEST], source, ("test",)))
            world = gs.AllPairs.read(*(gold[f] for f in gs.files(source).values()))
            final = final_pairs(source, table, decided[dm.OUTPUTS[0]])
            evaluation[source] = evaluate(records[source], table, pairs, test, world, decision, final, c)
            test = evaluation[source]["final"]["test_all_pairs"]
            say(f"{source}: test precision {test['precision']}, recall {test['recall']}, F1 {test['f1']}")
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n"
                           for r in hand_check(source, final, world, c["hand_check_pairs"], rng))
    (out_dir / "evaluation.json").write_text(json.dumps(evaluation, indent=2, ensure_ascii=False, default=str) + "\n",
                                             encoding="utf-8")
    return evaluation
