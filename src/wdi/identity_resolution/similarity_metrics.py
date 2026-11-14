"""Similarity metrics (WDI05, slide 21: normalize, then apply attribute-specific similarity metrics): how similar
the two records of every candidate pair of blocking are, by name, work titles, years and affiliation.

One table per target, <target>_similarities.parquet, one row per candidate pair in the order of blocking's file:
openalex_id, source_id, the names and affiliations of both records (for reading), s and t (the positions of both
records in their input files, which the later stages join on), then one column per metric. PyDI's matchers compare
pair by pair in Python on pandas rows; this table computes every metric once per pair, and every matcher reads it.

The ORCID iD is never a metric (records.Person has none), DOIs are not used: works are compared by title only.

The name metrics compare the two main names; name_variant_jaro_winkler is the best Jaro-Winkler over every name and
name variant of both records, since OpenAlex lists co-authors among the variants (docs/adr/0001). The metrics of the
lecture (WDI05, slides 45 to 64), on the main names unless said otherwise:

- edit-based: Levenshtein (slide 47), Jaro (49, 50) and Jaro-Winkler (52);
- token-based: Jaccard of the words, Jaccard of the padded character trigrams of the words (55, 56), TF-IDF cosine of
  the words (57: a shared rare name counts more than a shared "Wang"), and of the words of all work titles;
- hybrid: Monge-Elkan with Jaro inside (59, 60; the OpenAlex name is the first string), extended Jaccard with Jaro
  inside (61: words as shared from a Jaro of EXTENDED_JACCARD_THETA);
- phonetic: Jaccard of the Soundex codes and of the Kölner Phonetik codes of the words (63, 64; phonetic.py).

Most are computed for all pairs at once (rapidfuzz.process.cpdist, sparse matrices): DBLP has 1.5 million candidate
pairs. similarity_metrics.json keeps the seconds each group of metrics took.

Adding a metric (WEB-14): compute it in pair_features() (a value of two Persons) or in features() (a value that
depends on the other candidates, like mutual_best, or one computed for all pairs at once), name its column in NAME,
WORKS or OTHER, and it is in the feature sets of FEATURE_SETS that contain that list. A new attribute of a record goes
into records.Person first.
"""

import itertools
import json
import time
import warnings
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from rapidfuzz.distance import Jaro, JaroWinkler, Levenshtein
from rapidfuzz.process import cpdist

from wdi.identity_resolution import phonetic
from wdi.identity_resolution.records import TARGETS, NotEnoughData, Person, candidates, people, seed_titles

NAME = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard", "name_variant_jaro_winkler", "name_jaro",
        "name_ngram_jaccard", "name_monge_elkan", "name_extended_jaccard", "name_soundex", "name_koelner_phonetik",
        "name_tfidf_cosine"]
WORKS = ["shared_titles", "shared_capped", "title_overlap", "title_tfidf_cosine", "best_seed", "best_target",
         "mutual_best", "margin_seed", "margin_target"]
OTHER = ["first_year_sim", "last_year_sim", "paper_count_ratio", "affiliation_overlap"]
FEATURE_SETS = {"name": NAME, "name_works": NAME + WORKS, "all": NAME + WORKS + OTHER}
PAIR = ["openalex_id", "source_id", "openalex_name", "target_name", "openalex_affiliation", "target_affiliation",
        "s", "t"]


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


def year_sim(a: int | None, b: int | None, dmax: int = 10) -> float:
    """sim_num_abs of slide 68."""
    return float("nan") if a is None or b is None else max(0.0, 1 - abs(a - b) / dmax)


PAIR_FEATURES = ["name_jaro_winkler", "name_levenshtein", "name_token_jaccard", "name_variant_jaro_winkler",
                 "shared_titles", "title_overlap", *OTHER]  # the values of pair_features(), in its order


def pair_features(a: Person, b: Person) -> tuple:
    """PAIR_FEATURES of two records. A record without a name is similar to no name."""
    shared_titles, tiny_titles = len(a.titles & b.titles), min(len(a.titles), len(b.titles))
    named = bool(a.main and b.main)
    papers = (a.papers, b.papers)
    return (JaroWinkler.normalized_similarity(a.main, b.main) if named else 0.0,
            Levenshtein.normalized_similarity(a.main, b.main) if named else 0.0,
            jaccard(a.tokens, b.tokens),
            max((JaroWinkler.normalized_similarity(x, y) for x, y in itertools.product(a.names, b.names)), default=0.0),
            shared_titles, shared_titles / tiny_titles if tiny_titles else 0.0,
            year_sim(a.first, b.first), year_sim(a.last, b.last),
            min(papers) / max(papers) if all(papers) else float("nan"),
            len(a.affiliation & b.affiliation) / min(len(a.affiliation), len(b.affiliation))
            if a.affiliation and b.affiliation else float("nan"))


NGRAM = 3  # character trigrams of each word, padded with NGRAM - 1 '#' at both ends (slide 55)
EXTENDED_JACCARD_THETA = 0.85  # slide 61: two words count as shared from this Jaro on ("christen", "christian": 0.88)
CHUNK = 200_000  # pairs per step of the TF-IDF cosine (memory)


@lru_cache(maxsize=300_000)
def ngrams(name: str, n: int = NGRAM) -> frozenset:
    pad = "#" * (n - 1)
    return frozenset(w[i:i + n] for w in (pad + t + pad for t in name.split()) for i in range(len(w) - n + 1))


@lru_cache(maxsize=300_000)
def sounds(name: str) -> tuple[frozenset, frozenset]:
    """The Soundex and Kölner Phonetik codes of the words of a name."""
    words = name.split()
    return phonetic.codes(words, phonetic.soundex), phonetic.codes(words, phonetic.koelner)


def jaccards(a: list[frozenset], b: list[frozenset]) -> np.ndarray:
    """Jaccard of every pair of sets (0 if both are empty)."""
    return np.fromiter((len(x & y) / len(x | y) if x or y else 0.0 for x, y in zip(a, b)), float, len(a))


def per_name(names_a: list[str], names_b: list[str], scorer) -> np.ndarray:
    """A rapidfuzz similarity of every pair of names at once, 0 if one of them is empty."""
    sim = cpdist(names_a, names_b, scorer=scorer, workers=-1).astype(float)
    return np.where([bool(x and y) for x, y in zip(names_a, names_b)], sim, 0.0)


def token_matches(names_a: list[str], names_b: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """Monge-Elkan and extended Jaccard of every pair of names, from the Jaro of every pair of their words."""
    pair, word, x, y = [], [], [], []
    for i, (a, b) in enumerate(zip(names_a, names_b)):
        tb = b.split()
        for j, w in enumerate(a.split()):
            for v in tb:
                pair.append(i)
                word.append(j)
                x.append(w)
                y.append(v)
    words = pd.DataFrame({"pair": pair, "word": word,
                          "sim": cpdist(x, y, scorer=Jaro.normalized_similarity, workers=-1) if x else []})
    best = words.groupby(["pair", "word"]).sim.max()
    monge_elkan = best.groupby(level="pair").mean().reindex(range(len(names_a)), fill_value=0.0).to_numpy()
    similar = (words.sim >= EXTENDED_JACCARD_THETA).groupby(words.pair).sum()
    shared = similar.reindex(range(len(names_a)), fill_value=0).to_numpy()
    sizes = np.array([(len(set(a.split())), len(set(b.split()))) for a, b in zip(names_a, names_b)]).reshape(-1, 2)
    shared = np.minimum(shared, sizes.min(axis=1))  # a word is shared once, so the similarity stays at most 1
    union = sizes.sum(axis=1) - shared
    return monge_elkan, np.divide(shared, union, out=np.zeros(len(names_a)), where=union > 0)


def tfidf_cosine(docs_a: list[str], docs_b: list[str], s: np.ndarray, t: np.ndarray, **vectorizer) -> np.ndarray:
    """Cosine of the TF-IDF vectors (slide 57) of documents docs_a[s] and docs_b[t] of every pair; the IDF counts the
    documents of both lists. An empty document is similar to nothing."""
    from sklearn.feature_extraction.text import TfidfVectorizer

    try:
        matrix = TfidfVectorizer(dtype=np.float32, **vectorizer).fit_transform([*docs_a, *docs_b])
    except ValueError:  # no word in any document
        return np.zeros(len(s))
    a, b = matrix[:len(docs_a)], matrix[len(docs_a):]
    out = np.empty(len(s))
    for i in range(0, len(s), CHUNK):
        out[i:i + CHUNK] = np.asarray(a[s[i:i + CHUNK]].multiply(b[t[i:i + CHUNK]]).sum(axis=1)).ravel()
    return out


def lecture_metrics(seed: list[Person], target: list[Person], table: pd.DataFrame, seconds: dict) -> dict:
    """The metrics of slides 49 to 64 that pair_features() does not compute, for all pairs at once; seconds: how long
    each group took."""
    s, t = table.s.to_numpy(), table.t.to_numpy()
    names_a, names_b = [seed[i].main for i in s], [target[i].main for i in t]
    out, clock = {}, time.time()

    def took(group: str) -> None:
        nonlocal clock
        seconds[group] = round(time.time() - clock, 1)
        clock = time.time()

    out["name_jaro"] = per_name(names_a, names_b, Jaro.normalized_similarity)
    took("jaro")
    out["name_ngram_jaccard"] = jaccards([ngrams(n) for n in names_a], [ngrams(n) for n in names_b])
    took("ngram_jaccard")
    out["name_monge_elkan"], out["name_extended_jaccard"] = token_matches(names_a, names_b)
    took("monge_elkan_extended_jaccard")
    a, b = [sounds(n) for n in names_a], [sounds(n) for n in names_b]
    out["name_soundex"] = jaccards([x[0] for x in a], [x[0] for x in b])
    out["name_koelner_phonetik"] = jaccards([x[1] for x in a], [x[1] for x in b])
    took("phonetic")
    out["name_tfidf_cosine"] = tfidf_cosine([p.main for p in seed], [p.main for p in target], s, t,
                                            analyzer=str.split)
    took("name_tfidf")
    out["title_tfidf_cosine"] = tfidf_cosine([p.title_words for p in seed], [p.title_words for p in target], s, t,
                                             stop_words="english", min_df=2, sublinear_tf=True,
                                             token_pattern=r"(?u)\b[a-z][a-z0-9]+\b")
    took("title_tfidf")
    return out


def ranked(table: pd.DataFrame, side: str, column: str) -> tuple[pd.Series, pd.Series]:
    """(this pair is the unique best of its record, its lead over the next best or its gap to the best)."""
    order = table.sort_values([side, column], ascending=[True, False], kind="stable")
    second = order.groupby(side)[column].nth(1)
    second = pd.Series(second.to_numpy(), index=order.loc[second.index, side].to_numpy())
    top = table.groupby(side)[column].transform("max")
    runner_up = table[side].map(second).fillna(0)
    best = (table[column] == top) & (table[column] > runner_up) & (table[column] > 0)
    return best, (table[column] - runner_up).where(best, table[column] - top)


def features(seed: list[Person], target: list[Person], table: pd.DataFrame, seconds: dict | None = None
             ) -> pd.DataFrame:
    """The table of positions s, t with one column per metric. mutual_best: a namesake shares fewer works than the
    person, so the person is the best partner of each other; it depends on the candidates, which is why it is
    computed on all. seconds: filled with how long each group of metrics took."""
    seconds = {} if seconds is None else seconds
    clock = time.time()
    rows = [pair_features(seed[s], target[t]) for s, t in zip(table.s, table.t)]
    table = pd.concat([table, pd.DataFrame(rows, columns=PAIR_FEATURES, index=table.index)], axis=1)
    seconds["pair_features"] = round(time.time() - clock, 1)
    for name, values in lecture_metrics(seed, target, table, seconds).items():
        table[name] = values
    table["shared_capped"] = table.shared_titles.clip(upper=20) / 20
    table["best_seed"], table["margin_seed"] = ranked(table, "s", "shared_titles")
    table["best_target"], table["margin_target"] = ranked(table, "t", "shared_titles")
    table["mutual_best"] = table.best_seed & table.best_target
    return table


def similarities(seed: list[Person], target: list[Person], candidate_path: Path, seconds: dict | None = None
                 ) -> pd.DataFrame:
    """The similarity table of one target: PAIR, then every metric. seconds: as in features()."""
    table = candidates(seed, target, candidate_path)
    if table.empty:
        raise NotEnoughData("No candidate pairs.")
    table = features(seed, target, table, seconds)
    a, b = [seed[s] for s in table.s], [target[t] for t in table.t]
    table["openalex_id"], table["source_id"] = [p.id for p in a], [p.id for p in b]
    table["openalex_name"], table["target_name"] = [p.name for p in a], [p.name for p in b]
    table["openalex_affiliation"] = [p.affiliation_text for p in a]
    table["target_affiliation"] = [p.affiliation_text for p in b]
    return table[PAIR + FEATURE_SETS["all"]]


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
        table = pd.DataFrame(columns=PAIR + FEATURE_SETS["all"])
        if paths is None:
            summary[source] = {"skipped": f"no {source} version"}
        else:
            target = people(paths[0], stop, tokens_, vocabulary)
            say(f"{source}: {len(target):,} records")
            try:
                seconds = {}
                table = similarities(seed, target, paths[1], seconds)
                summary[source] = {"seed_records": len(seed), "target_records": len(target), "candidates": len(table),
                                   "metric_seconds": seconds}
                say(f"{source}: {len(table):,} candidate pairs; seconds per group of metrics: {seconds}")
            except NotEnoughData as e:
                say(f"{source}: skipped: {e}")
                summary[source] = {"skipped": str(e)}
        table.to_parquet(out_dir / file(source), index=False)
    (out_dir / "similarity_metrics.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
