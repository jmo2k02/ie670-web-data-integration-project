"""The records of identity resolution as matching compares them: Person, one per line of a unified file, and the
candidate pairs of blocking as positions in the lists of seed authors and target records.

Person holds no ORCID iD and no DOI: the iD is only the label (gold_standard), and DOIs are never used (course rule),
so works are compared by their titles only.
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import blocking
from wdi.overlap import normalize, tokens
from wdi.schema import read

TARGETS = ("dblp", "orcid")
MAX_NAMES = 25  # some OpenAlex records merge several people and list dozens of name variants


@dataclass(slots=True)
class Person:
    id: str
    name: str
    names: list[str]
    tokens: frozenset
    titles: frozenset  # hashes of the normalized titles (blocking.title_keys)
    first: int | None
    last: int | None
    papers: int | None
    affiliation: frozenset
    affiliation_text: str | None


def person(r: dict, stop: set, min_title_tokens: int, vocabulary: set | None = None) -> Person:
    names = list(dict.fromkeys(n for n in map(normalize, [r["name"], *(r["name_variants"] or [])][:MAX_NAMES]) if n))
    titles = blocking.title_keys(r["works"], min_title_tokens, vocabulary)
    return Person(r["source_id"], r["name"] or "", names, frozenset(t for n in names for t in n.split()),
                  frozenset(map(hash, titles)), r.get("first_publication_year"), r.get("last_publication_year"),
                  r.get("paper_count"), frozenset(tokens(r.get("current_affiliation"), stop)),
                  r.get("current_affiliation"))


def people(path: Path, stop: set, min_title_tokens: int, vocabulary: set | None = None) -> list[Person]:
    return [person(r, stop, min_title_tokens, vocabulary) for r in read(path)]


def seed_titles(path: Path, min_title_tokens: int) -> set[str]:
    """Every title key of the seed: target titles outside it can never be shared and are not kept."""
    return {t for r in read(path) for t in blocking.title_keys(r["works"], min_title_tokens)}


class NotEnoughData(ValueError):
    """The inputs allow no matching or no evaluation of a target, e.g. too few labelled pairs."""


def candidates(seed: list[Person], target: list[Person], path: Path) -> pd.DataFrame:
    """The candidate pairs of blocking (in its order) as positions: columns s (seed) and t (target)."""
    pairs = blocking.candidate_pairs(path)
    s_of = {p.id: i for i, p in enumerate(seed)}
    t_of = {p.id: i for i, p in enumerate(target)}
    table = pd.DataFrame({"s": pairs.id1.map(s_of), "t": pairs.id2.map(t_of)})
    if table.isna().any().any():
        raise NotEnoughData(f"{int(table.isna().any(axis=1).sum())} candidate pairs name records the inputs do not "
                            "have: blocking read other input versions")
    return table.astype(np.int64)
