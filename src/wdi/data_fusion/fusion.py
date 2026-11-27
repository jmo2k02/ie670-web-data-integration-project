import re
import unicodedata
from pathlib import Path

import pandas as pd
from PyDI.fusion import (
    DataFusionStrategy,
    DataFusionEngine,
    longest_string,
    union,
    prefer_higher_trust,
    favour_sources,
    maximum,
)

from wdi.core.schema import read

FUSED_AUTHORS = "fused_authors.jsonl"
DEBUG_FILE = "fusion_debug.jsonl"
OUTPUTS = (FUSED_AUTHORS,)

# The column order of fused_authors.jsonl: the id, the attributes of the integrated schema, then the provenance
COLUMN_ORDER = [
    "openalex_id",
    "name",
    "name_variants",
    "orcid",
    "current_affiliation",
    "country",
    "homepage",
    "citation_count",
    "h_index",
    "paper_count",
    "first_publication_year",
    "last_publication_year",
    "works",
    "_fusion_sources",
    "_fusion_source_datasets",
    "_fusion_confidence",
]

SOURCES_BY_PRIORITY = ["dblp", "orcid", "openalex"]
TRUSTED_SOURCES = ["orcid", "dblp"]

# Trust per dataset, used by prefer_higher_trust (higher means more trusted)
TRUST_SCORES = {"openalex": 3, "orcid": 2, "dblp": 1}

# Plausible publication years. OpenAlex has authors with the years 10000, 3020 or 1812, which minimum and maximum
# would pick. Next year is still plausible: journals date their volumes ahead.
FIRST_VALID_YEAR = 1900
DEFAULT_LAST_VALID_YEAR = 2027


def convert_works_to_tuple(works):
    if not isinstance(works, list):
        return None

    works_as_tuples = []

    for work in works:
        work_tuple = (
            work.get("title"),
            work.get("doi"),
            work.get("year"),
            work.get("venue"),
        )
        works_as_tuples.append(work_tuple)

    return works_as_tuples


def normalize_fusion_title(title: str | None) -> str:
    """Normalize a work title for fusion deduplication (NFKD + casefold + ASCII alphanumeric regex).

    Intentionally distinct from `wdi.identity_resolution.blocking.normalize_blocking_title`, which uses
    NFKC + `html.unescape` + Unicode `isalnum`. Fusion preserves the exact NFKD/ASCII-regex behavior
    (without HTML unescaping) used to deduplicate `(normalized_title, year)` keys across fused works.
    """
    if title is None:
        return ""

    title = unicodedata.normalize("NFKD", title)
    title = title.casefold()
    title = re.sub(r"[^a-z0-9]+", " ", title)
    title = title.strip()

    return title


def choose_longer_text(current_text, new_text):
    if current_text is None:
        return new_text

    if new_text is None:
        return current_text

    if len(new_text) > len(current_text):
        return new_text

    return current_text


def choose_earlier_year(current_year, new_year):
    if current_year is None:
        return new_year

    if new_year is None:
        return current_year

    if new_year < current_year:
        return new_year

    return current_year


def order_works_by_priority(values, sources, source_datasets):
    ordered_works = []

    for dataset_name in SOURCES_BY_PRIORITY:

        for position in range(len(values)):
            record_id = sources[position]
            works_of_record = values[position]

            if source_datasets[record_id] != dataset_name:
                continue

            for work in works_of_record:
                ordered_works.append((dataset_name, work))

    return ordered_works


def author_has_trusted_works(ordered_works):
    for dataset_name, work in ordered_works:
        if dataset_name in TRUSTED_SOURCES:
            return True

    return False


def work_is_confirmed(merged_work):
    for dataset_name in merged_work["seen_in_datasets"]:
        if dataset_name in TRUSTED_SOURCES:
            return True

    return False


def fuse_works(values, sources, source_datasets, **kwargs):
    # Order works in values by their sources (trust)
    ordered_works = order_works_by_priority(values, sources, source_datasets)

    merged_works = []
    seen_keys = {}

    for dataset_name, work in ordered_works:
        # grab work parameters of each work in the ordered_works-list
        title, doi, year, venue = work

        # create a doi-key if work has a doi
        doi_key = None
        if doi is not None:
            doi_key = doi

        # create a normalized title_year_key
        title_year_key = None
        normalized_title = normalize_fusion_title(title=title)
        if normalized_title:
            title_year_key = (normalized_title, year)

        matching_work = None

        # check if we already have a matching_work under this key. Check DOI first.
        if doi_key is not None and doi_key in seen_keys:
            matching_work = seen_keys[doi_key]

        elif title_year_key is not None and title_year_key in seen_keys:
            matching_work = seen_keys[title_year_key]

        # If no matching work has been found by our keys we'll create a new work item to append
        if matching_work is None:
            matching_work = {
                "title": title,
                "doi": doi,
                "year": year,
                "venue": venue,
                "seen_in_datasets": [],
            }
            merged_works.append(matching_work)

        # Check which attribute to choose. If two sources draw we leave the attribute of the source of higher priority.
        matching_work["title"] = choose_longer_text(matching_work["title"], title)
        matching_work["venue"] = choose_longer_text(matching_work["venue"], venue)
        matching_work["year"] = choose_earlier_year(matching_work["year"], year)

        # If no doi has been inserted for the work yet assert the current one (priority ordering also relevant here)
        if matching_work["doi"] is None:
            matching_work["doi"] = doi

        # Append the source-dataset name to the work-item so we can check in which dataset the work-item has appeared.
        if dataset_name not in matching_work["seen_in_datasets"]:
            matching_work["seen_in_datasets"].append(dataset_name)

        # Append our work-item to the key-registry if the keys for this workitem didn't exist yet.
        if doi_key is not None and doi_key not in seen_keys:
            seen_keys[doi_key] = matching_work
        if title_year_key is not None and title_year_key not in seen_keys:
            seen_keys[title_year_key] = matching_work

    # Now check if the work  a trusted source
    can_confirm_works = author_has_trusted_works(ordered_works)

    fused_works = []

    for merged_work in merged_works:
        # If work has no trusted source then drop it.
        if can_confirm_works and not work_is_confirmed(merged_work):
            continue

        # Else append it to the fused_works that will appear in the dataset.
        fused_work = {
            "title": merged_work["title"],
            "doi": merged_work["doi"],
            "year": merged_work["year"],
            "venue": merged_work["venue"],
        }
        fused_works.append(fused_work)

    confidence = 1.0
    metadata = {
        "rule": "fuse_works",
        "num_merged": len(merged_works),
        "num_output": len(fused_works),
        "confirmation_possible": can_confirm_works,
    }

    return fused_works, confidence, metadata


def valid_years(values, last_valid_year: int = DEFAULT_LAST_VALID_YEAR):
    """The years among values between FIRST_VALID_YEAR and last_valid_year, as whole numbers."""
    years = []
    for value in values:
        if value is None or pd.isna(value):
            continue
        year = int(value)
        if FIRST_VALID_YEAR <= year <= last_valid_year:
            years.append(year)
    return years


def earliest_valid_year(values, last_valid_year: int = DEFAULT_LAST_VALID_YEAR, **kwargs):
    """Conflict resolution for first_publication_year: the earliest plausible year of all sources."""
    years = valid_years(values, last_valid_year=last_valid_year)
    if len(years) == 0:
        return None, 0.0, {"rule": "earliest_valid_year", "reason": "no_valid_year"}
    return min(years), 1.0, {"rule": "earliest_valid_year", "ignored": len(values) - len(years)}


def latest_valid_year(values, last_valid_year: int = DEFAULT_LAST_VALID_YEAR, **kwargs):
    """Conflict resolution for last_publication_year: the latest plausible year of all sources."""
    years = valid_years(values, last_valid_year=last_valid_year)
    if len(years) == 0:
        return None, 0.0, {"rule": "latest_valid_year", "reason": "no_valid_year"}
    return max(years), 1.0, {"rule": "latest_valid_year", "ignored": len(values) - len(years)}


def favour_datasets(values, source_preferences, sources, source_datasets, **kwargs):
    names = [source_datasets[record_id] for record_id in sources]

    return favour_sources(
        values, source_preferences=source_preferences, sources=names, **kwargs
    )


def load_records(path):
    return pd.DataFrame(list(read(Path(path)))).convert_dtypes()


def prepare_records(path, dataset_name, trust_score, matched_ids=None):
    records = load_records(path)

    # Keep only the authors that have a match
    if matched_ids is not None:
        records = records[records["source_id"].isin(matched_ids)].copy()

    # PyDI checks every column before fusing and cannot handle dicts
    records["works"] = records["works"].map(convert_works_to_tuple)
    records["trust_score"] = trust_score
    records.attrs["dataset_name"] = dataset_name
    # prefer_higher_trust reads the trust from attrs, not from the column; without it every dataset has trust 1.0
    records.attrs["trust"] = trust_score

    return records


def prepare_correspondences(correspondences):
    #PyDI expects the two record ids of a correspondence in id1 and id2
    return correspondences.rename(columns={"openalex_id": "id1", "source_id": "id2"})


def build_strategy(last_valid_year: int = DEFAULT_LAST_VALID_YEAR):
    # All conflict resolution rules of the fusion, one per attribute
    strategy = DataFusionStrategy("author_fusion_strategy")
    strategy.add_attribute_fuser("name", longest_string)
    strategy.add_attribute_fuser("name_variants", union)
    strategy.add_attribute_fuser("current_affiliation", favour_datasets, source_preferences=["orcid", "dblp", "openalex"])
    strategy.add_attribute_fuser("orcid", favour_datasets, source_preferences=["orcid", "dblp", "openalex"])
    strategy.add_attribute_fuser("country", favour_datasets, source_preferences=["orcid", "dblp", "openalex"])
    strategy.add_attribute_fuser("works", fuse_works)
    strategy.add_attribute_fuser("first_publication_year", earliest_valid_year, last_valid_year=last_valid_year)
    strategy.add_attribute_fuser("last_publication_year", latest_valid_year, last_valid_year=last_valid_year)
    strategy.add_attribute_fuser("paper_count", maximum)
    return strategy


def openalex_id_of(record_ids, dataset_names):
    # Provenance: the OpenAlex author a fused record is built around
    for record_id, dataset_name in zip(record_ids, dataset_names):
        if dataset_name == "openalex":
            return str(record_id)
    return None


def add_openalex_id(fused):
    fused["openalex_id"] = [
        openalex_id_of(record_ids, dataset_names)
        for record_ids, dataset_names in zip(fused["_fusion_sources"], fused["_fusion_source_datasets"])
    ]
    return fused


def add_values_from_works(fused, last_valid_year: int = DEFAULT_LAST_VALID_YEAR):
    """first_publication_year, last_publication_year and paper_count from the fused works, so they describe exactly
    the works of the record: the earliest and latest plausible year of a work and the number of works. A researcher
    without fused works (or without a plausible year) keeps the value fused from the sources by build_strategy()."""
    if "works" not in fused.columns:
        return fused
    for column in ("first_publication_year", "last_publication_year", "paper_count"):
        if column not in fused.columns:
            fused[column] = None

    first_years = []
    last_years = []
    paper_counts = []
    for works, first_year, last_year, paper_count in zip(
        fused["works"], fused["first_publication_year"], fused["last_publication_year"], fused["paper_count"]
    ):
        if isinstance(works, list) and len(works) > 0:
            years = valid_years([work.get("year") for work in works], last_valid_year=last_valid_year)
            if len(years) > 0:
                first_year = min(years)
                last_year = max(years)
            paper_count = len(works)
        first_years.append(first_year)
        last_years.append(last_year)
        paper_counts.append(paper_count)

    fused["first_publication_year"] = first_years
    fused["last_publication_year"] = last_years
    fused["paper_count"] = paper_counts
    return fused


def count_works(fused):
    number_of_works = 0
    authors_without_works = 0

    for works in fused["works"]:
        if isinstance(works, list) and len(works) > 0:
            number_of_works += len(works)
        else:
            authors_without_works += 1

    return number_of_works, authors_without_works


def run(
    openalex_path,
    dblp_path,
    orcid_path,
    correspondences_path,
    out_dir,
    say=lambda message: None,
    *,
    last_valid_year: int = DEFAULT_LAST_VALID_YEAR,
    debug: bool = False,
):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    correspondences = prepare_correspondences(load_records(correspondences_path))

    # dev may have no ORCID version, then its matches cannot be fused
    if orcid_path is None:
        correspondences = correspondences[correspondences["source"] == "dblp"]

    dblp_ids = correspondences.loc[correspondences["source"] == "dblp", "id2"]
    orcid_ids = correspondences.loc[correspondences["source"] == "orcid", "id2"]

    datasets = [
        prepare_records(openalex_path, "openalex", TRUST_SCORES["openalex"]),
        prepare_records(dblp_path, "dblp", TRUST_SCORES["dblp"], dblp_ids),
    ]

    if orcid_path is not None:
        datasets.append(prepare_records(orcid_path, "orcid", TRUST_SCORES["orcid"], orcid_ids))

    say(f"Fusing {len(correspondences):,} correspondences")
    engine_kwargs = {"debug": True, "debug_file": str(out_dir / DEBUG_FILE)} if debug else {"debug": False}
    engine = DataFusionEngine(build_strategy(last_valid_year=last_valid_year), **engine_kwargs)
    fused = engine.run(
        datasets=datasets, correspondences=correspondences, id_column="source_id"
    )

    # The metadata column repeats every input value
    fused = fused.drop(columns=["_fusion_metadata"], errors="ignore")
    # Dropping the ids and scores we no longer need
    fused = fused.drop(columns=["source", "source_id", "trust_score", "_id"], errors="ignore")

    fused = add_values_from_works(fused, last_valid_year=last_valid_year)
    fused = add_openalex_id(fused)
    # Columns in COLUMN_ORDER first; a column that is not in the list comes last, so none is lost
    ordered = [column for column in COLUMN_ORDER if column in fused.columns]
    others = [column for column in fused.columns if column not in ordered]
    fused = fused[ordered + others]
    fused.to_json(
        out_dir / FUSED_AUTHORS, orient="records", lines=True, force_ascii=False
    )

    number_of_works, authors_without_works = count_works(fused)

    return {
        "authors": len(fused),
        "works": number_of_works,
        "works_per_author": round(number_of_works / len(fused), 1) if len(fused) else 0.0,
        "authors_without_works": authors_without_works,
    }
