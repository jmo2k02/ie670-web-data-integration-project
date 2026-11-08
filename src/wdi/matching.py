"""Matching (WEB-13), the step of identity resolution after blocking (wdi.identity_resolution.blocking): which DBLP and ORCID records
describe the same researcher as an OpenAlex seed author.

The steps of the lecture (WDI05, slide 21) after blocking, each with several alternatives so that experiments can
compare them:

1. Candidate pairs: the pairs of the blocking stage (wdi.identity_resolution.blocking), seed author against target record.
2. Features: similarity of names, work titles, years and affiliation of a pair (features()). The ORCID iD is never a
   feature: Person.orcid is read only by labels(), by the gold standard and by the evaluation. DOIs are not used at
   all (course rule): Person holds none, so works are compared by their titles only.
3. Scoring: a weighted rule and three learned models turn the features into a score (fit_matcher()).
4. Selection: which pairs above the threshold become correspondences (SELECTIONS; PyDI's 1:1 algorithms).

Evaluation, with the ORCID iD as the label. Every person is in train, validation or test by blocking.split_for(), the
split of blocking, so a person is never in two splits, in blocking or in matching:
- gold standard (gold()): about 1,500 labelled candidate pairs, 20 % random matches, 50 % corner cases, 30 % random
  non-matches; a pair belongs to a split if both of its records do. Models are trained on train; models and their
  thresholds are compared on validation; test is read once, for the final matcher.
- all pairs (ClosedWorld): every prediction against every known pair, per split of the target records. Every seed
  author has an iD, so a target record with an iD has a known answer. The final threshold and selection are chosen
  on the validation people; the final numbers are those of the test people.

PyDI's matchers compare pair by pair in Python on pandas rows. features() computes the columns once per pair instead,
and every alternative reads the same table.
"""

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

from wdi.identity_resolution import blocking
from wdi.overlap import normalize, tokens
from wdi.schema import read

MAX_NAMES = 25  # some OpenAlex records merge several people and list dozens of name variants

NAME = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard"]
WORKS = ["shared_titles", "shared_capped", "title_overlap", "best_seed", "best_target", "mutual_best", "margin_seed",
         "margin_target"]
OTHER = ["first_year_sim", "last_year_sim", "paper_count_ratio", "affiliation_overlap"]
FEATURE_SETS = {"name": NAME, "name_works": NAME + WORKS, "all": NAME + WORKS + OTHER}


@dataclass(slots=True)
class Person:
    id: str
    orcid: str | None  # evaluation only
    name: str
    names: list[str]
    tokens: frozenset
    titles: frozenset  # hashes of the normalized titles (blocking.title_keys); DOIs are never read
    first: int | None
    last: int | None
    papers: int | None
    affiliation: frozenset
    affiliation_text: str | None


def person(r: dict, stop: set, min_title_tokens: int, vocabulary: set | None = None) -> Person:
    names = list(dict.fromkeys(n for n in map(normalize, [r["name"], *(r["name_variants"] or [])][:MAX_NAMES]) if n))
    titles = blocking.title_keys(r["works"], min_title_tokens, vocabulary)
    return Person(r["source_id"], blocking.checked_orcid(r["orcid"]), r["name"] or "", names,
                  frozenset(t for n in names for t in n.split()), frozenset(map(hash, titles)),
                  r.get("first_publication_year"), r.get("last_publication_year"), r.get("paper_count"),
                  frozenset(tokens(r.get("current_affiliation"), stop)), r.get("current_affiliation"))


def people(path: Path, stop: set, min_title_tokens: int, vocabulary: set | None = None) -> list[Person]:
    return [person(r, stop, min_title_tokens, vocabulary) for r in read(path)]


def seed_titles(path: Path, min_title_tokens: int) -> set[str]:
    """Every title key of the seed: target titles outside it can never be shared and are not kept."""
    return {t for r in read(path) for t in blocking.title_keys(r["works"], min_title_tokens)}


class NotEnoughData(ValueError):
    """The inputs allow no matching or no evaluation, e.g. too few labelled pairs."""


# --- 1. candidate pairs -----------------------------------------------------------------------------


def candidates(seed: list[Person], target: list[Person], path: Path) -> pd.DataFrame:
    """The candidate pairs of the blocking stage as positions: columns s (seed) and t (target)."""
    pairs = blocking.candidate_pairs(path)
    s_of = {p.id: i for i, p in enumerate(seed)}
    t_of = {p.id: i for i, p in enumerate(target)}
    table = pd.DataFrame({"s": pairs.id1.map(s_of), "t": pairs.id2.map(t_of)})
    if table.isna().any().any():
        raise NotEnoughData(f"{int(table.isna().any(axis=1).sum())} candidate pairs name records the inputs do not "
                            "have: blocking read other input versions")
    return table.astype(np.int64)


# --- 2. features ------------------------------------------------------------------------------------


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


def year_sim(a: int | None, b: int | None, dmax: int = 10) -> float:
    """sim_num_abs of slide 68."""
    return float("nan") if a is None or b is None else max(0.0, 1 - abs(a - b) / dmax)


def pair_features(a: Person, b: Person) -> tuple:
    shared_titles, tiny_titles = len(a.titles & b.titles), min(len(a.titles), len(b.titles))
    names = list(itertools.product(a.names, b.names)) or [("", "")]
    papers = (a.papers, b.papers)
    return (max(JaroWinkler.normalized_similarity(x, y) for x, y in names),
            max(Levenshtein.normalized_similarity(x, y) for x, y in names),
            jaccard(a.tokens, b.tokens),
            shared_titles, shared_titles / tiny_titles if tiny_titles else 0.0,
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


def features(seed: list[Person], target: list[Person], table: pd.DataFrame) -> pd.DataFrame:
    """The table with one column per feature. mutual_best: a namesake shares fewer works than the person, so the
    person is the best partner of each other; it depends on the candidates, which is why it is computed on all."""
    columns = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard", "shared_titles", "title_overlap", *OTHER]
    rows = [pair_features(seed[s], target[t]) for s, t in zip(table.s, table.t)]
    table = pd.concat([table, pd.DataFrame(rows, columns=columns, index=table.index)], axis=1)
    table["shared_capped"] = table.shared_titles.clip(upper=20) / 20
    table["best_seed"], table["margin_seed"] = ranked(table, "s", "shared_titles")
    table["best_target"], table["margin_target"] = ranked(table, "t", "shared_titles")
    table["mutual_best"] = table.best_seed & table.best_target
    return table


def labels(seed: list[Person], target: list[Person], table: pd.DataFrame) -> pd.Series:
    """1 same iD, 0 different iDs, NaN without an iD on either side. The only use of the iD on pairs."""
    a = pd.Series([seed[i].orcid for i in table.s], index=table.index)
    b = pd.Series([target[i].orcid for i in table.t], index=table.index)
    return (a == b).astype(float).where(a.notna() & b.notna())


def splits(seed: list[Person], target: list[Person], table: pd.DataFrame, split_seed: str) -> pd.Series:
    """The split of a pair: that of both of its people, None if they are in different splits or one has no iD."""
    def of(p: Person):
        return blocking.split_for(p.orcid, split_seed) if p.orcid else None

    s_split = [of(p) for p in seed]
    t_split = [of(p) for p in target]
    return pd.Series([a if a == b else None for a, b in ((s_split[s], t_split[t]) for s, t in zip(table.s, table.t))],
                     index=table.index, dtype=object)


def title_partners(table: pd.DataFrame, min_shared: int) -> pd.Series:
    """The baseline: the title partner of CONTEXT.md, the rule of overlap.DoiMatcher on titles instead of DOIs."""
    return table.mutual_best & (table.shared_titles >= min_shared)


# --- gold standard ----------------------------------------------------------------------------------


def gold(table: pd.DataFrame, size: int, seed: int) -> pd.DataFrame:
    """Labelled pairs in the mix of slide 34, each in the split of its people. Pairs a simple method gets wrong are
    the corner cases: matches with few shared titles or a different name, non-matches with the same name or many
    shared titles."""
    rng = np.random.default_rng(seed)
    labelled = table[table.label.notna() & table.split.notna()]
    pos, neg = labelled[labelled.label == 1], labelled[labelled.label == 0]
    parts, used = [], pd.Index([])

    def take(pool: pd.DataFrame, n: int, kind: str) -> None:
        nonlocal used
        pool = pool[~pool.index.isin(used)]
        picked = pool.loc[rng.choice(pool.index, min(n, len(pool)), replace=False)]
        used = used.union(picked.index)
        parts.append(picked.assign(kind=kind))

    corner = size // 2
    take(pos[(pos.shared_titles < 5) | (pos.name_jaro_winkler < 0.85)], corner // 3, "corner_match")
    take(neg[neg.name_jaro_winkler >= 0.9], corner // 3, "corner_same_name")
    take(neg[neg.shared_titles >= 5], corner - 2 * (corner // 3), "corner_shared_titles")
    take(pos, size // 5, "random_match")
    take(neg, size - corner - size // 5, "random_non_match")
    return pd.concat(parts)


# --- 3. scoring -------------------------------------------------------------------------------------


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
    """A function from a frame of pairs to scores, the chosen hyperparameters and what the model found important."""
    if name == "rule":
        return (lambda frame: rule_score(frame, columns, weights)), {}, {c: w for c, w in weights.items() if c in columns}
    from sklearn.model_selection import GridSearchCV, GroupKFold

    x = train[columns].astype(float)
    groups = train.s  # a seed author stays in one fold
    folds = min(3, groups.nunique(), int(train.label.sum()), int((1 - train.label).sum()))
    model, grid = learner(name, seed)
    if folds > 1:
        search = GridSearchCV(model, grid, cv=GroupKFold(folds), scoring="f1", n_jobs=1)
        search.fit(x, train.label, groups=groups)
        model, params = search.best_estimator_, dict(search.best_params_)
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
    out = clusterer.cluster(pd.DataFrame({"id1": "s" + pairs.s.astype(str), "id2": "t" + pairs.t.astype(str),
                                          "score": pairs.score.astype(float), "notes": ""}))
    keep = set(zip(out.id1.str[1:].astype(int), out.id2.str[1:].astype(int)))
    return pairs[[p in keep for p in zip(pairs.s, pairs.t)]]


# --- evaluation on all pairs ------------------------------------------------------------------------


class ClosedWorld:
    """Every known pair: an iD that occurs once in the seed and once in the target. The target records with an iD
    are grouped by the split of their iD."""

    def __init__(self, seed: list[Person], target: list[Person], split_seed: str):
        by_orcid = defaultdict(list)
        for s, p in enumerate(seed):
            if p.orcid:
                by_orcid[p.orcid].append(s)
        targets = defaultdict(list)
        for t, p in enumerate(target):
            if p.orcid:
                targets[p.orcid].append(t)
        self.seed, self.target = seed, target
        self.truth = {(by_orcid[o][0], ts[0]) for o, ts in targets.items() if len(ts) == 1 and len(by_orcid[o]) == 1}
        self.splits = {"train": set(), "validation": set(), "test": set()}
        for t, p in enumerate(target):
            if p.orcid:
                self.splits[blocking.split_for(p.orcid, split_seed)].add(t)

    def score(self, pairs: pd.DataFrame, split: str | None = None) -> dict:
        """Precision, recall, F1 of the predictions whose target record is in the split (all: every record).
        A pair with the same iD that is no known pair (the iD is on several records) counts as neither."""
        allowed = None if split is None else self.splits[split]
        tp = fp = open_ = 0
        for s, t in zip(pairs.s, pairs.t):
            if allowed is not None and t not in allowed:
                continue
            a, b = self.seed[s].orcid, self.target[t].orcid
            if not (a and b):
                open_ += 1
            elif (s, t) in self.truth:
                tp += 1
            elif a != b:
                fp += 1
        known = sum(allowed is None or t in allowed for _, t in self.truth)
        return {**f1_of(tp, fp, known - tp), "true_positives": tp, "false_positives": fp, "unverified": open_,
                "known_pairs": known}


# --- the whole run ----------------------------------------------------------------------------------


def compare_models(table: pd.DataFrame, pairs: pd.DataFrame, world: ClosedWorld, c: dict, say) -> tuple[list, dict]:
    """Every feature set with every matcher; the winner by gold validation F1, then F1 on all pairs of the
    validation people."""
    train, valid = pairs[pairs.split == "train"], pairs[pairs.split == "validation"]
    grid, winner = [], None
    for columns_name, name in itertools.product(c["feature_sets"], c["matchers"]):
        columns = FEATURE_SETS[columns_name]
        score, params, important = fit_matcher(name, columns, train, c["rule_weights"], c["seed"])
        threshold = best_threshold(valid.label.to_numpy(), score(valid))
        kept = table[score(table) >= threshold]
        row = {"features": columns_name, "matcher": name, "threshold": round(threshold, 4), "params": params,
               "validation": on_gold(valid.label.to_numpy(), score(valid) >= threshold),
               "validation_all_pairs": world.score(kept, "validation"), "importance": important}
        grid.append(row)
        say(f"{columns_name} / {name}: gold validation F1 {row['validation']['f1']}, "
            f"all pairs F1 {row['validation_all_pairs']['f1']}")
        # few validation pairs often tie; the same scores on all pairs of the validation people then decide
        rank = (row["validation"]["f1"], row["validation_all_pairs"]["f1"])
        if winner is None or rank > winner["rank"]:
            winner = {"row": row, "score": score, "rank": rank}
    return grid, winner


def resolve(seed: list[Person], target: list[Person], candidate_path: Path, c: dict, split_seed: str,
            say=lambda m: None) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Features, gold standard, the experiments and the final correspondences of one target source.
    Returns the evaluation, the candidate table, the final pairs and the gold pairs."""
    table = candidates(seed, target, candidate_path)
    say(f"{len(table):,} candidate pairs")
    if table.empty:
        raise NotEnoughData("No candidate pairs.")
    table = features(seed, target, table)
    table["label"] = labels(seed, target, table)
    table["split"] = splits(seed, target, table, split_seed)
    baseline = title_partners(table, c["baseline_min_shared_titles"])
    pairs = gold(table, c["gold_pairs"], c["seed"])
    if not {"train", "validation", "test"} <= set(pairs.split) or pairs.label.nunique() < 2:
        raise NotEnoughData(f"Too few labelled pairs for a gold standard: {len(pairs)}")
    say(f"gold standard: {pairs.groupby(['split', 'kind']).size().to_dict()}")

    world = ClosedWorld(seed, target, split_seed)
    grid, winner = compare_models(table, pairs, world, c, say)
    row, score = winner["row"], winner["score"]
    say(f"winner on validation: {row['features']} / {row['matcher']}")

    scored = table[["s", "t"]].assign(score=score(table))
    # the gold standard has far more hard pairs than the data, so its threshold is too low for the data: the
    # threshold, then the selection, are chosen on all pairs of the validation people
    sweep = [{"threshold": float(t), **world.score(scored[scored.score >= t], "validation")}
             for t in [row["threshold"], *c["thresholds"]]]
    threshold = max(sweep, key=lambda s: s["f1"])["threshold"]
    above = scored[scored.score >= threshold]
    selections = [{"selection": s, **world.score(select(above, s), "validation")} for s in c["selections"]]
    how = max(selections, key=lambda s: s["f1"])["selection"]
    final = select(above, how)
    say(f"final: threshold {threshold}, {how}: {len(final):,} correspondences")

    test = pairs[pairs.split == "test"]
    is_final = pd.Series(test.index.isin(final.index), index=test.index)
    evaluation = {
        "records": {"seed": len(seed), "target": len(target), "candidates": len(table), "known_pairs": len(world.truth),
                    "known_pairs_per_split": {k: sum(t in v for _, t in world.truth) for k, v in world.splits.items()}},
        "gold": {"pairs": len(pairs), "split": pairs.groupby("split").label.agg(["size", "sum"]).astype(int).to_dict("index"),
                 "kind": pairs.kind.value_counts().to_dict()},
        "baseline": {"name": "title partner", "min_shared_titles": c["baseline_min_shared_titles"],
                     "pairs": int(baseline.sum()), "test_all_pairs": world.score(table[baseline], "test"),
                     "test": on_gold(test.label.to_numpy(), baseline.loc[test.index].to_numpy()),
                     "all_records": world.score(table[baseline])},
        "models": grid,
        "threshold": sweep,
        "selection": selections,
        "final": {"features": row["features"], "matcher": row["matcher"], "params": row["params"],
                  "threshold": threshold, "selection": how, "correspondences": len(final),
                  "test_all_pairs": world.score(final, "test"), "all_records": world.score(final),
                  "test": gold_test(test, is_final), "importance": row["importance"]},
    }
    evaluation["errors"] = errors(table, final, world, c["seed"])
    return evaluation, table, final, pairs


def gold_test(test: pd.DataFrame, is_final: pd.Series) -> dict:
    """The read of the test set, with PyDI's evaluator."""
    from PyDI.entitymatching import EntityMatchingEvaluator

    ids = lambda f: pd.DataFrame({"id1": f.s.astype(str), "id2": f.t.astype(str)}).reset_index(drop=True)
    found = ids(test[is_final]).assign(score=1.0, notes="")
    truth = ids(test).assign(label=test.label.astype(int).to_numpy())
    with tempfile.TemporaryDirectory() as tmp:
        r = EntityMatchingEvaluator.evaluate_matching(found, truth, out_dir=tmp)
    return {k: round(float(r[k]), 4) for k in ("precision", "recall", "f1")}


def errors(table: pd.DataFrame, final: pd.DataFrame, world: ClosedWorld, seed: int, n: int = 25) -> dict:
    """What the final matcher gets wrong, by likely cause, with examples for reading by hand."""
    rng = random.Random(seed)
    described = table.set_index(["s", "t"])
    found = set(zip(final.s, final.t))
    wrong = [p for p in found if world.seed[p[0]].orcid and world.target[p[1]].orcid
             and world.seed[p[0]].orcid != world.target[p[1]].orcid]
    missed = world.truth - found
    compared = set(zip(table.s, table.t))

    def show(p) -> dict:
        a, b = world.seed[p[0]], world.target[p[1]]
        d = described.loc[p] if p in compared else None
        return {"openalex": a.name, "openalex_id": a.id, "target": b.name, "target_id": b.id,
                "shared_titles": int(d.shared_titles) if d is not None else 0,
                "name_jaro_winkler": round(float(d.name_jaro_winkler), 3) if d is not None else None}

    same_name = sum(described.loc[p, "name_jaro_winkler"] >= 0.9 for p in wrong)
    return {"false_positives": len(wrong), "false_positives_same_name": int(same_name),
            "false_positives_other_name": len(wrong) - int(same_name),
            "false_negatives": len(missed), "false_negatives_not_compared": len(missed - compared),
            "false_negatives_no_shared_title": int(sum(p in compared and described.loc[p, "shared_titles"] == 0
                                                       for p in missed)),
            "sample_false_positives": [show(p) for p in rng.sample(sorted(wrong), min(n, len(wrong)))],
            "sample_false_negatives": [show(p) for p in rng.sample(sorted(missed), min(n, len(missed)))]}


OUTPUTS = ("correspondences.jsonl", "gold.jsonl", "hand_check.jsonl", "evaluation.json")


def run(openalex: Path, targets: dict[str, tuple[Path, Path] | None], out_dir: Path, c: dict, split_seed: str,
        say=lambda m: None) -> dict:
    """Matching of every target ({'dblp': (records, candidate pairs), 'orcid': ... or None}) against the
    OpenAlex seed. Writes OUTPUTS into out_dir and returns the evaluation per target."""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    stop, tokens_ = set(c["affiliation_stopwords"]), c["min_title_tokens"]
    seed = people(openalex, stop, tokens_)
    vocabulary = seed_titles(openalex, tokens_)
    say(f"{len(seed):,} seed authors")
    evaluation, files = {}, {name: open(out_dir / name, "w", encoding="utf-8") for name in OUTPUTS[:3]}
    rng = np.random.default_rng(c["seed"])
    try:
        for source, paths in targets.items():
            if paths is None:
                evaluation[source] = {"skipped": f"no {source} version"}
                continue
            target = people(paths[0], stop, tokens_, vocabulary)
            say(f"{source}: {len(target):,} records")
            try:
                ev, table, final, pairs = resolve(seed, target, paths[1], c, split_seed, lambda m: say(f"{source}: {m}"))
            except NotEnoughData as e:
                say(f"{source}: no correspondences: {e}")
                evaluation[source] = {"skipped": str(e)}
                continue
            evaluation[source] = ev
            write(source, seed, target, final, pairs, ev, files, c, rng)
    finally:
        for f in files.values():
            f.close()
    (out_dir / "evaluation.json").write_text(json.dumps(evaluation, indent=2, ensure_ascii=False, default=str) + "\n",
                                             encoding="utf-8")
    return evaluation


def write(source: str, seed, target, final, pairs, evaluation, files: dict, c: dict, rng) -> None:
    final_row = evaluation["final"]
    matcher = f"{final_row['matcher']}/{final_row['features']}"
    for s, t, score in zip(final.s, final.t, final.score):
        a, b = seed[s].id, target[t].id
        files["correspondences.jsonl"].write(json.dumps(
            {"pair_id": f"{source}|{b}|{a}", "openalex_id": a, "source": source, "source_id": b,
             "score": round(float(score), 4), "matcher": matcher}, ensure_ascii=False) + "\n")
    for p in pairs.itertuples():
        files["gold.jsonl"].write(json.dumps(
            {"source": source, "openalex_id": seed[p.s].id, "source_id": target[p.t].id, "label": int(p.label),
             "kind": p.kind, "split": p.split, "openalex_name": seed[p.s].name, "target_name": target[p.t].name,
             "shared_titles": int(p.shared_titles)}, ensure_ascii=False) + "\n")
    unchecked = final[[not target[t].orcid for t in final.t]]
    picked = unchecked.loc[rng.choice(unchecked.index, min(c["hand_check_pairs"], len(unchecked)), replace=False)]
    for p in picked.itertuples():
        a, b = seed[p.s], target[p.t]
        files["hand_check.jsonl"].write(json.dumps(
            {"source": source, "openalex_id": a.id, "openalex_name": a.name,
             "openalex_affiliation": a.affiliation_text, "source_id": b.id, "target_name": b.name,
             "target_affiliation": b.affiliation_text, "score": round(float(p.score), 4),
             "shared_titles": len(a.titles & b.titles), "same_person": None}, ensure_ascii=False) + "\n")
