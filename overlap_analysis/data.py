"""Stream large local exports, retaining only compact metadata and sampled works."""

import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import ijson

from .normalization import normalize_doi, normalize_orcid, normalize_title


@dataclass(frozen=True)
class Pair:
    openalex_id: str
    openalex_name: str
    openalex_aliases: tuple[str, ...]
    orcid: str
    orcid_name: str
    orcid_aliases: tuple[str, ...]
    orcid_work_entries: int
    observed_orcid_count: int


@dataclass
class Population:
    pairs: list[Pair]
    orcid_names: dict[str, tuple[str, ...]]
    statistics: dict[str, int]


@dataclass(frozen=True)
class OrcidWorks:
    orcid: str
    name: str
    aliases: tuple[str, ...]
    work_entries: int
    dois: frozenset[str]
    titles: frozenset[str]
    duplicate_doi_entries: int
    missing_doi_entries: int
    invalid_doi_entries: int
    valid_title_entries: int = 0
    blank_title_entries: int = 0
    doi_titles: dict[str, frozenset[str]] = field(default_factory=dict)


def iter_records(path: Path) -> Iterator[dict]:
    """Require one complete JSON array; ijson rejects malformed/trailing input."""
    with path.open("rb") as stream:
        prefix = stream.read(4096).lstrip()
        if not prefix.startswith(b"["):
            raise ValueError(f"Expected a JSON array in {path.name}")
        stream.seek(0)
        for record in ijson.items(stream, "item"):
            if not isinstance(record, dict):
                raise ValueError(f"Expected object records in {path.name}")
            yield record


def _names(record: dict, primary: str, alternatives: str) -> tuple[str, ...]:
    values = [record.get(primary), *(record.get(alternatives) or [])]
    return tuple(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))


def load_population(openalex_path: Path, orcid_path: Path) -> Population:
    authors: dict[str, list[dict]] = defaultdict(list)
    stats: Counter = Counter()
    for record in iter_records(openalex_path):
        stats["openalex_records"] += 1
        author_id = record.get("id", "").rstrip("/").rsplit("/", 1)[-1]
        orcid = normalize_orcid(record.get("orcid"))
        if not re.fullmatch(r"A\d+", author_id):
            stats["openalex_invalid_author_ids"] += 1
            continue
        if not orcid:
            stats["openalex_missing_or_invalid_orcid"] += 1
            continue
        authors[orcid].append({
            "id": author_id,
            "name": record.get("display_name") or "",
            "names": _names(record, "display_name", "display_name_alternatives"),
            "observed": len(record.get("observed_orcids") or []),
        })

    profiles: dict[str, dict] = {}
    profile_counts: Counter = Counter()
    for record in iter_records(orcid_path):
        stats["orcid_records"] += 1
        orcid = normalize_orcid(record.get("orcid"))
        if not orcid:
            stats["orcid_missing_or_invalid_ids"] += 1
            continue
        profile_counts[orcid] += 1
        profiles[orcid] = {
            "name": record.get("name") or "",
            "names": _names(record, "name", "name_variants"),
            "works": len(record.get("works") or []),
        }

    shared = authors.keys() & profiles.keys()
    stats["openalex_unique_primary_orcids"] = len(authors)
    stats["orcid_unique_ids"] = len(profiles)
    stats["shared_primary_orcid_ids"] = len(shared)
    stats["openalex_duplicate_orcid_groups"] = sum(len(v) > 1 for v in authors.values())
    stats["orcid_duplicate_id_groups"] = sum(n > 1 for n in profile_counts.values())
    pairs = []
    for orcid in sorted(shared):
        if len(authors[orcid]) != 1 or profile_counts[orcid] != 1:
            stats["excluded_ambiguous_shared_ids"] += 1
            continue
        author, profile = authors[orcid][0], profiles[orcid]
        pairs.append(Pair(
            author["id"], author["name"], author["names"], orcid,
            profile["name"], profile["names"], profile["works"], author["observed"],
        ))
    stats["eligible_unique_pairs"] = len(pairs)
    stats["eligible_pairs_without_orcid_works"] = sum(p.orcid_work_entries == 0 for p in pairs)
    return Population(pairs, {k: v["names"] for k, v in profiles.items()}, dict(stats))


def sample_pairs(population: Population, size: int, seed: int) -> list[Pair]:
    if not 1 <= size <= len(population.pairs):
        raise ValueError(f"Sample size must be between 1 and {len(population.pairs)} eligible pairs")
    ordered = sorted(population.pairs, key=lambda p: (p.orcid, p.openalex_id))
    return random.Random(seed).sample(ordered, size)


def load_selected_profiles(path: Path, selected_ids: set[str]) -> dict[str, OrcidWorks]:
    result = {}
    for record in iter_records(path):
        orcid = normalize_orcid(record.get("orcid"))
        if orcid not in selected_ids:
            continue
        if orcid in result:
            raise ValueError("Selected ORCID IDs must refer to unique profile records")
        works = record.get("works") or []
        dois, titles = set(), set()
        doi_titles = defaultdict(set)
        valid_titles = blank_titles = 0
        duplicates = missing = invalid = 0
        for work in works:
            raw = work.get("doi")
            doi = normalize_doi(raw)
            if not raw or (isinstance(raw, str) and not raw.strip()):
                missing += 1
            elif not doi:
                invalid += 1
            if doi:
                duplicates += doi in dois
                dois.add(doi)
            title = normalize_title(work.get("title"))
            raw_title = work.get("title")
            blank_titles += raw_title is None or (isinstance(raw_title, str) and not raw_title.strip())
            if title:
                valid_titles += 1
                titles.add(title)
                if doi:
                    doi_titles[doi].add(title)
        result[orcid] = OrcidWorks(
            orcid, record.get("name") or "", _names(record, "name", "name_variants"),
            len(works), frozenset(dois), frozenset(titles), duplicates, missing, invalid,
            valid_titles, blank_titles,
            {doi: frozenset(values) for doi, values in doi_titles.items()},
        )
    if result.keys() != selected_ids:
        raise ValueError("Some sampled ORCID profiles are missing from the input")
    return result


def build_doi_index(path: Path, target_dois: set[str]) -> dict[str, set[str]]:
    """Index only pilot DOIs; never build a many-million-entry full DOI index."""
    result: dict[str, set[str]] = defaultdict(set)
    if not target_dois:
        return {}
    for record in iter_records(path):
        orcid = normalize_orcid(record.get("orcid"))
        if not orcid:
            continue
        for work in record.get("works") or []:
            doi = normalize_doi(work.get("doi"))
            if doi in target_dois:
                result[doi].add(orcid)
    return dict(result)
