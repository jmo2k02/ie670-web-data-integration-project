"""Overlap between two unified data sets (default: data/unified/dblp.jsonl and openalex.jsonl).

Two measurements, as in the project abstract (the ORCID iD is never a matching attribute):

1. Confirmed overlap: researchers whose ORCID iD occurs in both data sets.
2. Name matching, ORCID removed. Every record of the left set is looked up in the right set:
     exact normalised name (name or any name variant), one candidate -> "name_unique"
     several candidates, current affiliation picks one                 -> "name_affiliation"
     several candidates, no way to decide                              -> "ambiguous" (no match)
     no candidate                                                       -> "none"
   Each name match is then checked with the ORCID iDs: equal -> correct, different -> wrong,
   one side without iD -> unverified. Precision = correct / (correct + wrong).
   Estimated overlap = confirmed + unverified name matches x precision.

Writes data/overlap/<left>__<right>.json (summary + random wrong and correct name matches, sample_size in config.yaml).

    uv run overlap                                    # dblp vs openalex
    uv run overlap data/unified/dblp.jsonl data/unified/openalex_h12.jsonl
"""

import argparse
import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from wdi import DATA
from wdi.config import OVERLAP
from wdi.schema import UNIFIED, read

OUT = DATA / "overlap"
STOP = set(OVERLAP["affiliation_stopwords"])  # see config.yaml
NAME_MATCHES = ("name_unique", "name_affiliation")


def normalize(name: str | None) -> str:
    """Lowercase ASCII letters only: 'Jürgen Müller-Lüdenscheidt' -> 'jurgen muller ludenscheidt'."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z ]+", " ", name).split())


def tokens(text: str | None, stop=STOP) -> set[str]:
    return {t for t in normalize(text).split() if len(t) > 2 and t not in stop}


class NameIndex:
    def __init__(self, records: list[dict], stop=STOP):
        self.records, self.stop = records, stop
        self.by_name = defaultdict(list)
        for i, r in enumerate(records):
            for key in {normalize(n) for n in [r["name"], *r["name_variants"]]} - {""}:
                self.by_name[key].append(i)

    def match(self, rec: dict) -> tuple[str, dict | None]:
        cands = list(dict.fromkeys(i for n in [rec["name"], *rec["name_variants"]]
                                   for i in self.by_name.get(normalize(n), [])))
        if not cands:
            return "none", None
        if len(cands) == 1:
            return "name_unique", self.records[cands[0]]
        want = tokens(rec["current_affiliation"], self.stop)
        scored = sorted(((len(want & tokens(self.records[i]["current_affiliation"], self.stop)), i) for i in cands),
                        reverse=True)
        if scored[0][0] > 0 and scored[0][0] > scored[1][0]:
            return "name_affiliation", self.records[scored[0][1]]
        return "ambiguous", None


def pair(a: dict, b: dict, status: str) -> dict:
    keep = ("source_id", "name", "orcid", "current_affiliation", "paper_count")
    return {"status": status, "left": {k: a[k] for k in keep}, "right": {k: b[k] for k in keep}}


def overlap(left_path: Path, right_path: Path, affiliation_stopwords=None, sample_size: int | None = None,
            seed: int | None = None) -> dict:
    """The parameters default to the overlap section of config.yaml."""
    stop = STOP if affiliation_stopwords is None else set(affiliation_stopwords)
    left, right = list(read(left_path)), list(read(right_path))
    lo, ro = {r["orcid"] for r in left if r["orcid"]}, {r["orcid"] for r in right if r["orcid"]}
    idx = NameIndex(right, stop)

    status, check = Counter(), Counter()
    samples = defaultdict(list)
    for a in left:
        s, b = idx.match(a)
        status[s] += 1
        if b is None:
            continue
        verdict = ("correct" if a["orcid"] == b["orcid"] else "wrong") if a["orcid"] and b["orcid"] else "unverified"
        check[verdict] += 1
        samples[verdict].append(pair(a, b, s))

    matched = sum(status[s] for s in NAME_MATCHES)
    verified = check["correct"] + check["wrong"]
    precision = check["correct"] / verified if verified else None
    confirmed = len(lo & ro)
    rng = random.Random(OVERLAP["seed"] if seed is None else seed)
    n = OVERLAP["sample_size"] if sample_size is None else sample_size
    return {
        "left": {"file": left_path.name, "records": len(left), "with_orcid": len(lo)},
        "right": {"file": right_path.name, "records": len(right), "with_orcid": len(ro)},
        "confirmed_by_orcid": confirmed,
        "name_matching": {"status": dict(status), "matches": matched, "orcid_check": dict(check),
                          "precision": round(precision, 3) if precision is not None else None},
        "estimated_overlap": round(confirmed + check["unverified"] * precision) if precision is not None else None,
        "sample_wrong": rng.sample(samples["wrong"], min(n, len(samples["wrong"]))),
        "sample_correct": rng.sample(samples["correct"], min(n, len(samples["correct"]))),
    }


def write(left_path: Path, right_path: Path, out_dir: Path = OUT, **params) -> tuple[dict, Path]:
    """Compute the overlap and save it as <out_dir>/<left>__<right>.json; params go to overlap()."""
    res = overlap(left_path, right_path, **params)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{left_path.stem}__{right_path.stem}.json"
    out.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n")
    return res, out


def main() -> None:
    ap = argparse.ArgumentParser(description="Overlap of two unified data sets (ORCID-confirmed and by name)")
    ap.add_argument("left", nargs="?", type=Path, default=UNIFIED / "dblp.jsonl")
    ap.add_argument("right", nargs="?", type=Path, default=UNIFIED / "openalex.jsonl")
    args = ap.parse_args()

    res, out = write(args.left, args.right)

    L, R, nm = res["left"], res["right"], res["name_matching"]
    print(f"{L['file']}: {L['records']:,} records ({L['with_orcid']:,} ORCID iDs)")
    print(f"{R['file']}: {R['records']:,} records ({R['with_orcid']:,} ORCID iDs)\n")
    print(f"Confirmed by ORCID iD:  {res['confirmed_by_orcid']:,}")
    print(f"Name matches:           {nm['matches']:,}  {nm['status']}")
    print(f"  checked with ORCID:   {nm['orcid_check']}  -> precision {nm['precision']}")
    print(f"Estimated overlap:      {res['estimated_overlap']:,}" if res["estimated_overlap"] is not None else "")
    print(f"\n-> {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")


if __name__ == "__main__":
    main()
