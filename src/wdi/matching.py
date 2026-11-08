"""Identity resolution: match the DBLP and ORCID records to the OpenAlex seed with a learned matching model.

Lecture 5, "Learning Matching Models": instead of weights and a threshold set by hand, a random forest
learns the matching rule from labelled pairs. The seed is the hub (abstract, section 1): a DBLP or ORCID
record enters the fused data set only through its match in OpenAlex, so DBLP and ORCID are linked to each
other through the seed author they both match.

1. Blocking: a record is compared only with the seed authors that share first initial + last name with one
   of its names (both orders, as "wei wang" and "wang wei" both occur).
2. Features of a candidate pair (FEATURES): name similarity (name, name variants, Jaro-Winkler),
   affiliation, country, publication years, shared DOIs and work titles, and the size of the block (a common
   name needs more evidence).
3. Labels from the ORCID iD: same iD = match, different iD = non-match. Pairs where one side has no iD are
   not labelled. The iD is never a feature.
4. The labelled records are split into training and test records (test_share), so the test pairs belong to
   people the model has never seen. All quality numbers are measured on the test records.
5. Every record gets its most probable candidate if the probability reaches the threshold; with one_to_one a
   seed author keeps only its most probable record per source. Records without an iD are matched too: that
   is what the model is for.

Writes matches.jsonl (one line per matched record) and matching.json (quality per source, feature
importances, random correct and wrong test matches for manual inspection).

    uv run matching                                   # data/unified/{dblp,orcid}.jsonl -> openalex.jsonl
"""

import argparse
import json
import random
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np
from rapidfuzz import fuzz
from rapidfuzz.distance import JaroWinkler
from sklearn.ensemble import RandomForestClassifier

from wdi import DATA
from wdi.config import MATCHING
from wdi.overlap import normalize
from wdi.schema import UNIFIED, read

OUT = DATA / "matching"
FEATURES = ["name", "name_variants", "name_jaro_winkler", "affiliation", "affiliation_missing", "country_same",
            "country_missing", "last_year_diff", "first_year_diff", "years_missing", "shared_dois",
            "shared_titles", "works_missing", "candidates_in_block", "seed_name_variants"]
MAX_YEAR = date.today().year + 1


def profile(r: dict, max_variants: int) -> dict:
    """What matching needs of a unified record, normalised once."""
    works = r.get("works") or []
    names = [r["name"], *r["name_variants"][:max_variants]]
    return {
        "source_id": r["source_id"],
        "orcid": r["orcid"],  # label and evaluation only
        "main": {n for n in [normalize(r["name"])] if n},
        "names": {n for n in map(normalize, names) if n},
        "affiliation": normalize(r["current_affiliation"]),
        "country": r["country"],
        "first": r["first_publication_year"],
        "last": r["last_publication_year"],
        "dois": {w["doi"] for w in works if w.get("doi")},
        "titles": {t for t in (normalize(w.get("title")) for w in works) if len(t) > 20},
    }


def block_keys(name: str) -> set[str]:
    """First initial + last name, in both name orders."""
    parts = name.split()
    return {f"{parts[0][0]} {parts[-1]}", f"{parts[-1][0]} {parts[0]}"} if len(parts) > 1 else set()


def year(value: int | None) -> int | None:
    return value if value and 1950 <= value <= MAX_YEAR else None


def best(pairs: list[tuple[str, str]], scorer) -> float:
    return max((scorer(a, b) for a, b in pairs), default=0)


def features(a: dict, s: dict, block_size: int) -> list[float]:
    """One row of FEATURES for record a and seed author s. Unknown values are -1 plus a flag, so the model can
    tell "unknown" from "different"."""
    main = [(x, y) for x in a["names"] for y in s["main"]]
    every = [(x, y) for x in a["names"] for y in s["names"]]
    has_aff = bool(a["affiliation"] and s["affiliation"])
    has_country = bool(a["country"] and s["country"])
    a_last, s_last, a_first, s_first = year(a["last"]), year(s["last"]), year(a["first"]), year(s["first"])
    has_years = bool(a_last and s_last)
    has_works = bool((a["dois"] or a["titles"]) and (s["dois"] or s["titles"]))
    return [
        best(main, fuzz.token_sort_ratio) / 100,
        best(every, fuzz.token_sort_ratio) / 100,
        best(main, JaroWinkler.similarity),
        fuzz.token_set_ratio(a["affiliation"], s["affiliation"]) / 100 if has_aff else -1,
        float(not has_aff),
        float(a["country"] == s["country"]) if has_country else -1,
        float(not has_country),
        min(abs(a_last - s_last), 30) if has_years else -1,
        min(abs(a_first - s_first), 30) if a_first and s_first else -1,
        float(not has_years),
        len(a["dois"] & s["dois"]),
        len(a["titles"] & s["titles"]),
        float(not has_works),
        block_size,
        len(s["names"]),
    ]


def candidate_pairs(left: list[dict], seed: list[dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[bool]]:
    """(left index, seed index, feature rows) of every candidate pair, and per left record whether its true
    partner (same ORCID iD) is among its candidates."""
    index = defaultdict(list)
    for j, s in enumerate(seed):
        for key in {k for n in s["names"] for k in block_keys(n)}:
            index[key].append(j)
    li, sj, rows, partner_in_block = [], [], [], []
    for i, a in enumerate(left):
        cands = list(dict.fromkeys(j for n in a["names"] for k in block_keys(n) for j in index.get(k, ())))
        partner_in_block.append(bool(a["orcid"]) and any(seed[j]["orcid"] == a["orcid"] for j in cands))
        for j in cands:
            li.append(i)
            sj.append(j)
            rows.append(features(a, seed[j], len(cands)))
    return (np.array(li, dtype=np.int64), np.array(sj, dtype=np.int64),
            np.array(rows, dtype=np.float32).reshape(-1, len(FEATURES)), partner_in_block)


def pick(li: np.ndarray, sj: np.ndarray, proba: np.ndarray, threshold: float, one_to_one: bool) -> dict:
    """{left index: (seed index, probability)}: the most probable candidate per record, if >= threshold; with
    one_to_one, a seed author keeps only its most probable record."""
    best_of = {}
    for i, j, p in zip(li.tolist(), sj.tolist(), proba.tolist()):
        if p >= threshold and p > best_of.get(i, (None, -1.0))[1]:
            best_of[i] = (j, p)
    if one_to_one:
        owner = {}
        for i, (j, p) in best_of.items():
            if j not in owner or p > best_of[owner[j]][1]:
                owner[j] = i
        best_of = {i: jp for i, jp in best_of.items() if owner[jp[0]] == i}
    return best_of


def verdict(a: dict, s: dict) -> str:
    return ("correct" if a["orcid"] == s["orcid"] else "wrong") if a["orcid"] and s["orcid"] else "unverified"


def quality(matches: dict, records: list[int], left: list[dict], seed: list[dict], seed_orcids: set) -> dict:
    """Precision, recall and F1 of the matches of the given (labelled) records, checked with the ORCID iDs."""
    truth = sum(left[i]["orcid"] in seed_orcids for i in records)
    checked = [verdict(left[i], seed[matches[i][0]]) for i in records if i in matches]
    correct, wrong = checked.count("correct"), checked.count("wrong")
    p = correct / (correct + wrong) if correct + wrong else None
    r = correct / truth if truth else None
    f1 = 2 * p * r / (p + r) if p and r else None
    return {"records": len(records), "with_partner_in_seed": truth, "matches": len(checked), "correct": correct,
            "wrong": wrong, "precision": round(p, 4) if p is not None else None,
            "recall": round(r, 4) if r is not None else None, "f1": round(f1, 4) if f1 is not None else None}


def match_source(source: str, left: list[dict], seed: list[dict], cfg: dict) -> tuple[list[dict], dict]:
    """Train and evaluate the model for one source; return the matches of all its records and the report."""
    rng = np.random.default_rng(cfg["seed"])
    seed_orcids = {s["orcid"] for s in seed if s["orcid"]}
    li, sj, X, partner_in_block = candidate_pairs(left, seed)
    left_orcid = np.array([bool(a["orcid"]) for a in left])
    is_test = rng.random(len(left)) < cfg["test_share"]
    labelled = left_orcid[li] & np.array([bool(seed[j]["orcid"]) for j in sj.tolist()], dtype=bool)
    y = np.array([left[i]["orcid"] == seed[j]["orcid"] for i, j in zip(li.tolist(), sj.tolist())], dtype=bool)
    train = labelled & ~is_test[li]
    if not train.any() or y[train].all() or not y[train].any():
        raise ValueError(f"{source}: no training pairs of both classes (records with ORCID iD in both sets needed)")

    model = RandomForestClassifier(n_estimators=cfg["n_estimators"], min_samples_leaf=cfg["min_samples_leaf"],
                                   n_jobs=-1, random_state=cfg["seed"])
    model.fit(X[train], y[train])
    proba = model.predict_proba(X)[:, 1] if len(X) else np.zeros(0)
    matches = pick(li, sj, proba, cfg["threshold"], cfg["one_to_one"])

    test_records = [i for i in range(len(left)) if is_test[i] and left_orcid[i]]
    split = {i: "test" if is_test[i] else "train" for i in range(len(left)) if left_orcid[i]}
    rows, examples = [], defaultdict(list)
    for i, (j, p) in sorted(matches.items()):
        a, s = left[i], seed[j]
        v = verdict(a, s)
        rows.append({"pair_id": f"{source}:{a['source_id']}", "source": source, "source_id": a["source_id"],
                     "openalex_id": s["source_id"], "probability": round(p, 4), "orcid_check": v,
                     "split": split.get(i, "unlabelled")})
        if split.get(i) == "test" and v != "unverified":
            examples[v].append({"probability": round(p, 4), "left": a["source_id"], "openalex": s["source_id"],
                                "left_name": sorted(a["main"]), "openalex_name": sorted(s["main"])})
    with_partner = [ok for a, ok in zip(left, partner_in_block) if a["orcid"] in seed_orcids]
    sample = random.Random(cfg["seed"])
    report = {
        "records": len(left),
        "with_orcid": int(left_orcid.sum()),
        "candidate_pairs": len(X),
        "training_pairs": int(train.sum()),
        "blocking_recall": round(sum(with_partner) / len(with_partner), 4) if with_partner else None,
        "matches": len(rows),
        "matches_without_orcid": sum(r["split"] == "unlabelled" for r in rows),
        "test": quality(matches, test_records, left, seed, seed_orcids),
        "feature_importance": {f: round(float(v), 4) for f, v in
                               sorted(zip(FEATURES, model.feature_importances_), key=lambda t: -t[1])},
        "sample_test_wrong": sample.sample(examples["wrong"], min(cfg["sample_size"], len(examples["wrong"]))),
        "sample_test_correct": sample.sample(examples["correct"], min(cfg["sample_size"], len(examples["correct"]))),
    }
    return rows, report


def match(seed_path: Path, sources: dict[str, Path], out_dir: Path = OUT, **params) -> dict:
    """Match every source file (e.g. {"dblp": dblp.jsonl, "orcid": orcid.jsonl}) to the seed; params override the
    matching section of config.yaml. Writes matches.jsonl and matching.json into out_dir."""
    cfg = {**MATCHING, **params}
    seed = [profile(r, cfg["max_name_variants"]) for r in read(seed_path)]
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"seed": {"file": seed_path.name, "records": len(seed)}, "config": cfg, "sources": {}}
    with open(out_dir / "matches.jsonl", "w", encoding="utf-8") as out:
        for source, path in sources.items():
            left = [profile(r, cfg["max_name_variants"]) for r in read(path)]
            rows, report["sources"][source] = match_source(source, left, seed, cfg)
            for row in rows:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out_dir / "matching.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="Match DBLP and ORCID records to the OpenAlex seed (learned model)")
    ap.add_argument("--seed", type=Path, default=UNIFIED / "openalex.jsonl")
    ap.add_argument("--dblp", type=Path, default=UNIFIED / "dblp.jsonl")
    ap.add_argument("--orcid", type=Path, default=UNIFIED / "orcid.jsonl")
    args = ap.parse_args()
    sources = {name: path for name, path in (("dblp", args.dblp), ("orcid", args.orcid)) if path.exists()}
    report = match(args.seed, sources)
    for source, r in report["sources"].items():
        t = r["test"]
        print(f"{source}: {r['records']:,} records, {r['matches']:,} matched "
              f"({r['matches_without_orcid']:,} without ORCID iD), blocking recall {r['blocking_recall']}")
        print(f"  test set: precision {t['precision']}, recall {t['recall']}, F1 {t['f1']} "
              f"({t['correct']:,} correct, {t['wrong']:,} wrong)")


if __name__ == "__main__":
    main()
