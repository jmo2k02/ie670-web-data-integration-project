"""The two code locations of the UI, one per environment (dagster/workspace.yaml loads wdi.pipeline.prod and
wdi.pipeline.dev; Dagster allows one Definitions object per module).

  prod   the full data: sources, stages, refresh and register jobs
  dev    the same stages on samples of the official prod data (docs/pipeline-design.md, decision 11)

Each has its own lineage (with the integration steps as boxes) and its own run, promote, compare and pull
jobs. The dev samples depend on prod datasets; the lineage draws those edges across the two locations.
"""

import dagster as dg

from wdi.core.settings import load_pipeline_config
from wdi.pipeline.assets import DATASETS, REPORTS
from wdi.pipeline.jobs import compare_job, preview_job, promote_job, pull_job, refresh_job, register_job
from wdi.pipeline.stages import Source, Stage, asset_key, op_name, source_spec, stage_asset

SOURCES = [d for d in DATASETS.values() if isinstance(d, Source)]
STAGES = [d for d in DATASETS.values() if isinstance(d, Stage)]


def definitions(env: str) -> dg.Definitions:
    config = load_pipeline_config().model_dump()
    sources = [s for s in SOURCES if s.env == env]
    stages = [s for s in STAGES if s.env == env]
    pipeline_stages = [s for s in stages if s.short not in ("cluster_sizes", "robustness")]
    what = "the full data" if env == "prod" else "small samples of the official prod data"
    reports = dg.AssetSpec(asset_key(f"{env}/comparison_reports"), group_name=f"{env}_{REPORTS}", kinds={"markdown"},
                           description="Reports of the compare_versions job, one materialization per report.")
    return dg.Definitions(
        assets=[*map(source_spec, sources), *(stage_asset(s, config) for s in stages), reports],
        jobs=[
            dg.define_asset_job("run_pipeline",
                                selection=dg.AssetSelection.assets(*(asset_key(s.name) for s in pipeline_stages)),
                                config={"ops": {op_name(s.name): {"config": {**config.get(s.config, {}), "force": False}}
                                                for s in pipeline_stages if s.config}},
                                description=f"Run the {env} pipeline on {what}. Unchanged stages reuse their "
                                            "existing version. Materialize cluster_sizes and robustness separately."),
            *(refresh_job(s) for s in sources if s.refresh),
            *([register_job({s.name: s for s in sources})] if sources else []),
            promote_job(DATASETS, env),
            compare_job(DATASETS, env),
            pull_job(DATASETS, env),
            preview_job(DATASETS, env),
        ],
    )

