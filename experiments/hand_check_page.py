"""The data of the hand-check page (scripts/hand_check_page.html): the correspondences of matching_evaluation's
hand_check.jsonl, whose DBLP record has no ORCID iD, so no label can check them.

    uv run --env-file .env python scripts/hand_check_page.py prod/matching_evaluation@<version> \
        --out data/labels/hand_check_pairs.json

Each pair shows what the labelling page shows (probing.shown: names, affiliation, years, paper count, titles with the
shared ones marked, profile links), no score and no iD, so the check is blind. Inline the file into the page as
<script id="pairs-data" type="application/json">. The page gives its owner hand_check.txt (JSON Lines) to download.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from wdi.core import datasets as ds
from wdi.core.schema import read
from wdi.core.settings import load_pipeline_config
from wdi.identity_resolution import labels, probing

FILES = {"prod/openalex_recent_unified": "openalex_recent.jsonl", "prod/dblp_unified": "dblp.jsonl"}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("evaluation", help="the matching_evaluation version")
    p.add_argument("--out", type=Path, default=Path("data/labels/hand_check_pairs.json"))
    a = p.parse_args()
    evaluation = ds.version(a.evaluation)
    rows = list(read(ds.path(evaluation.id, "hand_check.jsonl")))
    metrics = ds.version(evaluation.inputs["prod/similarity_metrics"])
    table = pd.read_parquet(ds.path(metrics.id, "dblp_similarities.parquet"), columns=["openalex_id", "source_id", "s", "t"])
    at = {(r.openalex_id, r.source_id): (int(r.s), int(r.t)) for r in table.itertuples()}
    pos = [at[(r["openalex_id"], r["source_id"])] for r in rows]
    files = {name: ds.path(ds.version(metrics.inputs[name]).id, f) for name, f in FILES.items()}
    seed = probing.records_at(files["prod/openalex_recent_unified"], {s for s, _ in pos})
    other = probing.records_at(files["prod/dblp_unified"], {t for _, t in pos})
    c = load_pipeline_config().probing.model_dump()
    pairs = []
    for r, (s, t) in zip(rows, pos):
        pair_id = f"dblp|{r['source_id']}|{r['openalex_id']}"
        pairs.append({"k": labels.page_key(pair_id), "pair_id": pair_id, "target_source": "dblp",
                      "openalex": probing.shown(seed[s], other[t], c), "target": probing.shown(other[t], seed[s], c)})
    a.out.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
    a.out.write_text(data.replace("�", "?"))  # artifacts refuse U+FFFD
    print(f"{len(pairs)} pairs in {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
