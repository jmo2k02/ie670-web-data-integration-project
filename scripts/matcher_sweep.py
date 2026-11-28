"""Every combination of combine_scores (feature set x matcher) at the threshold tuned on the validation gold pairs and
after the threshold sweep of decide_matches, both on all pairs of the validation researchers (local selection).
Same data and procedure as combine_scores on the gold standard of metric extremes (run 9136d15e). No writes.

    uv run --env-file .env python scripts/matcher_sweep.py <out.json>

Results and their use in the report (column "best" of the matcher table): docs/report-notes/gold-standard.md."""

import json
import sys
import warnings

import pandas as pd

from wdi import datasets as ds
from wdi.config import CONFIG
from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm

warnings.filterwarnings("ignore")
GOLD = ds.version("prod/gold_standard@20261116-164936-9136d15e")
SIM = ds.version("prod/similarity_metrics@20261114-013441-be4101b6")
c = CONFIG["combine_scores"]
sweep = CONFIG["decide_matches"]["thresholds"]
out = []
for source in ("dblp", "orcid"):
    table = pd.read_parquet(ds.path(SIM.id, sm.file(source)))
    pairs = gs.labelled(source, table, gs.read_gold(ds.path(GOLD.id, gs.GOLD), source, ("train", "validation")))
    world = gs.AllPairs.read(*(ds.path(GOLD.id, f) for f in gs.files(source).values()))
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    for features in c["feature_sets"]:
        columns = sm.FEATURE_SETS[features]
        for matcher in c["matchers"]:
            score, params, _ = cs.fit_matcher(matcher, columns, train, c["rule_weights"], c["seed"])
            threshold = cs.best_threshold(valid.label.to_numpy(), score(valid))
            scores = score(table)
            f1 = {t: world.score(table[scores >= t], "validation")["f1"] for t in [threshold, *sweep]}
            best = max(f1, key=f1.get)
            row = {"target": source, "features": features, "matcher": matcher, "params": params,
                   "gold_f1": gs.on_gold(valid.label.to_numpy(), score(valid) >= threshold)["f1"],
                   "tuned_threshold": round(threshold, 4), "all_pairs_f1_tuned": f1[threshold],
                   "best_threshold": round(float(best), 4), "all_pairs_f1_best": f1[best]}
            out.append(row)
            print(json.dumps(row), flush=True)
json.dump(out, open(sys.argv[1], "w"), indent=1)
