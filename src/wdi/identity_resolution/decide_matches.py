"""Decide match or non-match (WDI05, slide 21), then global matching (slide 19): which candidate pairs become
correspondences, from the combined scores.

The gold standard has far more hard pairs than the data, so the threshold tuned on its validation pairs is too low
for the data: the threshold (that one or one of thresholds), then the selection (SELECTIONS), are chosen by F1 on
all pairs of the validation people. Only the validation split is read here.

Reads only combine_scores (the scored pairs, with their ids and record positions; models.json) and gold_standard.

Outputs: correspondences.jsonl (one line per correspondence) and decision.json (per target the threshold sweep, the
selections compared, the chosen threshold and selection, the number of correspondences, and the winner and every
model of models.json, for matching_evaluation).
"""

import json
from pathlib import Path

import pandas as pd

from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import gold_standard as gs

SELECTIONS = ("all_above", "greedy", "bipartite", "stable")
OUTPUTS = ("correspondences.jsonl", "decision.json")


def select(pairs: pd.DataFrame, how: str) -> pd.DataFrame:
    """The pairs that become correspondences. all_above: local matching; the others global 1:1 matching (slide 19).
    The records are passed to PyDI as integers (seed s, target -(t + 1)): PyDI's bipartite matching walks a set of the
    ids, and the order of a set of strings changes with Python's hash seed, so string ids broke ties differently in
    every process."""
    if how == "all_above" or pairs.empty:
        return pairs
    from PyDI.entitymatching import GreedyOneToOneMatchingAlgorithm, MaximumBipartiteMatching, StableMatching

    clusterer = {"greedy": GreedyOneToOneMatchingAlgorithm, "bipartite": MaximumBipartiteMatching,
                 "stable": StableMatching}[how]()
    out = clusterer.cluster(pd.DataFrame({"id1": pairs.s.astype(int).to_numpy(),
                                          "id2": -(pairs.t.astype(int).to_numpy() + 1),
                                          "score": pairs.score.astype(float).to_numpy(), "notes": ""}))
    keep = set(zip(out.id1.astype(int), -(out.id2.astype(int)) - 1))
    return pairs[[p in keep for p in zip(pairs.s, pairs.t)]]


def decide(scored: pd.DataFrame, tuned: float, world: gs.AllPairs, c: dict) -> tuple[dict, pd.DataFrame]:
    """The decision on the scored pairs (s, t, score) and the correspondences; tuned: the threshold of the winner on
    the validation gold pairs."""
    sweep = [{"threshold": float(t), **world.score(scored[scored.score >= t], "validation")}
             for t in [tuned, *c["thresholds"]]]
    threshold = max(sweep, key=lambda s: s["f1"])["threshold"]
    above = scored[scored.score >= threshold]
    selections = [{"selection": s, **world.score(select(above, s), "validation")} for s in c["selections"]]
    how = max(selections, key=lambda s: s["f1"])["selection"]
    final = select(above, how)
    return {"sweep": sweep, "selections": selections, "threshold": threshold, "selection": how,
            "correspondences": len(final)}, final


def format_correspondences(source: str, final: pd.DataFrame, matcher: str) -> list[dict]:
    """Format decided pairs as the JSONL records written to correspondences.jsonl."""
    return [
        {
            "pair_id": f"{source}|{b}|{a}",
            "openalex_id": a,
            "source": source,
            "source_id": b,
            "score": round(float(score), 4),
            "matcher": matcher,
        }
        for a, b, score in zip(final.openalex_id, final.source_id, final.score)
    ]


def run(gold: dict[str, Path], combined: dict[str, Path], out_dir: Path, c: dict, say=lambda m: None) -> dict:
    """The correspondences of every target that combine_scores did not skip, from the files of gold_standard and
    combine_scores. Writes OUTPUTS into out_dir; decision.json is the result."""
    models = json.loads(combined["models.json"].read_text(encoding="utf-8"))
    decision = {}
    with open(out_dir / "correspondences.jsonl", "w", encoding="utf-8") as out:
        for source, model in models.items():
            if "skipped" in model:
                decision[source] = model
                continue
            scored = pd.read_parquet(combined[cs.file(source)])  # s, t, score, ids; in the order of the similarities
            world = gs.AllPairs.read(*(gold[f] for f in gs.files(source).values()))
            winner = model["winner"]
            decided, final = decide(scored, winner["threshold"], world, c)
            decision[source] = {**decided, "winner": winner, "models": model["models"]}
            say(f"{source}: threshold {decided['threshold']}, {decided['selection']}: {len(final):,} correspondences")
            matcher = f"{winner['matcher']}/{winner['features']}"
            for row in format_correspondences(source, final, matcher):
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out_dir / "decision.json").write_text(json.dumps(decision, indent=2, ensure_ascii=False, default=str) + "\n",
                                           encoding="utf-8")
    return decision
