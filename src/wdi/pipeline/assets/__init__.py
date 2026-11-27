"""The datasets of this project, organized by pipeline step. To add one, see docs/adding-a-stage.md.

Every dataset belongs to one step of the integration process; the lineage in the UI draws each step as a box.
The stages run in two environments (DATASETS): prod/ on the sources below, dev/ on SAMPLES of them.
"""

from wdi.pipeline.assets.fusion import (
    FUSION_STAGES,
    cluster_size_inputs,
    cluster_sizes_stage,
    data_fusion_stage,
    decision_seed_id,
)
from wdi.pipeline.assets.helpers import (
    COLLECTION,
    FUSION,
    IDENTITY_RESOLUTION,
    RECENT_UNIFIED_SCHEMA,
    RECENT_WORKS_SCHEMA,
    RECORDS,
    REPORTS,
    TRANSLATION,
    outputs_of,
    per_target,
    same_inputs,
    same_rows,
    same_upstream,
    say,
    unified_metrics,
)
from wdi.pipeline.assets.identity_resolution import (
    IDENTITY_RESOLUTION_STAGES,
    blocking_stage,
    combine_scores_stage,
    decide_matches_stage,
    gold_standard_stage,
    matching_evaluation_stage,
    probing_stage,
    similarity_metrics_stage,
)
from wdi.pipeline.assets.reports import BASELINE, REFRESHED, REPORT_STAGES, overlap_stage, robustness_inputs, robustness_stage
from wdi.pipeline.assets.samples import (
    SAMPLES,
    sample_dblp_dump,
    sample_openalex_export,
    sample_openalex_recent_works,
    sample_openalex_works,
)
from wdi.pipeline.assets.sources import (
    CHUNK,
    ORCID_CHUNK,
    SOURCES,
    download_dblp,
    fetch_openalex_works,
    fetch_orcid_records,
    make_orcid_export,
)
from wdi.pipeline.assets.translation import (
    TRANSLATION_STAGES,
    dblp_unified,
    openalex_recent_unified,
    openalex_unified,
    orcid_unified,
)
from wdi.pipeline.stages import in_env

STAGES = [
    *TRANSLATION_STAGES,
    *IDENTITY_RESOLUTION_STAGES,
    *FUSION_STAGES,
    *REPORT_STAGES,
]

# every dataset of both lineages by full name: prod/<name> and dev/<name>
PROD = [*(in_env(s, "prod") for s in SOURCES), *(in_env(s, "prod") for s in STAGES)]
DEV = [*(in_env(s, "dev") for s in SAMPLES), *(in_env(s, "dev") for s in STAGES)]
DATASETS = {d.name: d for d in [*PROD, *DEV]}

__all__ = [
    "BASELINE",
    "CHUNK",
    "COLLECTION",
    "DATASETS",
    "DEV",
    "FUSION",
    "FUSION_STAGES",
    "IDENTITY_RESOLUTION",
    "IDENTITY_RESOLUTION_STAGES",
    "ORCID_CHUNK",
    "PROD",
    "RECENT_UNIFIED_SCHEMA",
    "RECENT_WORKS_SCHEMA",
    "RECORDS",
    "REFRESHED",
    "REPORTS",
    "REPORT_STAGES",
    "SAMPLES",
    "SOURCES",
    "STAGES",
    "TRANSLATION",
    "TRANSLATION_STAGES",
    "blocking_stage",
    "cluster_size_inputs",
    "cluster_sizes_stage",
    "combine_scores_stage",
    "data_fusion_stage",
    "dblp_unified",
    "decide_matches_stage",
    "decision_seed_id",
    "download_dblp",
    "fetch_openalex_works",
    "fetch_orcid_records",
    "gold_standard_stage",
    "make_orcid_export",
    "matching_evaluation_stage",
    "openalex_recent_unified",
    "openalex_unified",
    "orcid_unified",
    "outputs_of",
    "overlap_stage",
    "per_target",
    "probing_stage",
    "robustness_inputs",
    "robustness_stage",
    "same_inputs",
    "same_rows",
    "same_upstream",
    "sample_dblp_dump",
    "sample_openalex_export",
    "sample_openalex_recent_works",
    "sample_openalex_works",
    "say",
    "similarity_metrics_stage",
    "unified_metrics",
]
