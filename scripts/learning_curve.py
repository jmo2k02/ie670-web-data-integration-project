"""Learning curve of the winning matchers: retrain on a growing share of the training pairs of the gold standard of
metric extremes (run 9136d15e) and measure the F1 on all pairs of the validation researchers. Each share draws whole
OpenAlex records, like the grouped cross-validation, and repeats with several seeds. Same procedure as
combine_scores and matcher_sensitivity: grid search with grouped 3-fold CV, threshold tuned on the validation gold
pairs, then the threshold sweep of decide_matches (local selection). No writes besides the output file.

    uv run --env-file ../source/.env python scripts/learning_curve.py <out.json>

Results and their use in the report: docs/report-notes/gold-standard.md."""

import json
import sys
import time
import warnings

import numpy as np
import pandas as pd

from wdi import datasets as ds
from wdi.config import CONFIG
from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm

warnings.filterwarnings("ignore")
GOLD = ds.version("prod/gold_standard@20261116-164936-9136d15e")
SIM = ds.version("prod/similarity_metrics@20261114-013441-be4101b6")
WINNERS = {"dblp": ("all", "random_forest"), "orcid": ("name_works", "xgboost")}
SHARES = (0.1, 0.25, 0.5, 0.75)
REPEATS = 5
c = CONFIG["combine_scores"]
sweep = CONFIG["decide_matches"]["thresholds"]


def subsample(train: pd.DataFrame, share: float, seed: int) -> pd.DataFrame:
    """Whole OpenAlex records, so all pairs of a record stay together."""
    records = np.sort(train.s.unique())
    rng = np.random.default_rng(seed)
    keep = rng.choice(records, size=max(2, round(share * len(records))), replace=False)
    return train[train.s.isin(keep)]


def measure(target, features, matcher, train, valid, table, world, share, seed) -> dict:
    columns = sm.FEATURE_SETS[features]
    t0 = time.time()
    score, params, _ = cs.fit_matcher(matcher, columns, train, c["rule_weights"], c["seed"])
    threshold = cs.best_threshold(valid.label.to_numpy(), score(valid))
    gold_f1 = gs.on_gold(valid.label.to_numpy(), score(valid) >= threshold)["f1"]
    scores = score(table)
    tuned = world.score(table[scores >= threshold], "validation")["f1"]
    best = max(((t, world.score(table[scores >= t], "validation")["f1"]) for t in [threshold, *sweep]),
               key=lambda x: x[1])
    return {"target": target, "features": features, "matcher": matcher, "share": share, "seed": seed,
            "train_pairs": len(train), "train_matches": int(train.label.sum()), "params": params,
            "gold_f1": gold_f1, "all_pairs_f1_tuned": tuned, "all_pairs_f1_best": best[1],
            "best_threshold": best[0], "seconds": round(time.time() - t0, 1)}


out = []
for target, (features, matcher) in WINNERS.items():
    table = pd.read_parquet(ds.path(SIM.id, sm.file(target)))
    pairs = gs.labelled(target, table, gs.read_gold(ds.path(GOLD.id, gs.GOLD), target, ("train", "validation")))
    world = gs.AllPairs.read(*(ds.path(GOLD.id, f) for f in gs.files(target).values()))
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    runs = [(share, seed) for share in SHARES for seed in range(REPEATS)] + [(1.0, 0)]
    for share, seed in runs:
        part = train if share == 1.0 else subsample(train, share, seed)
        row = measure(target, features, matcher, part, valid, table, world, share, seed)
        out.append(row)
        print(json.dumps(row), flush=True)
json.dump(out, open(sys.argv[1], "w"), indent=1)
