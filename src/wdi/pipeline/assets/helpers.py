"""Shared group constants, schemas, and lineage-validation helpers for pipeline asset stages."""

import dagster as dg

from wdi.pipeline.stages import StageRun, full_name

# the steps, in pipeline order (Dagster group names allow only letters, digits and _)
COLLECTION = "1_data_collection_and_profiling"
TRANSLATION = "2_integrated_schema_and_data_translation"
IDENTITY_RESOLUTION = "3_identity_resolution"
FUSION = "4_data_fusion"
REPORTS = "5_reports"

RECORDS = ["openalex_recent_unified", "dblp_unified", "orcid_unified"]

RECENT_WORKS_SCHEMA = dg.TableSchema(
    columns=[
        dg.TableColumn("author_id", "string", description="Short OpenAlex author ID; joins to the original export"),
        dg.TableColumn(
            "works",
            "array<object>",
            description="At most 50 works in the saved 10-year window; [] means successfully collected with none. Coauthors unknown.",
        ),
    ]
)

RECENT_UNIFIED_SCHEMA = dg.TableSchema(
    columns=[
        dg.TableColumn(name, kind, description=description)
        for name, kind, description in [
            ("source", "string", "Constant: openalex"),
            ("source_id", "string", "Short original author id"),
            ("name", "string", "display_name; collapsed whitespace"),
            ("name_variants", "array<string>", "display_name_alternatives; normalized by the existing converter"),
            ("orcid", "string|null", "orcid; bare identifier"),
            ("current_affiliation", "string|null", "First last_known_institutions[].display_name"),
            ("country", "string|null", "First institution country_code, uppercase"),
            ("homepage", "string|null", "Unknown in this source"),
            ("paper_count", "integer|null", "works_count (lifetime; not the recent-list length)"),
            ("first_publication_year", "integer|null", "Minimum nonzero counts_by_year year; lifetime"),
            ("last_publication_year", "integer|null", "Maximum nonzero counts_by_year year; lifetime"),
            ("citation_count", "integer|null", "cited_by_count; lifetime"),
            ("h_index", "integer|null", "summary_stats.h_index; lifetime"),
            (
                "works",
                "array<{title,doi,year,venue}>",
                "Recent works joined by author_id; publication_year → year and primary_location.source.display_name → venue",
            ),
        ]
    ]
)


def unified_metrics(profile: dict) -> dict:
    m = {
        "records": profile["records"],
        "works_total": profile["works_total"],
        "schema_problems": sum(profile["schema_problems"].values()),
    }
    m.update({f"fill_rate.{a}": v for a, v in profile["fill_rate_percent"].items()})
    return m


def same_inputs(run: StageRun, made: str, assets: list[str]) -> None:
    """Fail unless the version of made read the versions of assets that this run reads."""
    v = run.version(made)
    for asset in assets:
        a = run.version(asset)
        if a is not None and v.inputs.get(a.asset) != a.id:
            raise dg.Failure(f"{made} read another version of {a.asset} than {a.id}: select {made} in this run.")


def same_upstream(run: StageRun, asset: str, made: list[str]) -> None:
    """Fail unless the versions of made read the same version of asset (an input of theirs, not of this run)."""
    read = {m: run.version(m).inputs.get(full_name(asset, run.env)) for m in made}
    if len(set(read.values())) > 1:
        raise dg.Failure(f"{' and '.join(made)} read other versions of {asset} ({read}): select them in this run.")


def same_rows(run: StageRun) -> None:
    """Fail unless gold_standard and similarity_metrics read the same candidate pairs (the rows of the pair labels and
    of the similarity table) of the same records."""
    for asset in ("blocking", *RECORDS):
        same_upstream(run, asset, ["gold_standard", "similarity_metrics"])


def outputs_of(run: StageRun, asset: str, names) -> dict:
    return {name: run.input(asset, name) for name in names}


def per_target(result: dict, numbers) -> dict:
    """The metrics <target>.<name> of numbers(target result), <target>.skipped for a skipped target."""
    metrics = {}
    for target, r in result.items():
        metrics |= (
            {f"{target}.skipped": r["skipped"]}
            if "skipped" in r
            else {f"{target}.{k}": v for k, v in numbers(r).items()}
        )
    return metrics


def say(run: StageRun):
    return run.log.info if run.log else lambda m: None
