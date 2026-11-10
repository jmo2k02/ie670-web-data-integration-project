"""Similarity metrics (WDI05, slide 21: normalize, then apply attribute-specific similarity metrics): how similar
the two records of every candidate pair of blocking are, by name, work titles, years and affiliation.

One table per target, <target>_similarities.parquet, one row per candidate pair in the order of blocking's file:
openalex_id, source_id, the names and affiliations of both records (for reading), s and t (the positions of both
records in their input files, which the later stages join on), then one column per metric. PyDI's matchers compare
pair by pair in Python on pandas rows; this table computes every metric once per pair, and every matcher reads it.

The ORCID iD is never a metric (records.Person has none), DOIs are not used: works are compared by title only.

Adding a metric (WEB-14): compute it in pair_features() (a value of two Persons) or in features() (a value that
depends on the other candidates, like mutual_best), name its column in NAME, WORKS or OTHER, and it is in the
feature sets of FEATURE_SETS that contain that list. A new attribute of a record goes into records.Person first.
"""

import itertools
import json
import warnings
from pathlib import Path

import pandas as pd
from rapidfuzz import fuzz, process
from rapidfuzz.distance import JaroWinkler, Levenshtein

from wdi.identity_resolution.records import TARGETS, NotEnoughData, Person, candidates, people, seed_titles

NAME = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard"]
WORKS = ["shared_titles", "shared_capped", "title_overlap", "best_seed", "best_target", "mutual_best", "margin_seed",
         "margin_target"]
OTHER = ["first_year_sim", "last_year_sim", "paper_count_ratio", "affiliation_overlap"]
# how common a name is (a record among many candidates needs more evidence) and the name with its words sorted
CONTEXT = ["name_token_sort", "candidates_target", "candidates_seed"]
METRICS = NAME + WORKS + OTHER + CONTEXT
FEATURE_SETS = {"name": NAME, "name_works": NAME + WORKS, "all": NAME + WORKS + OTHER, "all_context": METRICS}
PAIR = ["openalex_id", "source_id", "openalex_name", "target_name", "openalex_affiliation", "target_affiliation",
        "s", "t"]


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


def name_token_sort(a: Person, b: Person) -> float:
    """Best token sort ratio of their names: 'wang wei' and 'wei wang' are the same name."""
    best = [process.extractOne(x, b.names, scorer=fuzz.token_sort_ratio) for x in a.names] if b.names else []
    return max((m[1] for m in best if m), default=0) / 100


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
    """The table of positions s, t with one column per metric. mutual_best: a namesake shares fewer works than the
    person, so the person is the best partner of each other; it depends on the candidates, which is why it is
    computed on all."""
    columns = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard", "shared_titles", "title_overlap", *OTHER]
    rows = [pair_features(seed[s], target[t]) for s, t in zip(table.s, table.t)]
    table = pd.concat([table, pd.DataFrame(rows, columns=columns, index=table.index)], axis=1)
    table["shared_capped"] = table.shared_titles.clip(upper=20) / 20
    table["best_seed"], table["margin_seed"] = ranked(table, "s", "shared_titles")
    table["best_target"], table["margin_target"] = ranked(table, "t", "shared_titles")
    table["mutual_best"] = table.best_seed & table.best_target
    table["name_token_sort"] = [name_token_sort(seed[s], target[t]) for s, t in zip(table.s, table.t)]
    table["candidates_target"] = table.groupby("t").s.transform("size")
    table["candidates_seed"] = table.groupby("s").t.transform("size")
    return table


def similarities(seed: list[Person], target: list[Person], candidate_path: Path) -> pd.DataFrame:
    """The similarity table of one target: PAIR, then every metric."""
    table = candidates(seed, target, candidate_path)
    if table.empty:
        raise NotEnoughData("No candidate pairs.")
    table = features(seed, target, table)
    a, b = [seed[s] for s in table.s], [target[t] for t in table.t]
    table["openalex_id"], table["source_id"] = [p.id for p in a], [p.id for p in b]
    table["openalex_name"], table["target_name"] = [p.name for p in a], [p.name for p in b]
    table["openalex_affiliation"] = [p.affiliation_text for p in a]
    table["target_affiliation"] = [p.affiliation_text for p in b]
    return table[PAIR + METRICS]


def file(target: str) -> str:
    return f"{target}_similarities.parquet"


OUTPUTS = (*(file(t) for t in TARGETS), "similarity_metrics.json")


def run(openalex: Path, targets: dict[str, tuple[Path, Path] | None], out_dir: Path, c: dict,
        say=lambda m: None) -> dict:
    """The similarity table of every target ({'dblp': (records, candidate pairs), 'orcid': ... or None}) with the
    OpenAlex seed. Writes OUTPUTS into out_dir (an empty table for a skipped target); similarity_metrics.json and
    the result: per target the numbers of records and candidate pairs, or why it was skipped."""
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    stop, tokens_ = set(c["affiliation_stopwords"]), c["min_title_tokens"]
    seed = people(openalex, stop, tokens_)
    vocabulary = seed_titles(openalex, tokens_)
    say(f"{len(seed):,} seed authors")
    summary = {}
    for source, paths in targets.items():
        table = pd.DataFrame(columns=PAIR + METRICS)
        if paths is None:
            summary[source] = {"skipped": f"no {source} version"}
        else:
            target = people(paths[0], stop, tokens_, vocabulary)
            say(f"{source}: {len(target):,} records")
            try:
                table = similarities(seed, target, paths[1])
                summary[source] = {"seed_records": len(seed), "target_records": len(target), "candidates": len(table)}
                say(f"{source}: {len(table):,} candidate pairs")
            except NotEnoughData as e:
                say(f"{source}: skipped: {e}")
                summary[source] = {"skipped": str(e)}
        table.to_parquet(out_dir / file(source), index=False)
    (out_dir / "similarity_metrics.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
