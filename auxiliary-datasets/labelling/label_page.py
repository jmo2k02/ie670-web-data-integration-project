"""The data of the labelling page (scripts/label_page.html): the pairs people check (labels.to_check).

    uv run --env-file .env python scripts/label_page.py prod/probing@<version> prod/llm_labels@<version> \
        --out data/labels/label_page_pairs.json

Per target 100 random pairs the LLM labelled, and every test pair where the LLM's label is not the iD label;
with --rest-of-test <label_checks version>, every test pair nobody has checked (the whole test set by hand). The file
holds only the display fields the LLM read, so the people check blind. Publish it next to the page as pairs.json.
The page gives its owner label_checks.jsonl to download; register that with the register_dataset job: dataset
label_checks, files {label_checks.jsonl: <path>}, inputs {prod/probing: <probing version>, prod/llm_labels: <version>}.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from wdi.core import datasets as ds
from wdi.core.schema import read
from wdi.identity_resolution import labels


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("probing", help="the probing version of the pool")
    p.add_argument("llm_labels", help="the llm_labels version registered against it")
    p.add_argument("--out", type=Path, default=Path("data/labels/label_page_pairs.json"))
    p.add_argument("--per-target", type=int, default=100)
    p.add_argument("--rest-of-test", metavar="LABEL_CHECKS",
                   help="instead: every test pair that this label_checks version has no check of")
    a = p.parse_args()
    probing = ds.version(a.probing)
    pairs = labels.pool_of({name: ds.path(probing.id, name) for name in probing.files})
    llm_version = ds.version(a.llm_labels)
    llm = {r["pair_id"]: r["label"] for r in read(ds.path(llm_version.id, labels.LLM_FILE))}
    if a.rest_of_test:
        checks = ds.version(a.rest_of_test)
        chosen = labels.rest_of_test(pairs, {r["pair_id"] for r in read(ds.path(checks.id, labels.CHECKS_FILE))})
    else:
        chosen = labels.to_check(pairs, llm, a.per_target)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(labels.page_pairs(chosen), ensure_ascii=False, separators=(",", ":"))
    a.out.write_text(data.replace("\ufffd", "?"))  # characters the sources lost already; artifacts refuse U+FFFD
    by_id = labels.id_labels(pairs)
    kinds = Counter((r["source"], "rest of test" if a.rest_of_test else "test, LLM not iD"
                     if r["split"] == "test" and llm[r["pair_id"]] != by_id[r["pair_id"]] else "sample") for r in chosen)
    print(f"{len(chosen)} pairs in {a.out}: {dict(sorted(kinds.items()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
