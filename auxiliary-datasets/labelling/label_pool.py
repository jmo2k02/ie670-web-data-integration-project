"""Label the labelling pool with an LLM (docs/adr/0002): headless Claude Code, outside Dagster, resumable.

    uv run --env-file .env python scripts/label_pool.py prod/probing@<version> --part random \
        --out data/labels/llm_labels.jsonl --wait-minutes 30
    uv run python scripts/label_pool.py data/pool/dblp_labelling_pool.jsonl --limit 5

POOL is a file of the labelling pool (<target>_labelling_pool.jsonl) or a probing version, whose pool files are
downloaded (that needs the settings of .env). Pairs that keep their iD label (label_by "id": today's iD rule only)
are left out; the others are asked in a random but fixed order, so a batch mixes targets, parts and iD labels. The answers are appended to --out (llm_labels.jsonl); pairs it answers
already are skipped, so after a usage limit the same command continues. With --wait-minutes the run waits after a
failed call and tries again, for a run overnight.

The LLM reads only the display fields of a pair (wdi.identity_resolution.labels.shown), with the prompt of
scripts/label_prompt.md. Register the answers afterwards with the register_dataset job: dataset llm_labels, files
{llm_labels.jsonl: <path>}, inputs {prod/probing: <the probing version of the pool>}.
"""

import argparse
from pathlib import Path

from wdi.identity_resolution import labels


def pool_files(ref: str) -> list[Path]:
    if Path(ref).exists():
        return [Path(ref)]
    from wdi.core import datasets as ds

    v = ds.version(ref)
    return [ds.path(v.id, name) for name in sorted(v.files) if name.endswith("_labelling_pool.jsonl")]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("pool", nargs="+", help="pool files or probing versions")
    p.add_argument("--out", type=Path, default=Path(labels.LLM_FILE))
    p.add_argument("--part", choices=["random", "corner", "all"], default="all")
    p.add_argument("--source", choices=["dblp", "orcid", "all"], default="all")
    p.add_argument("--limit", type=int, default=0, help="label at most this many pairs (0: all)")
    p.add_argument("--batch", type=int, default=10, help="pairs per call")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--effort", default="medium")
    p.add_argument("--wait-minutes", type=float, default=0,
                   help="after a failed call (e.g. a usage limit) wait this long and try again (0: stop)")
    a = p.parse_args()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    pairs = labels.to_label(r for r in labels.pool(f for ref in a.pool for f in pool_files(ref)).values()
                            if a.part in ("all", r["part"]) and a.source in ("all", r["source"]))
    if a.limit:
        done = labels.answered(a.out)
        pairs = [r for r in pairs if r["pair_id"] not in done][:a.limit]
    new = labels.label(pairs, a.out, a.model, a.effort, a.batch, a.wait_minutes)
    left = len({r["pair_id"] for r in pairs} - labels.answered(a.out))
    print(f"{new} new answers in {a.out}; {left} of the selected pairs still unanswered")
    return 0 if not left else 1


if __name__ == "__main__":
    raise SystemExit(main())
