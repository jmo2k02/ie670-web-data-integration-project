"""The result of the overlap job: data/overlap/<left>__<right>.json (see wdi.overlap).

Three measurements of how many researchers of the left data set are also in the right one:

    confirmed_by_orcid    the ORCID iD occurs in both data sets
    confirmed_by_doi      the record has a DOI partner with at least min_shared_dois shared DOIs
    name_matching         exact name match, checked against the ORCID iDs (precision, estimated overlap)

The docstrings under the fields are their descriptions (also in OverlapResult.model_json_schema()).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True, extra="forbid")


class DatasetSummary(_Model):
    """One of the two unified data sets."""

    file: str
    """File name, e.g. "dblp.jsonl"."""
    records: int
    """Number of records."""
    with_orcid: int
    """Number of distinct ORCID iDs."""


class OrcidCheck(_Model):
    """Matches checked with the ORCID iDs of both records (the iD is never used for matching itself)."""

    correct: int = 0
    """Both records have an ORCID iD and they are equal."""
    wrong: int = 0
    """Both records have an ORCID iD and they differ."""
    unverified: int = 0
    """At least one of the two records has no ORCID iD."""


class NameStatus(_Model):
    """How the left records fared in name matching; together they add up to the left records."""

    name_unique: int = 0
    """Exactly one right record has the normalised name (or a name variant): a match."""
    name_affiliation: int = 0
    """Several right records have the name, the current affiliation picks one: a match."""
    ambiguous: int = 0
    """Several right records have the name and the affiliation picks none: no match."""
    none: int = 0
    """No right record has the name: no match."""


class NameMatching(_Model):
    """Name matching with the ORCID iD removed."""

    status: NameStatus
    """Left records per outcome."""
    matches: int
    """name_unique + name_affiliation."""
    orcid_check: OrcidCheck
    """The matches checked with the ORCID iDs."""
    precision: float | None
    """correct / (correct + wrong), rounded to 3 places; null without a checked match."""


class DoiStatus(_Model):
    """How the left records fared in DOI matching; together they add up to the left records."""

    doi_partner: int = 0
    """A DOI partner with at least min_shared_dois shared DOIs: confirmed by DOI."""
    below_min: int = 0
    """The right record with the most shared DOIs has fewer than min_shared_dois."""
    tied: int = 0
    """At least min_shared_dois shared DOIs, but two or more right records have the same, highest number."""
    not_mutual: int = 0
    """The right record with the most shared DOIs shares more (or as many) with another left record."""
    none: int = 0
    """No right record shares a DOI with the record."""
    no_dois: int = 0
    """The record has no works with a DOI (for OpenAlex also: works not fetched)."""


class DoiMatching(_Model):
    """DOI matching: the DOI partner of a record is the one right record with the most shared DOIs, which in
    turn shares the most with this record (mutual)."""

    min_shared_dois: int
    """Shared DOIs a DOI partner needs at least (overlap.min_shared_dois in config.yaml)."""
    status: DoiStatus
    """Left records per outcome."""
    orcid_check: OrcidCheck
    """The DOI partners checked with the ORCID iDs."""
    precision: float | None
    """correct / (correct + wrong), rounded to 3 places; null without a checked DOI partner."""


class RecordSummary(_Model):
    """The fields of a record shown in a sample pair."""

    source_id: str
    name: str
    orcid: str | None
    current_affiliation: str | None
    paper_count: int | None


class NamePair(_Model):
    """A name match, for manual inspection."""

    status: Literal["name_unique", "name_affiliation"]
    """How the match was found."""
    left: RecordSummary
    right: RecordSummary


class DoiPair(_Model):
    """A left record and its DOI partner, for manual inspection."""

    shared_dois: int
    """Number of DOIs in the works of both records."""
    left: RecordSummary
    right: RecordSummary


class OverlapResult(_Model):
    """Overlap between a left and a right unified data set (default: DBLP and OpenAlex)."""

    left: DatasetSummary
    right: DatasetSummary
    confirmed_by_orcid: int
    """Researchers whose ORCID iD occurs in both data sets."""
    confirmed_by_doi: int
    """Left records confirmed by DOI (= doi_matching.status.doi_partner)."""
    name_matching: NameMatching
    doi_matching: DoiMatching
    estimated_overlap: int | None
    """confirmed_by_orcid + unverified name matches x name precision, rounded; null without a name precision."""
    sample_wrong: list[NamePair]
    """Random wrong name matches, at most overlap.sample_size."""
    sample_correct: list[NamePair]
    """Random correct name matches, at most overlap.sample_size."""
    sample_doi_wrong: list[DoiPair]
    """Random wrong DOI partners, at most overlap.sample_size."""
    sample_doi_correct: list[DoiPair]
    """Random correct DOI partners, at most overlap.sample_size."""
