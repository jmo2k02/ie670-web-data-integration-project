"""Probing (WDI05, slide 34): the labelling pool, the candidate pairs to be labelled, from which every gold standard and
the test set are drawn.

A pair is eligible if both of its records have a checksum-valid ORCID iD and both people are in the same split of
blocking (blocking.split_for), so a person is never in two splits. Its iD label (1 the same iD, 0 different iDs) is
an internal column: it picks the random matches and non-matches and is never shown to the labeller, who judges the
pair from the records (CONTEXT.md: label).

The random part, per target: random_test pairs of the test people and random_train_validation pairs of the train and
validation people, [matches, non-matches] by iD label (slide 34: 20 % random matches, 30 % random non-matches of the
gold standard). A pair is drawn by the SHA-1 of the seed and its pair_id, not by its position, so the same eligible
pair is drawn whatever else changes, and its labels carry over to later versions of the pool.

Every pair of the pool carries what the labeller reads: per record its main name and name variants, affiliation, first
and last publication year, paper count, up to display_titles work titles with the shared ones marked, and its profile
links. No ORCID iD as a value and no DOIs.

Outputs: <target>_labelling_pool.jsonl (one line per pair) and probing.json (per target the eligible pairs and the
pool, or why it was skipped).

The ORCID iD is read here (the eligible pairs, the iD labels and the splits) and by blocking and gold_standard, never
by a similarity metric. This stage picks pairs to label and makes no correspondences.
"""

import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import blocking
from wdi.identity_resolution.records import MAX_NAMES, TARGETS, NotEnoughData, year
from wdi.schema import read

GROUPS = {"test": ("test",), "train_validation": ("train", "validation")}
HIDDEN = re.compile(r"\[?\b\d{4}-\d{4}-\d{4}-\d{3}[\dXx]\b\]?|\b10\.\d{4,9}/\S+")  # an ORCID iD or a DOI in a text
LINKS = {"openalex": "https://openalex.org/{}", "dblp": "https://dblp.org/pid/{}", "orcid": "https://orcid.org/{}"}


def file(target: str) -> str:
    return f"{target}_labelling_pool.jsonl"


OUTPUTS = (*(file(t) for t in TARGETS), "probing.json")


def identities(path: Path) -> pd.DataFrame:
    """id and checked iD (None without one) of every record of a unified file, by position."""
    return pd.DataFrame([(r["source_id"], blocking.checked_orcid(r["orcid"])) for r in read(path)],
                        columns=["id", "orcid"], dtype=object)


def pair_ids(source: str, table: pd.DataFrame) -> pd.Series:
    """source|target id|OpenAlex id, as gold_standard and decide_matches name a pair."""
    return source + "|" + table.source_id + "|" + table.openalex_id


def eligible(seed: pd.DataFrame, target: pd.DataFrame, candidates: Path, source: str, split_seed: str) -> pd.DataFrame:
    """The candidate pairs (blocking's file) whose records both have an iD, with both people in one split: pair_id,
    openalex_id, source_id, s and t (record positions), id_label (1 the same iD, 0 different iDs) and split."""
    pairs = blocking.candidate_pairs(candidates)
    s_of = {i: s for s, i in enumerate(seed.id)}  # as records.candidates: an id twice in a file is its last line
    t_of = {i: t for t, i in enumerate(target.id)}
    table = pd.DataFrame({"openalex_id": pairs.id1, "source_id": pairs.id2, "s": pairs.id1.map(s_of),
                          "t": pairs.id2.map(t_of)})
    if table[["s", "t"]].isna().any().any():
        raise NotEnoughData("The candidate pairs name records the inputs do not have: blocking read other input "
                            "versions")
    table = table.astype({"s": np.int64, "t": np.int64})
    a, b = seed.orcid.to_numpy()[table.s], target.orcid.to_numpy()[table.t]
    known = pd.notna(a) & pd.notna(b)
    table, a, b = table[known], a[known], b[known]
    split_of = {o: blocking.split_for(o, split_seed) for o in {*a, *b}}
    split = np.array([split_of[o] for o in a], dtype=object)
    same = split == np.array([split_of[o] for o in b], dtype=object)
    table = table.assign(id_label=(a == b).astype(int), split=split)[same]
    return table.assign(pair_id=pair_ids(source, table)).reset_index(drop=True)


def draw(table: pd.DataFrame, n: int, seed: int) -> pd.DataFrame:
    """The n pairs with the smallest SHA-1 of seed and pair_id: random, and the same pairs in every version that has
    them."""
    key = [hashlib.sha1(f"{seed}|{p}".encode()).hexdigest() for p in table.pair_id]
    return table.assign(key=key).sort_values("key").head(n).drop(columns="key")


def random_part(table: pd.DataFrame, c: dict) -> pd.DataFrame:
    """The random pairs of the eligible pairs of one target, per group of splits [matches, non-matches]."""
    parts = []
    for group, splits in GROUPS.items():
        pairs = table[table.split.isin(splits)]
        for label, n in zip((1, 0), c[f"random_{group}"]):
            picked = draw(pairs[pairs.id_label == label], n, c["seed"])
            parts.append(picked.assign(reason=f"random {'match' if label else 'non-match'}"))
    return pd.concat(parts).assign(part="random", strategy=None, probes=[[]] * sum(map(len, parts)))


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


def pool_rows(source: str, pool: pd.DataFrame, openalex: Path, target: Path, c: dict):
    """The lines of the labelling pool of one target, with the display fields of both records."""
    seed, other = records_at(openalex, set(pool.s)), records_at(target, set(pool.t))
    for p in pool.itertuples():
        a, b = seed[p.s], other[p.t]
        yield {"pair_id": p.pair_id, "source": source, "openalex_id": p.openalex_id, "source_id": p.source_id,
               "split": p.split, "id_label": int(p.id_label), "part": p.part, "strategy": p.strategy,
               "probes": list(p.probes), "reason": p.reason, "openalex": shown(a, b, c), "target": shown(b, a, c)}


def summary_of(table: pd.DataFrame, pool: pd.DataFrame) -> dict:
    count = lambda f: {s: {"matches": int((g.id_label == 1).sum()), "non_matches": int((g.id_label == 0).sum())}
                       for s, g in f.groupby("split")}
    return {"eligible_pairs": len(table), "eligible": count(table), "pool": len(pool),
            "pool_parts": {f"{part}.{split}": n for (part, split), n in pool.groupby(["part", "split"]).size().items()},
            "pool_labels": count(pool)}


def run(openalex: Path, targets: dict[str, tuple[Path, Path] | None], out_dir: Path, c: dict, split_seed: str,
        say=lambda m: None) -> dict:
    """The labelling pool of every target ({'dblp': (records, candidate pairs), 'orcid': ... or None}) with the
    OpenAlex seed. Writes OUTPUTS into out_dir (an empty file for a skipped target); probing.json and the result: per
    target its eligible pairs and pool, or why it was skipped."""
    seed = identities(openalex)
    summary = {}
    for source, paths in targets.items():
        with open(out_dir / file(source), "w", encoding="utf-8") as out:
            if paths is None:
                summary[source] = {"skipped": f"no {source} version"}
                continue
            try:
                table = eligible(seed, identities(paths[0]), paths[1], source, split_seed)
                if table.empty:
                    raise NotEnoughData("No candidate pair has an iD on both records in one split.")
            except NotEnoughData as e:
                say(f"{source}: skipped: {e}")
                summary[source] = {"skipped": str(e)}
                continue
            pool = random_part(table, c)
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in pool_rows(source, pool, openalex,
                                                                                       paths[0], c))
            summary[source] = summary_of(table, pool)
            say(f"{source}: {len(table):,} eligible pairs, {len(pool)} in the pool")
    (out_dir / "probing.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
