"""Overlap between two unified data sets (default: data/unified/dblp.jsonl and openalex.jsonl).

Three measurements (the ORCID iD is never a matching attribute):

1. Confirmed overlap: researchers whose ORCID iD occurs in both data sets.
2. Confirmed by DOI: every record of the left set is compared with the right records it shares DOIs with
   (DOIs in the works of both). Co-authors share DOIs too, so the DOI partner is the one right record with
   the most shared DOIs, and that right record must share the most with this left record as well (mutual):
   a student whose advisor is on the other side only is no partner of the advisor. A tie for the most means
   no partner. With at least min_shared_dois (config.yaml) the record is confirmed by DOI. Each DOI partner is
   checked with the ORCID iDs like a name match (precision).
3. Name matching, ORCID removed. Every record of the left set is looked up in the right set:
     exact normalised name (name or any name variant), one candidate -> "name_unique"
     several candidates, current affiliation picks one                 -> "name_affiliation"
     several candidates, no way to decide                              -> "ambiguous" (no match)
     no candidate                                                       -> "none"
   Each name match is then checked with the ORCID iDs: equal -> correct, different -> wrong,
   one side without iD -> unverified. Precision = correct / (correct + wrong).
   Estimated overlap = confirmed + unverified name matches x precision.

Writes data/overlap/<left>__<right>.json (summary + random wrong and correct name matches and DOI partners,
sample_size in config.yaml), checked against wdi.overlap_schema.OverlapResult.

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
from wdi.core.schema import UNIFIED, read
from wdi.core.settings import load_pipeline_config
from wdi.reports.overlap_schema import OverlapResult

_OVERLAP_CFG = load_pipeline_config().overlap
OUT = DATA / "overlap"
STOP = set(_OVERLAP_CFG.affiliation_stopwords)  # see config.yaml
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


def dois(rec: dict) -> set[str]:
    """The DOIs of the record's works (already bare and lowercase in the unified data)."""
    return {w["doi"] for w in rec.get("works") or [] if w["doi"]}


class DoiIndex:
    def __init__(self, records: list[dict]):
        self.records = records
        self.by_doi = defaultdict(list)
        for i, r in enumerate(records):
            for d in dois(r):
                self.by_doi[d].append(i)

    def best(self, rec: dict) -> tuple[int | None, int, bool]:
        """(index of the record with the most DOIs shared with rec or None, that number, tied for the most)."""
        top = Counter(i for d in dois(rec) for i in self.by_doi.get(d, ())).most_common(2)
        if not top:
            return None, 0, False
        return top[0][0], top[0][1], len(top) > 1 and top[1][1] == top[0][1]


class DoiMatcher:
    """DOI partners: the right record with the most shared DOIs, if the left record is also the one with the
    most shared DOIs from the right record's side (mutual), so a co-author present on one side only is no
    partner."""

    def __init__(self, left: list[dict], right: list[dict]):
        self.left, self.right = DoiIndex(left), DoiIndex(right)

    def match(self, i: int, min_shared: int) -> tuple[str, dict | None, int]:
        """(status, DOI partner or None, shared DOIs) of left record i; status as in overlap_schema.DoiStatus."""
        a = self.left.records[i]
        if not dois(a):
            return "no_dois", None, 0
        j, n, tied = self.right.best(a)
        if j is None:
            return "none", None, 0
        if n < min_shared:
            return "below_min", None, n
        if tied:
            return "tied", None, n
        back, _, back_tied = self.left.best(self.right.records[j])
        if back != i or back_tied:
            return "not_mutual", None, n
        return "doi_partner", self.right.records[j], n


KEEP = ("source_id", "name", "orcid", "current_affiliation", "paper_count")


def pair(a: dict, b: dict, status: str) -> dict:
    return {"status": status, "left": {k: a[k] for k in KEEP}, "right": {k: b[k] for k in KEEP}}


def doi_pair(a: dict, b: dict, shared: int) -> dict:
    return {"shared_dois": shared, "left": {k: a[k] for k in KEEP}, "right": {k: b[k] for k in KEEP}}


def orcid_verdict(a: dict, b: dict) -> str:
    return ("correct" if a["orcid"] == b["orcid"] else "wrong") if a["orcid"] and b["orcid"] else "unverified"


def precision(check: Counter) -> float | None:
    verified = check["correct"] + check["wrong"]
    return check["correct"] / verified if verified else None


def overlap(left_path: Path, right_path: Path, affiliation_stopwords=None, sample_size: int | None = None,
            seed: int | None = None, min_shared_dois: int | None = None) -> dict:
    """The parameters default to the overlap section of config.yaml."""
    cfg = load_pipeline_config().overlap
    stop = STOP if affiliation_stopwords is None else set(affiliation_stopwords)
    min_shared = cfg.min_shared_dois if min_shared_dois is None else min_shared_dois
    left, right = list(read(left_path)), list(read(right_path))
    lo, ro = {r["orcid"] for r in left if r["orcid"]}, {r["orcid"] for r in right if r["orcid"]}
    idx, didx = NameIndex(right, stop), DoiMatcher(left, right)

    status, check, doi_status, doi_check = Counter(), Counter(), Counter(), Counter()
    samples, doi_samples = defaultdict(list), defaultdict(list)
    for i, a in enumerate(left):
        s, b = idx.match(a)
        status[s] += 1
        if b is not None:
            verdict = orcid_verdict(a, b)
            check[verdict] += 1
            samples[verdict].append(pair(a, b, s))
        s, b, shared = didx.match(i, min_shared)
        doi_status[s] += 1
        if b is not None:
            verdict = orcid_verdict(a, b)
            doi_check[verdict] += 1
            doi_samples[verdict].append(doi_pair(a, b, shared))

    matched = sum(status[s] for s in NAME_MATCHES)
    p, dp = precision(check), precision(doi_check)
    confirmed = len(lo & ro)
    rng = random.Random(cfg.seed if seed is None else seed)
    n = cfg.sample_size if sample_size is None else sample_size
    res = {
        "left": {"file": left_path.name, "records": len(left), "with_orcid": len(lo)},
        "right": {"file": right_path.name, "records": len(right), "with_orcid": len(ro)},
        "confirmed_by_orcid": confirmed,
        "confirmed_by_doi": doi_status["doi_partner"],
        "name_matching": {"status": dict(status), "matches": matched, "orcid_check": dict(check),
                          "precision": round(p, 3) if p is not None else None},
        "doi_matching": {"min_shared_dois": min_shared, "status": dict(doi_status), "orcid_check": dict(doi_check),
                         "precision": round(dp, 3) if dp is not None else None},
        "estimated_overlap": round(confirmed + check["unverified"] * p) if p is not None else None,
        "sample_wrong": rng.sample(samples["wrong"], min(n, len(samples["wrong"]))),
        "sample_correct": rng.sample(samples["correct"], min(n, len(samples["correct"]))),
        "sample_doi_wrong": rng.sample(doi_samples["wrong"], min(n, len(doi_samples["wrong"]))),
        "sample_doi_correct": rng.sample(doi_samples["correct"], min(n, len(doi_samples["correct"]))),
    }
    return OverlapResult.model_validate(res).model_dump()


def write(left_path: Path, right_path: Path, out_dir: Path = OUT, **params) -> tuple[dict, Path]:
    """Compute the overlap and save it as <out_dir>/<left>__<right>.json; params go to overlap()."""
    res = overlap(left_path, right_path, **params)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{left_path.stem}__{right_path.stem}.json"
    out.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n")
    return res, out


def main() -> None:
    ap = argparse.ArgumentParser(description="Overlap of two unified data sets (ORCID-confirmed, by DOI and by name)")
    ap.add_argument("left", nargs="?", type=Path, default=UNIFIED / "dblp.jsonl")
    ap.add_argument("right", nargs="?", type=Path, default=UNIFIED / "openalex.jsonl")
    args = ap.parse_args()

    res, out = write(args.left, args.right)

    L, R, nm = res["left"], res["right"], res["name_matching"]
    print(f"{L['file']}: {L['records']:,} records ({L['with_orcid']:,} ORCID iDs)")
    print(f"{R['file']}: {R['records']:,} records ({R['with_orcid']:,} ORCID iDs)\n")
    print(f"Confirmed by ORCID iD:  {res['confirmed_by_orcid']:,}")
    dm = res["doi_matching"]
    print(f"Confirmed by DOI:       {res['confirmed_by_doi']:,}  (>= {dm['min_shared_dois']} shared DOIs)  {dm['status']}")
    print(f"  checked with ORCID:   {dm['orcid_check']}  -> precision {dm['precision']}")
    print(f"Name matches:           {nm['matches']:,}  {nm['status']}")
    print(f"  checked with ORCID:   {nm['orcid_check']}  -> precision {nm['precision']}")
    print(f"Estimated overlap:      {res['estimated_overlap']:,}" if res["estimated_overlap"] is not None else "")
    print(f"\n-> {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")


if __name__ == "__main__":
    main()
