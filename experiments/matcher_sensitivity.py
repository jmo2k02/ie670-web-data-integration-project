"""Sensitivity of the matchers to the hand-set settings: random forest trees (100/300/1000) and XGBoost learning
rate (0.05/0.1/0.3, 300 trees). Same data and procedure as combine_scores on the gold standard of metric extremes
(run 9136d15e): grid search with grouped 3-fold CV, threshold tuned on the validation gold pairs, then the
threshold sweep of decide_matches on all pairs of the validation researchers (local selection). No writes.

    uv run --env-file .env python scripts/matcher_sensitivity.py <out.json>

Results and their use in the report: docs/report-notes/gold-standard.md."""

import json
import sys
import time
import warnings

import numpy as np

from wdi.core import datasets as ds
from wdi.core.settings import load_pipeline_config
from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm

warnings.filterwarnings("ignore")
_CFG = load_pipeline_config()
GOLD = ds.version("prod/gold_standard@20261116-164936-9136d15e")
SIM = ds.version("prod/similarity_metrics@20261114-013441-be4101b6")
c = _CFG.combine_scores.model_dump()
sweep = _CFG.decide_matches.thresholds
SETTINGS = [("random_forest", {"n_estimators": n}) for n in (100, 300, 1000)] + \
           [("xgboost", {"learning_rate": lr}) for lr in (0.05, 0.1, 0.3)]
original = cs.learner
out = []
for source in ("dblp", "orcid"):
    import pandas as pd
    table = pd.read_parquet(ds.path(SIM.id, sm.file(source)))
    pairs = gs.labelled(source, table, gs.read_gold(ds.path(GOLD.id, gs.GOLD), source, ("train", "validation")))
    world = gs.AllPairs.read(*(ds.path(GOLD.id, f) for f in gs.files(source).values()))
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    for features in ("name_works", "all"):
        columns = sm.FEATURE_SETS[features]
        for matcher, setting in SETTINGS:
            def learner(name, seed, setting=setting):
                model, grid = original(name, seed)
                model.set_params(**setting)
                return model, grid
            cs.learner = learner
            t0 = time.time()
            score, params, _ = cs.fit_matcher(matcher, columns, train, c["rule_weights"], c["seed"])
            threshold = cs.best_threshold(valid.label.to_numpy(), score(valid))
            gold_f1 = gs.on_gold(valid.label.to_numpy(), score(valid) >= threshold)["f1"]
            scores = score(table)
            tuned = world.score(table[scores >= threshold], "validation")["f1"]
            best = max(((t, world.score(table[scores >= t], "validation")["f1"]) for t in [threshold, *sweep]),
                       key=lambda x: x[1])
            row = {"target": source, "features": features, "matcher": matcher, **setting, "params": params,
                   "gold_f1": gold_f1, "all_pairs_f1_tuned": tuned, "all_pairs_f1_best": best[1],
                   "best_threshold": best[0], "seconds": round(time.time() - t0, 1)}
            out.append(row)
            print(json.dumps(row), flush=True)
cs.learner = original
json.dump(out, open(sys.argv[1], "w"), indent=1)
