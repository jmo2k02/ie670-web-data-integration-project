"""Probing (WDI05, slide 34): the labelling pool, the candidate pairs to be labelled, from which every gold standard and
the test set are drawn. Slide 34 asks for candidate pairs found "using several simple matching techniques (goal: avoid
selection bias)", including corner cases: matches whose records look different, non-matches that look alike.

Eligible pairs. A candidate pair is eligible if both of its records have a checksum-valid ORCID iD and both people
are in the same split of blocking (blocking.split_for), so a person is never in two splits. Its iD label (1 the same
iD, 0 different iDs) is an internal column: it picks pairs and sets the probes' thresholds, and is never shown to the
labeller, who judges the pair from the records (CONTEXT.md: label). The pool has two groups of splits: test (the
shared test set) and train_validation (the gold standards).

The random part, per group: [matches, non-matches] by iD label (slide 34: 20 % random matches, 30 % random
non-matches). A pair is drawn by the SHA-1 of the seed and its pair_id, not by its position, so the same eligible pair
is drawn whatever else changes (other metrics, other probes), and its labels carry over to later versions of the pool.

Probes. A probe is one simple matching technique (CONTEXT.md: probe), one choice per step of matching: one similarity
metric per attribute or none (ATTRIBUTES), a rule that combines them (linear with equal weights, slide 11, or
non-linear: the name must reach a gate, slide 13), a threshold beta (the best F1 on the iD labels of the train people)
with its borderline band alpha <= score < beta (slide 11: the pairs a human would review), and a selection (slide 19:
all pairs above beta, or 1:1 by bipartite or stable matching, decide_matches.select). Its id is the first 8 hex
characters of the SHA-1 of its settings as sorted JSON, so the same settings always get the same id. The probes are
every metric alone, a base probe (base_probe), and the base probe with one setting changed at a time, so what a probe
finds and no other does can be traced to the one setting it changes. Probes never make correspondences.

Corner cases, per group, corner_<group> per strategy:
- metric (strategy A): for every metric, the iD matches it scores lowest and the iD non-matches it scores highest,
  taken in turns over the metrics.
- boundary (strategy B): the borderline pairs of every probe, pooled and ranked by C, how evenly all probes split
  between match and non-match on the pair (1: half say match, 0: all agree), with a quota per probe so that no probe
  fills the part alone (the quota doubles while pairs are missing).
- id_rule: today's rule of the first gold standard (gold_standard before the probes), for train_validation only:
  iD matches with few shared titles or another name, iD non-matches with the same name or many shared titles. Its
  pairs keep their iD label (label_by "id") unless another strategy picked them too.
Corner cases leave out the random part. In the test group the boundary strategy leaves out the pairs the metric
strategy took, so the test set has corner_test distinct pairs per strategy; in train_validation a pair two strategies
pick is stored once, with both.

Every pair of the pool carries what the labeller reads: per record its main name and name variants, affiliation, first
and last publication year, paper count, up to display_titles work titles with the shared ones marked, and its profile
links. No ORCID iD as a value and no DOIs.

Outputs: <target>_labelling_pool.jsonl (one line per pair: pair_id, split, id_label, part, strategies, probes (the
probes that found it), reason, label_by, the display fields) and probing.json (per target the eligible pairs, the
pool, and every probe with its settings, the reasons for its settings, its thresholds, what it gets wrong, and the
corner cases only it found).

The ORCID iD is read here (the eligible pairs, the iD labels and the splits) and by blocking and gold_standard, never
by a similarity metric. This stage picks pairs to label and makes no correspondences.
"""

import hashlib
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import blocking
from wdi.identity_resolution import decide_matches as dm
from wdi.identity_resolution import similarity_metrics as sm
from wdi.identity_resolution.records import MAX_NAMES, TARGETS, NotEnoughData, year
from wdi.schema import read

GROUPS = {"test": ("test",), "train_validation": ("train", "validation")}
HIDDEN = re.compile(r"\[?\b\d{4}-\d{4}-\d{4}-\d{3}[\dXx]\b\]?|\b10\.\d{4,9}/\S+")  # an ORCID iD or a DOI in a text
LINKS = {"openalex": "https://openalex.org/{}", "dblp": "https://dblp.org/pid/{}", "orcid": "https://orcid.org/{}"}
STRATEGIES = ("metric", "boundary", "id_rule")

# the metrics a probe may choose per attribute (the attributes agreed with the lecturer)
ATTRIBUTES = {"name": sm.NAME, "works": ["title_overlap", "shared_capped", "title_tfidf_cosine"],
              "years": ["last_year_sim", "first_year_sim"], "paper_count": ["paper_count_ratio"],
              "affiliation": ["affiliation_overlap"]}
RULES, SELECTIONS = ("linear", "non_linear"), ("all_above", "bipartite", "stable")
REASONS = {  # why each choice is a simple matching technique worth probing: where the lecture introduces it
    "name_jaro_winkler": "slide 52: Jaro-Winkler, typos, the first letters weigh more; the name metric of slide 12",
    "name_levenshtein": "slides 46-48: Levenshtein, typos; fails when the words change order",
    "name_token_jaccard": "slide 56: Jaccard of the words, ignores their order",
    "name_variant_jaro_winkler": "docs/adr/0001: the best Jaro-Winkler over all name variants; OpenAlex lists "
                                 "co-authors among them",
    "name_jaro": "slides 49-50: Jaro, typos, made for names",
    "name_ngram_jaccard": "slides 55-56: Jaccard of character trigrams, typos and word order",
    "name_monge_elkan": "slides 59-60: Monge-Elkan with Jaro, partly matching names, from the OpenAlex name",
    "name_extended_jaccard": "slide 61: extended Jaccard with Jaro, partly matching names, from both names",
    "name_soundex": "slide 63: Soundex codes, spelling by sound",
    "name_koelner_phonetik": "slide 64: Kölner Phonetik codes, spelling by sound, made for German names",
    "name_tfidf_cosine": "slide 57: TF-IDF cosine of the words, a shared rare name counts more than a shared Wang",
    "title_overlap": "slides 14, 56: overlap coefficient of the titles, publications as related records",
    "shared_capped": "slide 14: the number of shared titles (capped at 20), publications as related records",
    "title_tfidf_cosine": "slide 57: TF-IDF cosine of the title words, the same topics without identical titles",
    "last_year_sim": "slides 68-69: sim_num_abs of the last publication years (10 years)",
    "first_year_sim": "slides 68-69: sim_num_abs of the first publication years (10 years)",
    "paper_count_ratio": "slide 68: the paper counts compared as a share of the larger one",
    "affiliation_overlap": "slide 56: overlap coefficient of the words of the affiliations",
    "linear": "slide 11: linearly weighted rule with equal weights (the mean of the metrics that are known)",
    "non_linear": "slide 13: non-linear rule, the name must reach the gate, then the other metrics decide",
    "all_above": "slide 19: local matching, every pair above the threshold",
    "bipartite": "slide 19: global 1:1 matching, the largest sum of scores",
    "stable": "slide 19: global 1:1 matching, stable marriage",
    "threshold": "slide 11: beta, the best F1 on the iD labels of the train people; borderline: alpha <= score < beta",
}


def file(target: str) -> str:
    return f"{target}_labelling_pool.jsonl"


OUTPUTS = (*(file(t) for t in TARGETS), "probing.json")


# --- eligible pairs and the random part -------------------------------------------------------------


def identities(path: Path) -> pd.DataFrame:
    """id and checked iD (None without one) of every record of a unified file, by position."""
    return pd.DataFrame([(r["source_id"], blocking.checked_orcid(r["orcid"])) for r in read(path)],
                        columns=["id", "orcid"], dtype=object)


def pair_ids(source: str, table: pd.DataFrame) -> pd.Series:
    """source|target id|OpenAlex id, as gold_standard and decide_matches name a pair."""
    return source + "|" + table.source_id + "|" + table.openalex_id


def eligible(seed: pd.DataFrame, target: pd.DataFrame, table: pd.DataFrame, source: str, split_seed: str
             ) -> pd.DataFrame:
    """The rows of the similarity table (record positions s, t) whose records both have an iD, with both people in
    one split, with pair_id, id_label (1 the same iD, 0 different iDs) and split; the index stays that of the table."""
    if len(seed) <= table.s.max() or len(target) <= table.t.max():
        raise NotEnoughData("The similarity table names records the inputs do not have: it read other input versions")
    a, b = seed.orcid.to_numpy()[table.s], target.orcid.to_numpy()[table.t]
    known = pd.notna(a) & pd.notna(b)
    table, a, b = table[known], a[known], b[known]
    split_of = {o: blocking.split_for(o, split_seed) for o in {*a, *b}}
    split = np.array([split_of[o] for o in a], dtype=object)
    same = split == np.array([split_of[o] for o in b], dtype=object)
    table = table.assign(id_label=(a == b).astype(int), split=split)[same]
    return table.assign(pair_id=pair_ids(source, table))


def keys(pair_id: pd.Series, seed: int) -> pd.Series:
    """A random but fixed order of pairs: the SHA-1 of the seed and the pair_id."""
    return pd.Series([hashlib.sha1(f"{seed}|{p}".encode()).hexdigest() for p in pair_id], index=pair_id.index)


def draw(table: pd.DataFrame, n: int, seed: int) -> pd.DataFrame:
    """The n pairs with the smallest SHA-1 of seed and pair_id: random, and the same pairs in every version that has
    them."""
    return table.assign(key=keys(table.pair_id, seed)).sort_values("key").head(n).drop(columns="key")


def random_part(table: pd.DataFrame, c: dict) -> dict[str, dict]:
    """The random pairs of the eligible pairs of one target, per group of splits [matches, non-matches]:
    {pair_id: what the pool stores}."""
    out = {}
    for group, splits in GROUPS.items():
        pairs = table[table.split.isin(splits)]
        for label, n in zip((1, 0), c[f"random_{group}"]):
            for p in draw(pairs[pairs.id_label == label], n, c["seed"]).pair_id:
                out[p] = {"part": "random", "strategies": [], "probes": [],
                          "reason": f"random {'match' if label else 'non-match'}"}
    return out


# --- probes -----------------------------------------------------------------------------------------


def probe_id(settings: dict) -> str:
    return hashlib.sha1(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:8]


def probes(c: dict) -> list[dict]:
    """Every probe: {id, settings, family, changes}: every metric alone, the base probe, the base probe with one
    setting changed (another metric or none per attribute, the other rule, another selection), and the other rule
    with another selection."""
    def settings(**choice) -> dict:
        s = {k: v for k, v in choice.items() if k != "name_gate"}
        if s["rule"] == "non_linear":
            s["name_gate"] = c["non_linear_name_gate"]
        return s

    base = settings(**{a: c["base_probe"].get(a) for a in ATTRIBUTES}, rule=c["base_probe"]["rule"],
                    selection=c["base_probe"]["selection"])
    found = [(settings(**{**dict.fromkeys(ATTRIBUTES), a: m}, rule="linear", selection="all_above"), "alone",
              [f"{a} = {m}"]) for a, metrics in ATTRIBUTES.items() for m in metrics]
    found.append((base, "base", []))
    for a, metrics in ATTRIBUTES.items():
        found += [(settings(**{**base, a: m}), "base, one change", [f"{a} = {m or 'none'}"])
                  for m in [*metrics, None] if m != base[a]]
    rule = next(r for r in RULES if r != base["rule"])
    other = settings(**{**base, "rule": rule})
    found.append((other, "base, one change", [f"rule = {rule}"]))
    for b, changes in ((base, []), (other, [f"rule = {rule}"])):
        found += [(settings(**{**b, "selection": s}), "base, one change" if not changes else "base, two changes",
                   [*changes, f"selection = {s}"]) for s in SELECTIONS if s != b["selection"]]
    out, seen = [], set()
    for s, family, changes in found:
        if valid(s) and (pid := probe_id(s)) not in seen:
            seen.add(pid)
            reasons = [REASONS[m] for m in metrics_of(s)] + [REASONS[s["rule"]], REASONS[s["selection"]],
                                                            REASONS["threshold"]]
            out.append({"id": pid, "settings": s, "family": family, "changes": changes, "reasons": reasons})
    return out


def metrics_of(settings: dict) -> list[str]:
    return [settings[a] for a in ATTRIBUTES if settings.get(a)]


def valid(settings: dict) -> bool:
    """A probe needs a metric; the non-linear rule needs a name metric and another one."""
    chosen = metrics_of(settings)
    return bool(chosen) and (settings["rule"] == "linear" or bool(settings["name"]) and len(chosen) > 1)


def score(table: pd.DataFrame, settings: dict) -> np.ndarray:
    """The combined score of a probe: the mean of its metrics that are known (0 if none is); non-linear: 0 unless the
    name metric reaches the gate, else the mean of the other metrics."""
    chosen = metrics_of(settings)
    if settings["rule"] == "linear":
        return table[chosen].astype(float).mean(axis=1).fillna(0).to_numpy()
    others = [m for m in chosen if m != settings["name"]]
    mean = table[others].astype(float).mean(axis=1).fillna(0).to_numpy()
    return np.where(table[settings["name"]].astype(float).fillna(0).to_numpy() >= settings["name_gate"], mean, 0.0)


def thresholds(y: np.ndarray, scores: np.ndarray, band_f1: float) -> dict | None:
    """beta: the threshold of the best F1 (slide 11); alpha: the lowest threshold below beta whose F1 is still at least
    band_f1 of the best. None without both labels."""
    if len(set(y)) < 2:
        return None
    from sklearn.metrics import precision_recall_curve

    precision, recall, cut = precision_recall_curve(y, scores)
    f1 = (2 * precision * recall / np.maximum(precision + recall, 1e-12))[:-1]
    best = int(np.argmax(f1))
    near = (f1 >= band_f1 * f1[best]) & (cut <= cut[best])
    return {"beta": float(cut[best]), "alpha": float(cut[near].min()), "train_f1": round(float(f1[best]), 4),
            "train_precision": round(float(precision[best]), 4), "train_recall": round(float(recall[best]), 4)}


def decisions(table: pd.DataFrame, scores: np.ndarray, beta: float, selection: str) -> np.ndarray:
    """Match or not for every candidate pair: above beta and kept by the selection (on all candidate pairs above beta,
    also those without an iD: they compete for the same records)."""
    above = table.loc[scores >= beta, ["s", "t"]].assign(score=scores[scores >= beta])
    kept = dm.select(above, selection).index
    out = pd.Series(False, index=table.index)
    out[kept] = True
    return out.to_numpy()


def run_probes(table: pd.DataFrame, pairs: pd.DataFrame, c: dict, say) -> tuple[list[dict], pd.DataFrame,
                                                                              pd.DataFrame]:
    """Every probe on a target. table: the similarity table (all candidate pairs); pairs: its eligible rows. Returns
    the probes (with thresholds and errors), their decisions and their borderline bands on the eligible pairs (one
    boolean column per probe id)."""
    train = pairs.split == "train"
    decided, band, out = {}, {}, []
    rows = table.index.get_indexer(pairs.index)
    for p in probes(c):
        scores = score(table, p["settings"])
        cut = thresholds(pairs.id_label[train].to_numpy(), scores[rows][train.to_numpy()], c["band_f1"])
        if cut is None:
            out.append({**p, "skipped": "no matches and non-matches among the train people"})
            continue
        decided[p["id"]] = decisions(table, scores, cut["beta"], p["settings"]["selection"])[rows]
        mine = scores[rows]
        band[p["id"]] = (mine >= cut["alpha"]) & (mine < cut["beta"])
        wrong = decided[p["id"]] != (pairs.id_label.to_numpy() == 1)
        errors = {s: {"false_positives": int((wrong & (pairs.id_label == 0) & (pairs.split == s)).sum()),
                      "false_negatives": int((wrong & (pairs.id_label == 1) & (pairs.split == s)).sum()),
                      "borderline": int((band[p["id"]] & (pairs.split == s)).sum())}
                  for s in ("train", "validation", "test")}
        examples = {kind: [f"{r.openalex_name} | {r.target_name} ({r.pair_id})" for r in
                           pairs[wrong & (pairs.id_label == label) & train].head(3).itertuples()]
                    for kind, label in (("false_positives", 0), ("false_negatives", 1))}
        out.append({**p, **{k: round(v, 4) if isinstance(v, float) else v for k, v in cut.items()}, "errors": errors,
                    "train_examples": examples})
        say(f"probe {p['id']} ({p['family']}{': ' + ', '.join(p['changes']) if p['changes'] else ''}): "
            f"beta {cut['beta']:.3f}, train F1 {cut['train_f1']}")
    index = pairs.index
    return out, pd.DataFrame(decided, index=index), pd.DataFrame(band, index=index)


# --- corner cases -----------------------------------------------------------------------------------


def metric_extremes(pairs: pd.DataFrame, metrics: list[str], n: int, skip: set, order: pd.Series
                    ) -> dict[str, dict]:
    """Strategy A on the pairs of one group: in turns over the metrics, the iD match each scores lowest and the iD
    non-match each scores highest, skipping pairs in skip. {pair_id: {"finders": metrics, "reason": ...}}; a metric
    found a pair if the pair is within the part of its ranking that was read."""
    lists = []
    for m in metrics:
        known = pairs[pairs[m].notna()]
        for label, ascending, what in ((1, True, "lowest"), (0, False, "highest")):
            ranked = known[known.id_label == label].assign(key=order).sort_values([m, "key"],
                                                                                   ascending=[ascending, True])
            lists.append((m, what, ranked.pair_id.to_numpy(), ranked[m].to_numpy()))
    picked, read_to = {}, [0] * len(lists)
    while len(picked) < n and any(r < len(lst[2]) for r, lst in zip(read_to, lists)):
        for i, (m, what, ids, values) in enumerate(lists):
            while read_to[i] < len(ids) and (ids[read_to[i]] in skip or ids[read_to[i]] in picked):
                read_to[i] += 1
            if read_to[i] < len(ids):
                kind = "match" if what == "lowest" else "non-match"
                picked[ids[read_to[i]]] = {
                    "finders": set(), "reason": f"iD {kind} with the {what} {m} ({values[read_to[i]]:.3f}, "
                                                f"rank {read_to[i] + 1} of {len(ids):,})"}
                read_to[i] += 1
                if len(picked) == n:
                    break
    for (m, _, ids, _), r in zip(lists, read_to):
        for p in ids[:r]:
            if p in picked:
                picked[p]["finders"].add(m)
    return picked


def boundary(pairs: pd.DataFrame, decided: pd.DataFrame, band: pd.DataFrame, n: int, skip: set, order: pd.Series
             ) -> dict[str, dict]:
    """Strategy B on the pairs of one group: the borderline pairs of every probe, ranked by C (how evenly all probes
    split between match and non-match on the pair), at most a quota of pairs charged to each probe (the quota doubles
    while pairs are missing). {pair_id: {"finders": the probes it is borderline for, "reason": ...}}."""
    if band.empty:
        return {}
    inside = band.loc[pairs.index].any(axis=1) & ~pairs.pair_id.isin(skip)
    pool = pairs[inside]
    votes = decided.loc[pool.index].sum(axis=1)
    share = votes / decided.shape[1]
    ranked = pool.assign(c=1 - (2 * share - 1).abs(), votes=votes, key=order).sort_values(["c", "key"],
                                                                                           ascending=[False, True])
    members, columns = band.loc[ranked.index].to_numpy(), np.array(band.columns)
    used, picked = defaultdict(int), {}
    quota = max(1, math.ceil(n / max(1, int(band.any(axis=0).sum()))))
    while len(picked) < n and len(picked) < len(ranked):
        for k, (p, c, votes) in enumerate(zip(ranked.pair_id, ranked.c, ranked.votes)):
            if p in picked:
                continue
            finders = list(columns[members[k]])
            open_ = [f for f in finders if used[f] < quota]
            if open_:
                used[min(open_, key=lambda f: (used[f], f))] += 1
                picked[p] = {"finders": set(finders),
                             "reason": f"borderline for {len(finders)} probes; {int(votes)} of {decided.shape[1]} "
                                       f"probes call it a match (C = {c:.2f})"}
                if len(picked) == n:
                    break
        quota *= 2
    return picked


def id_rule(pairs: pd.DataFrame, n: int, skip: set, seed: int) -> dict[str, dict]:
    """Today's rule of the first gold standard (gold_standard.gold before the probes), on the pairs of one group: a
    third each of iD matches with fewer than 5 shared titles or a name Jaro-Winkler below 0.85, iD non-matches with a
    name Jaro-Winkler of at least 0.9, iD non-matches with at least 5 shared titles."""
    pos, neg = pairs[pairs.id_label == 1], pairs[pairs.id_label == 0]
    parts = [(pos[(pos.shared_titles < 5) | (pos.name_jaro_winkler < 0.85)], n // 3,
              "iD match with fewer than 5 shared titles or a name Jaro-Winkler below 0.85"),
             (neg[neg.name_jaro_winkler >= 0.9], n // 3, "iD non-match with a name Jaro-Winkler of at least 0.9"),
             (neg[neg.shared_titles >= 5], n - 2 * (n // 3), "iD non-match with at least 5 shared titles")]
    picked = {}
    for pool, k, reason in parts:
        pool = pool[~pool.pair_id.isin(skip) & ~pool.pair_id.isin(picked)]
        picked |= {p: {"finders": set(), "reason": f"today's rule: {reason}"} for p in draw(pool, k, seed).pair_id}
    return picked


def corner_cases(pairs: pd.DataFrame, decided: pd.DataFrame, band: pd.DataFrame, randoms: set, c: dict,
                 alone: dict[str, str]) -> tuple[dict[str, dict], dict]:
    """The corner cases of every strategy and group: {pair_id: {strategies, probes, reason}} and how many each
    strategy found per group. alone: the id of the probe of each metric alone (strategy A's finders are metrics)."""
    order = keys(pairs.pair_id, c["seed"])
    out, counts = {}, {}
    metrics = [m for ms in ATTRIBUTES.values() for m in ms]
    for group, splits in GROUPS.items():
        inside = pairs[pairs.split.isin(splits)]
        n = c[f"corner_{group}"]
        found = {"metric": metric_extremes(inside, metrics, n, randoms, order)}
        apart = randoms | set(found["metric"]) if group == "test" else randoms
        found["boundary"] = boundary(inside, decided, band, n, apart, order)
        if group != "test":
            found["id_rule"] = id_rule(inside, n, randoms, c["seed"])
        for strategy, picked in found.items():
            for p, f in picked.items():
                row = out.setdefault(p, {"part": "corner", "strategies": [], "probes": set(), "reason": []})
                row["strategies"].append(strategy)
                row["probes"] |= {alone[m] for m in f["finders"]} if strategy == "metric" else f["finders"]
                row["reason"].append(f"{strategy}: {f['reason']}")
        counts[group] = {s: len(p) for s, p in found.items()}
    for row in out.values():
        row["probes"], row["reason"] = sorted(row["probes"]), "; ".join(row["reason"])
    return out, counts


# --- the pool ---------------------------------------------------------------------------------------


def records_at(path: Path, positions: set[int]) -> dict[int, dict]:
    """The records of a unified file at these positions."""
    return {i: r for i, r in enumerate(read(path)) if i in positions}


def homepage(r: dict) -> str | None:
    """The homepage of a record, unless it is an ORCID profile (it would show the iD)."""
    page = r.get("homepage")
    return page if page and "orcid.org" not in page else None


def scrubbed(text: str | None) -> str | None:
    """The text without ORCID iDs and DOIs (OpenAlex has name variants like 'Emilio [0000-0001-8560-3991] Corchado')."""
    return " ".join(HIDDEN.sub(" ", text).split()) if text else text


def shown(r: dict, other: dict, c: dict) -> dict:
    """What the labeller reads of record r of the pair (r, other): no iD value, no DOIs. Titles: up to display_titles,
    the shared ones (as in similarity_metrics: normalized, at least min_title_tokens words) first, then the newest."""
    shared = blocking.title_keys(r["works"], c["min_title_tokens"]) & blocking.title_keys(other["works"],
                                                                                         c["min_title_tokens"])
    titles, seen = [], set()
    for w in sorted(r["works"] or [], key=lambda w: w.get("year") or 0, reverse=True):
        if isinstance(w.get("title"), str) and (key := blocking.normalize_title(w["title"])) and key not in seen:
            seen.add(key)
            titles.append({"title": scrubbed(w["title"]), "shared": key in shared})
    titles.sort(key=lambda t: not t["shared"])  # stable: the shared titles first, each part newest first
    links = [LINKS[r["source"]].format(r["source_id"])]
    if r["source"] == "dblp" and (page := homepage(r)):
        links.append(page)
    variants = list(dict.fromkeys(v for v in map(scrubbed, (r["name_variants"] or [])[:MAX_NAMES - 1]) if v))
    return {"name": scrubbed(r["name"]), "name_variants": variants,
            "affiliation": scrubbed(r.get("current_affiliation")), "first_year": year(r.get("first_publication_year")),
            "last_year": year(r.get("last_publication_year")), "paper_count": r.get("paper_count"),
            "shared_titles": len(shared), "titles": titles[:c["display_titles"]], "links": links}


def pool_rows(source: str, pool: pd.DataFrame, picked: dict[str, dict], openalex: Path, target: Path, c: dict):
    """The lines of the labelling pool of one target (the rows of pool, picked: what the pool stores per pair), with
    the display fields of both records."""
    seed, other = records_at(openalex, set(pool.s)), records_at(target, set(pool.t))
    for p in pool.itertuples():
        a, b, row = seed[p.s], other[p.t], picked[p.pair_id]
        yield {"pair_id": p.pair_id, "source": source, "openalex_id": p.openalex_id, "source_id": p.source_id,
               "split": p.split, "id_label": int(p.id_label), "part": row["part"], "strategies": row["strategies"],
               "probes": row["probes"], "reason": row["reason"],
               "label_by": "id" if row["strategies"] == ["id_rule"] else "llm",
               "openalex": shown(a, b, c), "target": shown(b, a, c)}


def unique_finds(picked: dict[str, dict], found: list[dict]) -> None:
    """Per probe, how many corner cases it found that no other probe found (in place)."""
    alone = defaultdict(int)
    for row in picked.values():
        if row["part"] == "corner" and len(row["probes"]) == 1:
            alone[row["probes"][0]] += 1
    found_by = defaultdict(int)
    for row in picked.values():
        for p in row["probes"]:
            found_by[p] += 1
    for p in found:
        p["corner_cases_found"], p["corner_cases_only_it_found"] = found_by[p["id"]], alone[p["id"]]


def summary_of(table: pd.DataFrame, pool: pd.DataFrame, picked: dict[str, dict]) -> dict:
    count = lambda f: {s: {"matches": int((g.id_label == 1).sum()), "non_matches": int((g.id_label == 0).sum())}
                       for s, g in f.groupby("split")}
    parts = defaultdict(int)
    for p in pool.itertuples():
        row = picked[p.pair_id]
        for name in row["strategies"] or [row["part"]]:
            parts[f"{name}.{'test' if p.split == 'test' else 'train_validation'}"] += 1
    return {"eligible_pairs": len(table), "eligible": count(table), "pool": len(pool), "pool_parts": dict(parts),
            "pool_labels": count(pool),
            "label_by_llm": sum(picked[p]["strategies"] != ["id_rule"] for p in pool.pair_id)}


def target_pool(source: str, table: pd.DataFrame, seed: pd.DataFrame, target: pd.DataFrame, c: dict,
                split_seed: str, say) -> tuple[pd.DataFrame, dict, dict]:
    """The pool of one target: its rows of the eligible pairs, what the pool stores per pair, and the summary."""
    pairs = eligible(seed, target, table, source, split_seed)
    if pairs.empty:
        raise NotEnoughData("No candidate pair has an iD on both records in one split.")
    picked = random_part(pairs, c)
    found, decided, band = run_probes(table, pairs, c, lambda m: say(f"{source}: {m}"))
    alone = {p["changes"][0].split(" = ")[1]: p["id"] for p in found if p["family"] == "alone"}
    corners, counts = corner_cases(pairs, decided, band, set(picked), c, alone)
    picked |= corners
    unique_finds(picked, found)
    pool = pairs[pairs.pair_id.isin(picked)]
    summary = {**summary_of(pairs, pool, picked), "corner_cases": counts, "probes": found}
    return pool, picked, summary


def run(openalex: Path, targets: dict[str, tuple[Path, Path] | None], out_dir: Path, c: dict, split_seed: str,
        say=lambda m: None) -> dict:
    """The labelling pool of every target ({'dblp': (records, similarity table), 'orcid': ... or None}) with the
    OpenAlex seed. Writes OUTPUTS into out_dir (an empty file for a skipped target); probing.json and the result: per
    target its eligible pairs, pool and probes, or why it was skipped."""
    seed = identities(openalex)
    summary = {"reasons": REASONS}
    for source, paths in targets.items():
        with open(out_dir / file(source), "w", encoding="utf-8") as out:
            if paths is None:
                summary[source] = {"skipped": f"no {source} version"}
                continue
            try:
                table = pd.read_parquet(paths[1])
                if table.empty:
                    raise NotEnoughData("No candidate pairs.")
                pool, picked, summary[source] = target_pool(source, table, seed, identities(paths[0]), c,
                                                            split_seed, say)
            except NotEnoughData as e:
                say(f"{source}: skipped: {e}")
                summary[source] = {"skipped": str(e)}
                continue
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n"
                           for r in pool_rows(source, pool, picked, openalex, paths[0], c))
            say(f"{source}: {summary[source]['eligible_pairs']:,} eligible pairs, {len(pool)} in the pool "
                f"({summary[source]['pool_parts']})")
    (out_dir / "probing.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {k: v for k, v in summary.items() if k != "reasons"}
