"""Test set for identity resolution, labelled by ORCID iD (the iD is never a matching attribute).

  match      same iD, same name key                     easy positive
  corner     same iD, different name key                hard positive
             different iD, same name key                hard negative
  non_match  different iD, different name key, random  easy negative

Name key: last name + first initial. Only records with an iD are used, so every label is certain.
"""

import json
import random
from collections import Counter, defaultdict
from itertools import combinations

from wdi.overlap import normalize
from wdi.schema import read


def key(name):
    """'Yoshua Bengio' -> 'bengio y'."""
    p = normalize(name).split()
    return f"{p[-1]} {p[0][0]}" if len(p) > 1 else None


def build(paths, out_dir, size=2000, share_match=0.2, share_corner=0.5, seed=42):
    rnd = random.Random(seed)
    recs = {src: [{"id": r["source_id"], "name": r["name"], "orcid": r["orcid"]} for r in read(p) if r["orcid"]]
            for src, p in paths.items()}

    # candidates of every kind, for each pair of sources
    match, hard_pos, hard_neg, non_match = [], [], [], []
    for a, b in combinations(paths, 2):
        by_orcid = {r["orcid"]: r for r in recs[b]}
        by_key = defaultdict(list)
        for r in recs[b]:
            by_key[key(r["name"])].append(r)
        for l in recs[a]:
            k = key(l["name"])
            if r := by_orcid.get(l["orcid"]):
                (match if k == key(r["name"]) else hard_pos).append((a, b, l, r))
            if others := [r for r in by_key[k] if r["orcid"] != l["orcid"]] if k else []:
                hard_neg.append((a, b, l, rnd.choice(others)))
            r = rnd.choice(recs[b])
            if r["orcid"] != l["orcid"] and key(r["name"]) != k:
                non_match.append((a, b, l, r))

    # sample the shares (fewer if a kind has not enough candidates; the metrics show it)
    def take(xs, n):
        return rnd.sample(xs, min(n, len(xs)))
    n_match, n_corner = round(size * share_match), round(size * share_corner)
    pos = take(hard_pos, n_corner // 2)
    chosen = ([(*p, "match", True) for p in take(match, n_match)]
              + [(*p, "corner", True) for p in pos]
              + [(*p, "corner", False) for p in take(hard_neg, n_corner - len(pos))]
              + [(*p, "non_match", False) for p in take(non_match, size - n_match - n_corner)])
    rnd.shuffle(chosen)

    pairs = [{"pair": f"{a}-{b}", "left": l["id"], "right": r["id"], "match": m, "kind": kind,
              "split": "train" if i < 0.7 * len(chosen) else "test"}
             for i, (a, b, l, r, kind, m) in enumerate(chosen)]

    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "correspondences.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(p) + "\n" for p in pairs)
    for src, p in paths.items():
        ids = {x["left"] for x in pairs if x["pair"].startswith(src + "-")} | \
              {x["right"] for x in pairs if x["pair"].endswith("-" + src)}
        with open(out_dir / f"{src}.jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in read(p) if r["source_id"] in ids)

    # how hard is the set? baseline: exactly the same normalised name = match
    gold = [m for *_, m in chosen]
    pred = [normalize(l["name"]) == normalize(r["name"]) for _, _, l, r, _, _ in chosen]
    tp = sum(p and g for p, g in zip(pred, gold))
    prec, rec = tp / max(sum(pred), 1), tp / max(sum(gold), 1)
    counts = Counter(f"{kind}.{'pos' if m else 'neg'}" for *_, kind, m in chosen)
    return {"pairs": len(pairs), "positive": sum(gold), **counts,
            **{f"pairs.{k}": v for k, v in Counter(p["pair"] for p in pairs).items()},
            "baseline_name_equal.precision": round(prec, 3), "baseline_name_equal.recall": round(rec, 3),
            "baseline_name_equal.f1": round(2 * prec * rec / (prec + rec), 3) if tp else 0.0}
