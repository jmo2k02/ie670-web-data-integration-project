"""Identity resolution of DBLP and OpenAlex: which records describe the same researcher (WEB-13).

The steps of the lecture (WDI05, slide 21), each with several alternatives so that experiments can compare them:

1. Blocking: only pairs that share a blocking key are compared (BLOCKERS; PyDI's StandardBlocker).
2. Features: similarity of names, works, years and affiliation of a pair (features()). The ORCID iD is never a
   feature: Person.orcid is read only by labels(), by the gold standard and by the evaluation.
3. Matching: a weighted rule and three learned models turn the features into a score (fit_matcher()).
4. Selection: which pairs above the threshold become correspondences (SELECTIONS; PyDI's 1:1 algorithms).

Evaluation, all with the ORCID iD as the label, on records where both sides have one:
- gold standard (gold()): about 1,500 pairs, 20 % random matches, 50 % corner cases, 30 % random non-matches, split
  into train, validation and test so that no record is in two splits. Models and their thresholds are compared
  on validation; test is read once, for the final matcher.
- all pairs (closed_world()): every prediction against every known pair. Every OpenAlex record has an iD, so a DBLP
  record with an iD has a known answer. The DBLP records are split in two halves: alternatives are chosen on
  "dev", the final numbers are "held_out". Records of the training pairs count in neither.

PyDI's matchers compare pair by pair in Python on pandas rows. features() computes the columns once per pair instead,
and every alternative reads the same table.
"""

import hashlib
import itertools
import json
import random
import tempfile
import warnings
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from rapidfuzz.distance import JaroWinkler, Levenshtein

from wdi.overlap import normalize, tokens
from wdi.schema import read

MAX_NAMES = 25  # some OpenAlex records merge several people and list dozens of name variants
MIN_TITLE = 20  # shorter normalized titles ("introduction") say nothing about the author

NAME = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard"]
WORKS = ["shared_dois", "shared_titles", "shared_works", "shared_capped", "doi_overlap", "title_overlap",
         "best_left", "best_right", "mutual_best", "margin_left", "margin_right"]
OTHER = ["first_year_sim", "last_year_sim", "paper_count_ratio", "affiliation_overlap"]
FEATURE_SETS = {"name": NAME, "name_works": NAME + WORKS, "all": NAME + WORKS + OTHER}


@dataclass(slots=True)
class Person:
    id: str
    orcid: str | None  # evaluation only
    name: str
    names: list[str]
    tokens: frozenset
    dois: frozenset
    titles: frozenset
    first: int | None
    last: int | None
    papers: int | None
    affiliation: frozenset
    affiliation_text: str | None


def person(r: dict, stop: set) -> Person:
    names = list(dict.fromkeys(n for n in map(normalize, [r["name"], *r["name_variants"]][:MAX_NAMES]) if n))
    works = r["works"] or []
    titles = {normalize(w["title"]) for w in works}
    return Person(r["source_id"], r["orcid"], r["name"], names, frozenset(t for n in names for t in n.split()),
                  frozenset(w["doi"] for w in works if w["doi"]),
                  frozenset(hash(t) for t in titles if len(t) >= MIN_TITLE),
                  r["first_publication_year"], r["last_publication_year"], r["paper_count"],
                  frozenset(tokens(r["current_affiliation"], stop)), r["current_affiliation"])


def people(path: Path, stop: set) -> list[Person]:
    return [person(r, stop) for r in read(path)]


class NotEnoughData(ValueError):
    """The inputs allow no matching or no evaluation, e.g. an OpenAlex version without works."""


# --- 1. blocking ------------------------------------------------------------------------------------


def name_key(p: Person) -> set[str]:
    """Family name + first initial of every name: 'wei wang' -> 'wang w'."""
    return {f"{t[-1]} {t[0][0]}" for t in map(str.split, p.names) if len(t) > 1}


def name_tokens(p: Person) -> set[str]:
    """Every two name tokens, in any order: 'Wei Wang' and 'Wang Wei' share 'wang wei'. One shared token alone
    gives 15.6M pairs on the full data."""
    return {" ".join(c) for n in p.names for c in itertools.combinations(sorted({*n.split()})[:6], 2)}


def shared_work(p: Person) -> set[str]:
    """The DOIs and titles of the works: a pair is compared if it has a work in common."""
    return {*p.dois, *map(str, p.titles)}


BLOCKERS = {"name_key": name_key, "name_tokens": name_tokens, "shared_work": shared_work}


def blocked(left: list[Person], right: list[Person], key) -> np.ndarray:
    """Candidate pairs of one blocking key, as codes l * len(right) + r, without duplicates."""
    from PyDI.entitymatching import StandardBlocker

    frames = [pd.DataFrame([(i, k) for i, p in enumerate(ps) for k in key(p)], columns=["id", "key"])
              for ps in (left, right)]
    if frames[0].empty or frames[1].empty:
        return np.empty(0, dtype=np.int64)
    with tempfile.TemporaryDirectory() as tmp:
        batches = StandardBlocker(*frames, on=["key"], id_column="id", batch_size=2_000_000, output_dir=tmp)
        return np.unique(np.concatenate([b.id1.to_numpy(np.int64) * len(right) + b.id2.to_numpy(np.int64)
                                         for b in batches] or [np.empty(0, dtype=np.int64)]))


def candidates(left: list[Person], right: list[Person], blockers: list[str]) -> pd.DataFrame:
    """All pairs of any blocker: columns l, r and one flag per blocker."""
    codes = {b: blocked(left, right, BLOCKERS[b]) for b in blockers}
    every = np.unique(np.concatenate(list(codes.values())))
    table = pd.DataFrame({"l": every // len(right), "r": every % len(right)})
    for b, c in codes.items():
        table[b] = np.isin(every, c)
    return table


# --- 2. features ------------------------------------------------------------------------------------


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


def year_sim(a: int | None, b: int | None, dmax: int = 10) -> float:
    """sim_num_abs of slide 68."""
    return float("nan") if a is None or b is None else max(0.0, 1 - abs(a - b) / dmax)


def pair_features(a: Person, b: Person) -> tuple:
    shared_dois, shared_titles = len(a.dois & b.dois), len(a.titles & b.titles)
    tiny_dois, tiny_titles = min(len(a.dois), len(b.dois)), min(len(a.titles), len(b.titles))
    names = list(itertools.product(a.names, b.names))
    papers = (a.papers, b.papers)
    return (max(JaroWinkler.normalized_similarity(x, y) for x, y in names),
            max(Levenshtein.normalized_similarity(x, y) for x, y in names),
            jaccard(a.tokens, b.tokens),
            shared_dois, shared_titles, max(shared_dois, shared_titles),
            shared_dois / tiny_dois if tiny_dois else 0.0,
            shared_titles / tiny_titles if tiny_titles else 0.0,
            year_sim(a.first, b.first), year_sim(a.last, b.last),
            min(papers) / max(papers) if all(papers) else float("nan"),
            len(a.affiliation & b.affiliation) / min(len(a.affiliation), len(b.affiliation))
            if a.affiliation and b.affiliation else float("nan"))


def ranked(table: pd.DataFrame, side: str, column: str) -> tuple[pd.Series, pd.Series]:
    """(this pair is the unique best of its record, its lead over the next best or its gap to the best)."""
    order = table.sort_values([side, column], ascending=[True, False], kind="stable")
    second = order.groupby(side)[column].nth(1)
    second = pd.Series(second.to_numpy(), index=order.loc[second.index, side].to_numpy())
    top = table.groupby(side)[column].transform("max")
    runner_up = table[side].map(second).fillna(0)
    best = (table[column] == top) & (table[column] > runner_up) & (table[column] > 0)
    return best, (table[column] - runner_up).where(best, table[column] - top)


def features(left: list[Person], right: list[Person], table: pd.DataFrame) -> pd.DataFrame:
    """The table with one column per feature. mutual_best: co-authors share works too, so the same person is the
    best partner of each other; it depends on the candidates, which is why it is computed on all of them."""
    columns = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard", "shared_dois", "shared_titles",
               "shared_works", "doi_overlap", "title_overlap", *OTHER]
    rows = [pair_features(left[l], right[r]) for l, r in zip(table.l, table.r)]
    table = pd.concat([table, pd.DataFrame(rows, columns=columns, index=table.index)], axis=1)
    table["shared_capped"] = table.shared_works.clip(upper=20) / 20
    table["best_left"], table["margin_left"] = ranked(table, "l", "shared_works")
    table["best_right"], table["margin_right"] = ranked(table, "r", "shared_works")
    table["mutual_best"] = table.best_left & table.best_right
    return table


def labels(left: list[Person], right: list[Person], table: pd.DataFrame) -> pd.Series:
    """1 same iD, 0 different iDs, NaN without an iD on either side. The only use of the iD on pairs."""
    a, b = (pd.Series([ps[i].orcid for i in ids], index=table.index) for ps, ids in ((left, table.l), (right, table.r)))
    return (a == b).astype(float).where(a.notna() & b.notna())


def doi_partners(table: pd.DataFrame, min_shared: int) -> pd.Series:
    """The baseline: the DOI partner of CONTEXT.md, the same rule as overlap.DoiMatcher."""
    dois = table[table.shared_dois > 0]
    mutual = ranked(dois, "l", "shared_dois")[0] & ranked(dois, "r", "shared_dois")[0]
    return (mutual & (dois.shared_dois >= min_shared)).reindex(table.index, fill_value=False)


# --- gold standard ----------------------------------------------------------------------------------


def gold(table: pd.DataFrame, size: int, seed: int, shares=(0.6, 0.2, 0.2)) -> pd.DataFrame:
    """Labelled pairs in the mix of slide 34, with a split column. Pairs a simple method gets wrong are the corner
    cases: matches with few shared works or a different name, non-matches with the same name or many shared works."""
    rng = np.random.default_rng(seed)
    pos, neg = table[table.label == 1], table[table.label == 0]
    parts, used = [], pd.Index([])

    def take(pool: pd.DataFrame, n: int, kind: str) -> None:
        nonlocal used
        pool = pool[~pool.index.isin(used)]
        picked = pool.loc[rng.choice(pool.index, min(n, len(pool)), replace=False)]
        used = used.union(picked.index)
        parts.append(picked.assign(kind=kind))

    corner = size // 2
    take(pos[(pos.shared_works < 5) | (pos.name_jaro_winkler < 0.85)], corner // 3, "corner_match")
    take(neg[neg.name_jaro_winkler >= 0.9], corner // 3, "corner_same_name")
    take(neg[neg.shared_works >= 5], corner - 2 * (corner // 3), "corner_shared_works")
    take(pos, size // 5, "random_match")
    take(neg, size - corner - size // 5, "random_non_match")
    pairs = pd.concat(parts)
    return pairs.assign(split=split_records(pairs, shares, rng))


def split_records(pairs: pd.DataFrame, shares, rng) -> pd.Series:
    """train, validation or test per pair; pairs that share a record (also indirectly) stay together."""
    import networkx as nx

    graph = nx.Graph((("l", l), ("r", r)) for l, r in zip(pairs.l, pairs.r))
    parts = sorted(nx.connected_components(graph), key=len, reverse=True)
    rng.shuffle(parts)
    wanted = [s * len(pairs) for s in shares]
    placed = [0, 0, 0]
    split_of = {}
    for part in sorted(parts, key=len, reverse=True):  # biggest first, each into the split furthest below its share
        i = int(np.argmax([w - p for w, p in zip(wanted, placed)]))
        placed[i] += len(part) - 1
        split_of |= dict.fromkeys(part, ("train", "validation", "test")[i])
    return pd.Series([split_of["l", l] for l in pairs.l], index=pairs.index)


# --- 3. matching ------------------------------------------------------------------------------------


def rule_score(frame: pd.DataFrame, columns: list[str], weights: dict) -> np.ndarray:
    """Linearly weighted rule of slide 11; the weights of the features of this feature set, scaled to sum 1."""
    used = {c: w for c, w in weights.items() if c in columns}
    return sum(frame[c].astype(float).fillna(0).to_numpy() * w for c, w in used.items()) / sum(used.values())


def learner(name: str, seed: int):
    """(unfitted model, hyperparameters to try) of slides 73 and 75."""
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from xgboost import XGBClassifier

    if name == "logreg":
        model = make_pipeline(SimpleImputer(add_indicator=True), StandardScaler(),
                              LogisticRegression(max_iter=2000, random_state=seed))
        return model, {"logisticregression__C": [0.1, 1, 10]}
    if name == "random_forest":
        return (RandomForestClassifier(n_estimators=300, class_weight="balanced", n_jobs=-1, random_state=seed),
                {"max_depth": [6, None], "min_samples_leaf": [1, 3]})
    if name == "xgboost":
        return (XGBClassifier(n_estimators=300, learning_rate=0.05, n_jobs=-1, random_state=seed, verbosity=0),
                {"max_depth": [3, 5], "min_child_weight": [1, 3]})
    raise ValueError(f"Unknown matcher {name}")


def fit_matcher(name: str, columns: list[str], train: pd.DataFrame, weights: dict, seed: int):
    """A function from a frame of pairs to scores, and what the model found important."""
    if name == "rule":
        return (lambda frame: rule_score(frame, columns, weights)), {}, {c: w for c, w in weights.items() if c in columns}
    from sklearn.model_selection import GridSearchCV, GroupKFold

    x = train[columns].astype(float)
    groups = train.r  # a record stays in one fold
    folds = min(3, groups.nunique(), int(train.label.sum()), int((1 - train.label).sum()))
    model, grid = learner(name, seed)
    if folds > 1:
        search = GridSearchCV(model, grid, cv=GroupKFold(folds), scoring="f1", n_jobs=1)
        search.fit(x, train.label, groups=groups)
        model, params = search.best_estimator_, {k: v for k, v in search.best_params_.items()}
    else:
        model.fit(x, train.label)
        params = {}
    return ((lambda frame: model.predict_proba(frame[columns].astype(float))[:, 1]), params,
            importances(model, columns))


def importances(model, columns: list[str]) -> dict:
    final = model[-1] if hasattr(model, "steps") else model
    values = final.coef_[0][:len(columns)] if hasattr(final, "coef_") else final.feature_importances_
    return dict(sorted(((c, round(float(v), 4)) for c, v in zip(columns, values)), key=lambda kv: -abs(kv[1])))


def f1_of(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def best_threshold(y: np.ndarray, scores: np.ndarray) -> float:
    if len(set(y)) < 2:
        return 0.5
    from sklearn.metrics import precision_recall_curve

    precision, recall, thresholds = precision_recall_curve(y, scores)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
    return float(thresholds[int(np.argmax(f1[:-1]))])


def on_gold(y: np.ndarray, predicted: np.ndarray) -> dict:
    return f1_of(int((predicted & (y == 1)).sum()), int((predicted & (y == 0)).sum()), int((~predicted & (y == 1)).sum()))


# --- 4. selection -----------------------------------------------------------------------------------

SELECTIONS = ("all_above", "greedy", "bipartite", "stable")


def select(pairs: pd.DataFrame, how: str) -> pd.DataFrame:
    """The pairs that become correspondences. all_above: local matching; the others global 1:1 matching (slide 19)."""
    if how == "all_above" or pairs.empty:
        return pairs
    from PyDI.entitymatching import GreedyOneToOneMatchingAlgorithm, MaximumBipartiteMatching, StableMatching

    clusterer = {"greedy": GreedyOneToOneMatchingAlgorithm, "bipartite": MaximumBipartiteMatching,
                 "stable": StableMatching}[how]()
    out = clusterer.cluster(pd.DataFrame({"id1": "d" + pairs.l.astype(str), "id2": "o" + pairs.r.astype(str),
                                          "score": pairs.score.astype(float), "notes": ""}))
    keep = set(zip(out.id1.str[1:].astype(int), out.id2.str[1:].astype(int)))
    return pairs[[p in keep for p in zip(pairs.l, pairs.r)]]


# --- evaluation on all pairs ------------------------------------------------------------------------


class ClosedWorld:
    """Every known pair: same iD on both sides. half(i) puts each DBLP record into dev or held_out for good."""

    def __init__(self, left: list[Person], right: list[Person], excluded: set[int]):
        by_orcid = defaultdict(list)
        for r, p in enumerate(right):
            if p.orcid:
                by_orcid[p.orcid].append(r)
        self.left, self.right, self.excluded = left, right, excluded
        self.truth = {(l, r) for l, p in enumerate(left) for r in by_orcid.get(p.orcid, ())}
        self.halves = {"dev": set(), "held_out": set()}
        for l, p in enumerate(left):
            if l not in excluded:
                self.halves["dev" if hashlib.md5(p.id.encode()).digest()[0] % 2 else "held_out"].add(l)

    def score(self, pairs: pd.DataFrame, half: str | None = None) -> dict:
        allowed = set().union(*self.halves.values()) if half is None else self.halves[half]
        tp = fp = open_ = 0
        for l, r in zip(pairs.l, pairs.r):
            if l not in allowed:
                continue
            a, b = self.left[l].orcid, self.right[r].orcid
            if a and b:
                tp, fp = tp + (a == b), fp + (a != b)
            else:
                open_ += 1
        known = sum(l in allowed for l, _ in self.truth)
        return {**f1_of(tp, fp, known - tp), "true_positives": tp, "false_positives": fp, "unverified": open_,
                "known_pairs": known}


def blocking_quality(table: pd.DataFrame, truth: set, name: str, n_left: int, n_right: int) -> dict:
    """Reduction ratio and pair completeness (slide 37) of a mask of the table."""
    found = sum(p in truth for p in zip(table.l, table.r))
    return {"blocking": name, "pairs": len(table), "reduction_ratio": round(1 - len(table) / (n_left * n_right), 6),
            "pair_completeness": round(found / len(truth), 4) if truth else None, "pairs_per_known_match":
            round(len(table) / found, 1) if found else None}


def mask(table: pd.DataFrame, blocking: str) -> pd.Series:
    """'name_key+shared_work' -> the pairs of either blocker."""
    return table[blocking.split("+")].any(axis=1)


# --- the whole run ----------------------------------------------------------------------------------


def compare_models(table: pd.DataFrame, pairs: pd.DataFrame, world: ClosedWorld, c: dict, say) -> tuple[list, dict]:
    """Every feature set with every matcher on the default blocking; the winner by validation F1, then dev F1."""
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    grid, winner = [], None
    scope = table[mask(table, c["default_blocking"])]
    for columns_name, name in itertools.product(c["feature_sets"], c["matchers"]):
        columns = FEATURE_SETS[columns_name]
        score, params, important = fit_matcher(name, columns, train, c["rule_weights"], c["seed"])
        threshold = best_threshold(valid.label.to_numpy(), score(valid))
        kept = scope[score(scope) >= threshold].copy()
        row = {"features": columns_name, "matcher": name, "threshold": round(threshold, 4), "params": params,
               "validation": on_gold(valid.label.to_numpy(), score(valid) >= threshold),
               "dev": world.score(kept, "dev"), "importance": important}
        grid.append(row)
        say(f"{columns_name} / {name}: validation F1 {row['validation']['f1']}, dev F1 {row['dev']['f1']}")
        # few validation pairs often tie; the same scores on all pairs of the dev half then decide
        rank = (row["validation"]["f1"], row["dev"]["f1"])
        if winner is None or rank > winner["rank"]:
            winner = {"row": row, "score": score, "columns": columns, "rank": rank}
    return grid, winner


def run(left_path: Path, right_path: Path, out_dir: Path, c: dict, say=lambda m: None) -> dict:
    """Blocking, features, gold standard, the experiments, the final correspondences. Writes correspondences.jsonl,
    gold.jsonl, evaluation.json, hand_check.jsonl into out_dir and returns the evaluation."""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    stop = set(c["affiliation_stopwords"])
    left, right = people(left_path, stop), people(right_path, stop)
    if not any(p.dois for p in right):
        raise NotEnoughData(f"{right_path.name} has no works: the matcher compares works. Select openalex_unified in "
                            "the same run (it then reads the official openalex_works), or promote a version with works.")
    say(f"{len(left):,} left and {len(right):,} right records")

    table = candidates(left, right, c["blockers"])
    say(f"{len(table):,} candidate pairs")
    if table.empty:
        raise NotEnoughData("No candidate pairs.")
    table = features(left, right, table)
    table["label"] = labels(left, right, table)
    baseline = doi_partners(table, c["baseline_min_shared_dois"])
    pairs = gold(table, c["gold_pairs"], c["seed"])
    if not {"train", "validation", "test"} <= set(pairs.split) or pairs.label.nunique() < 2:
        raise NotEnoughData(f"Too few labelled pairs for a gold standard: {len(pairs)}")
    say(f"gold standard: {pairs.groupby(['split', 'kind']).size().to_dict()}")

    train_records = set(pairs[pairs.split == "train"].l)
    world = ClosedWorld(left, right, train_records)
    grid, winner = compare_models(table, pairs, world, c, say)
    row, score = winner["row"], winner["score"]
    say(f"winner on validation: {row['features']} / {row['matcher']}")

    scored = table[["l", "r"]].assign(score=score(table))
    # the gold standard has far more hard pairs than the data, so its threshold is too low for the data: compare
    # on the dev half. The order of the sweeps is fixed: blocking, threshold, selection.
    blockings = []
    for b in c["blockings"]:
        kept = scored[mask(table, b)]
        blockings.append({**blocking_quality(kept, world.truth, b, len(left), len(right)),
                          "dev": world.score(kept[kept.score >= row["threshold"]], "dev")})
    blocking = max(blockings, key=lambda b: b["dev"]["f1"])["blocking"]
    in_blocks = scored[mask(table, blocking)]
    sweep = [{"threshold": float(t), **world.score(in_blocks[in_blocks.score >= t], "dev")}
             for t in [row["threshold"], *c["thresholds"]]]
    threshold = max(sweep, key=lambda s: s["f1"])["threshold"]
    above = in_blocks[in_blocks.score >= threshold]
    selections = [{"selection": s, **world.score(select(above, s), "dev")} for s in c["selections"]]
    how = max(selections, key=lambda s: s["f1"])["selection"]
    final = select(above, how)
    say(f"final: {blocking}, threshold {threshold}, {how}: {len(final):,} correspondences")

    test = pairs[pairs.split == "test"]
    is_final = pd.Series(test.index.isin(final.index), index=test.index)
    evaluation = {
        "records": {"left": len(left), "right": len(right), "candidates": len(table), "known_pairs": len(world.truth)},
        "gold": {"pairs": len(pairs), "split": pairs.groupby("split").label.agg(["size", "sum"]).astype(int).to_dict("index"),
                 "kind": pairs.kind.value_counts().to_dict()},
        "baseline": {"name": "DOI partner", "min_shared_dois": c["baseline_min_shared_dois"], "pairs": int(baseline.sum()),
                     "held_out": world.score(table[baseline], "held_out"),
                     "test": on_gold(test.label.to_numpy(), baseline.loc[test.index].to_numpy()),
                     "all_records": world.score(table[baseline])},
        "models": grid,
        "blocking": blockings,
        "threshold": sweep,
        "selection": selections,
        "final": {"features": row["features"], "matcher": row["matcher"], "params": row["params"], "blocking": blocking,
                  "threshold": threshold, "selection": how, "correspondences": len(final),
                  "held_out": world.score(final, "held_out"), "all_records": world.score(final),
                  "test": gold_test(test, is_final), "importance": row["importance"]},
    }
    evaluation["errors"] = errors(table, final, world, c["seed"])
    write(left, right, table, final, pairs, evaluation, out_dir, c, row)
    return evaluation


def gold_test(test: pd.DataFrame, is_final: pd.Series) -> dict:
    """The read of the test set, with PyDI's evaluator."""
    from PyDI.entitymatching import EntityMatchingEvaluator

    ids = lambda f: pd.DataFrame({"id1": f.l.astype(str), "id2": f.r.astype(str)}).reset_index(drop=True)
    found = ids(test[is_final]).assign(score=1.0, notes="")
    truth = ids(test).assign(label=test.label.astype(int).to_numpy())
    with tempfile.TemporaryDirectory() as tmp:
        r = EntityMatchingEvaluator.evaluate_matching(found, truth, out_dir=tmp)
    return {k: round(float(r[k]), 4) for k in ("precision", "recall", "f1")}


def errors(table: pd.DataFrame, final: pd.DataFrame, world: ClosedWorld, seed: int, n: int = 25) -> dict:
    """What the final matcher gets wrong, by likely cause, with examples for reading by hand."""
    rng = random.Random(seed)
    described = table.set_index(["l", "r"])
    found = set(zip(final.l, final.r))
    wrong = [p for p in found if world.left[p[0]].orcid and world.right[p[1]].orcid
             and world.left[p[0]].orcid != world.right[p[1]].orcid]
    missed = world.truth - found
    candidates_ = set(zip(table.l, table.r))

    def show(p) -> dict:
        a, b = world.left[p[0]], world.right[p[1]]
        d = described.loc[p] if p in candidates_ else None
        return {"dblp": a.name, "dblp_id": a.id, "openalex": b.name, "openalex_id": b.id,
                "shared_works": int(d.shared_works) if d is not None else 0,
                "name_jaro_winkler": round(float(d.name_jaro_winkler), 3) if d is not None else None}

    same_name = sum(described.loc[p, "name_jaro_winkler"] >= 0.9 for p in wrong)
    return {"false_positives": len(wrong), "false_positives_same_name": int(same_name),
            "false_positives_other_name": len(wrong) - int(same_name),
            "false_negatives": len(missed), "false_negatives_not_compared": len(missed - candidates_),
            "false_negatives_no_shared_work": sum(p in candidates_ and described.loc[p, "shared_works"] == 0 for p in missed),
            "sample_false_positives": [show(p) for p in rng.sample(sorted(wrong), min(n, len(wrong)))],
            "sample_false_negatives": [show(p) for p in rng.sample(sorted(missed), min(n, len(missed)))]}


def write(left, right, table, final, pairs, evaluation, out_dir: Path, c: dict, row: dict) -> None:
    matcher = f"{row['matcher']}/{row['features']}"
    with open(out_dir / "correspondences.jsonl", "w", encoding="utf-8") as f:
        for l, r, score in zip(final.l, final.r, final.score):
            a, b = left[l].id, right[r].id
            f.write(json.dumps({"pair_id": f"{a}|{b}", "dblp_id": a, "openalex_id": b, "score": round(float(score), 4),
                                "matcher": matcher}, ensure_ascii=False) + "\n")
    with open(out_dir / "gold.jsonl", "w", encoding="utf-8") as f:
        for p in pairs.itertuples():
            f.write(json.dumps({"dblp_id": left[p.l].id, "openalex_id": right[p.r].id, "label": int(p.label),
                                "kind": p.kind, "split": p.split, "dblp_name": left[p.l].name,
                                "openalex_name": right[p.r].name, "shared_works": int(p.shared_works)},
                               ensure_ascii=False) + "\n")
    rng = np.random.default_rng(c["seed"])
    unchecked = final[[not (left[l].orcid and right[r].orcid) for l, r in zip(final.l, final.r)]]
    picked = unchecked.loc[rng.choice(unchecked.index, min(c["hand_check_pairs"], len(unchecked)), replace=False)]
    with open(out_dir / "hand_check.jsonl", "w", encoding="utf-8") as f:
        for p in picked.itertuples():
            a, b = left[p.l], right[p.r]
            f.write(json.dumps({"dblp_id": a.id, "dblp_name": a.name, "dblp_affiliation": a.affiliation_text,
                                "openalex_id": b.id, "openalex_name": b.name, "openalex_affiliation": b.affiliation_text,
                                "score": round(float(p.score), 4), "shared_dois": sorted(a.dois & b.dois)[:5],
                                "same_person": None}, ensure_ascii=False) + "\n")
    (out_dir / "evaluation.json").write_text(json.dumps(evaluation, indent=2, ensure_ascii=False, default=str) + "\n",
                                             encoding="utf-8")
