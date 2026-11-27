"""How much of the official ORCID labelling pool survives if orcid_unified changes?

A control: official orcid_unified            (must reproduce the official pool)
B fix:     PR #5 orcid.py on the old export
C refresh: PR #5 orcid.py on the refreshed export (orcid_new.json)

Each: blocking -> similarity_metrics -> probing for the ORCID target only, with the configs of the official versions.
Nothing is registered. Usage: uv run python scripts/measure_pool.py <dir> [A,B,C]; <dir> holds orcid_fixed.py
(git show pr5:src/wdi/orcid.py) and orcid_new.json (case C). Output: <dir>/pool_measure/<case>/ and summary.json.
Result 2026-11-27: A 1401/1401 kept; B 1386 kept, 15 corner cases replaced; C 1331 kept, 70 replaced; all
official pool pairs still candidate pairs in B and C.
"""

import importlib.util
import json
import sys
import time
from collections import Counter
from pathlib import Path

from wdi.core import datasets as ds
from wdi.identity_resolution import blocking, probing, similarity_metrics

S = Path(sys.argv[1])
OUT = S / "pool_measure"
CASES = sys.argv[2].split(",") if len(sys.argv) > 2 else ["A", "B", "C"]

BLOCKING = "prod/blocking@20261110-190723-662aeb7f"
SIMILARITY = "prod/similarity_metrics@20261114-013441-be4101b6"
PROBING = "prod/probing@20261114-020209-03db8a10"
LLM = "prod/llm_labels@20261114-123801-0e2bb09e"
CHECKS = {"official": "prod/label_checks@20261116-163443-6489c982",
          "newest": "prod/label_checks@20261125-211345-9e652592"}
OPENALEX = ds.path("prod/openalex_recent_unified@20261101-134544-d57c7d64", "openalex_recent.jsonl")


def config(vid):
    name = vid.split("@")[0]
    return ds.versions(name).loc[vid, "config"]


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


spec = importlib.util.spec_from_file_location("orcid_fixed", S / "orcid_fixed.py")
orcid_fixed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orcid_fixed)


def orcid_records(case, d):
    if case == "A":
        return ds.path("prod/orcid_unified@20261104-190725-bdf4f0c0", "orcid.jsonl"), None
    export = (ds.path("prod/orcid_export@20261031-232034-70958a21", "orcid.json") if case == "B"
              else S / "orcid_new.json")
    profile = orcid_fixed.convert(Path(export), name="orcid", out_dir=d)
    return d / "orcid.jsonl", {k: profile.get(k) for k in ("read", "records", "skipped", "schema_problems")}


def ids(path, key="pair_id"):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


official_pool = {r["pair_id"]: r for r in ids(ds.path(PROBING, probing.file("orcid")))}


def labels_file(vid, kind):
    from wdi.identity_resolution import labels
    return ds.path(vid, labels.LLM_FILE if kind == "llm" else labels.CHECKS_FILE)


llm_ids = {r["pair_id"] for r in ids(labels_file(LLM, "llm"))}
check_ids = {k: {r["pair_id"] for r in ids(labels_file(v, "checks"))} & official_pool.keys() for k, v in CHECKS.items()}  # ORCID pairs

summary = json.loads((OUT / "summary.json").read_text()) if (OUT / "summary.json").exists() else {}
for case in CASES:
    d = OUT / case
    d.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    rec, profile = orcid_records(case, d)
    log(f"{case}: records {rec} {profile}")
    b = blocking.run(OPENALEX, {"orcid": rec}, d, config(BLOCKING), log)["pairs"]["orcid"]
    log(f"{case}: blocking {b['held_out_test']}")
    cand = d / blocking.files("orcid")["candidates"]
    similarity_metrics.run(OPENALEX, {"orcid": (rec, cand)}, d, config(SIMILARITY), log)
    p = probing.run(OPENALEX, {"orcid": (rec, d / similarity_metrics.file("orcid"))}, d, config(PROBING),
                    config(BLOCKING)["split_seed"], log)["orcid"]
    pool = {r["pair_id"]: r for r in ids(d / probing.file("orcid"))}
    kept = pool.keys() & official_pool.keys()
    new = pool.keys() - official_pool.keys()
    part = lambda r: f"{r.get('part')}.{r.get('split', r.get('set', ''))}"
    summary[case] = {
        "orcid_records": profile,
        "candidate_pairs": b["held_out_test"]["candidate_pairs"],
        "pair_completeness": b["held_out_test"]["pair_completeness"],
        "eligible_pairs": p.get("eligible_pairs"),
        "pool": len(pool), "official_pool": len(official_pool),
        "kept": len(kept), "new": len(new), "dropped": len(official_pool.keys() - pool.keys()),
        "new_by_part": dict(Counter(part(pool[i]) for i in new)),
        "dropped_by_part": dict(Counter(part(official_pool[i]) for i in official_pool.keys() - pool.keys())),
        "new_needing_llm_label": len(pool.keys() - llm_ids),
        "label_by_llm": p.get("label_by_llm"),
        "official_checks_kept": len(check_ids["official"] & pool.keys()), "official_checks": len(check_ids["official"]),
        "newest_checks_kept": len(check_ids["newest"] & pool.keys()), "newest_checks": len(check_ids["newest"]),
        "seconds": round(time.perf_counter() - t),
    }
    log(f"{case}: {json.dumps(summary[case])}")
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
