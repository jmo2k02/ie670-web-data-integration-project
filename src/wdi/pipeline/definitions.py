"""What the Dagster UI loads: `dagster-webserver -m wdi.pipeline.definitions`."""

import dagster as dg

from wdi.pipeline.assets import REPORTS, SOURCES, STAGES
from wdi.pipeline.jobs import compare_job, promote_job, pull_job, refresh_job, register_job
from wdi.pipeline.stages import source_spec, stage_asset

DATASETS = {d.name: d for d in [*SOURCES, *STAGES]}

reports = dg.AssetSpec("comparison_reports", group_name=REPORTS, kinds={"markdown"},
                       description="Reports of the compare_versions job, one materialization per report.")

defs = dg.Definitions(
    assets=[*(source_spec(s) for s in SOURCES), *(stage_asset(s) for s in STAGES), reports],
    jobs=[
        dg.define_asset_job("run_pipeline", selection=dg.AssetSelection.assets(*(s.name for s in STAGES)),
                            description="Run all stages. Unchanged stages reuse their existing version."),
        *(refresh_job(s) for s in SOURCES if s.refresh),
        register_job({s.name: s for s in SOURCES}),
        promote_job(DATASETS),
        compare_job(DATASETS),
        pull_job(DATASETS),
    ],
)
