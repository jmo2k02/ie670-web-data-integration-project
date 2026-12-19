# Adding a stage

A stage turns input datasets into a new versioned dataset. You implement the domain logic in the matching package under `src/wdi/`, write a thin stage wrapper, and declare a `Stage` in the matching module under `src/wdi/pipeline/assets/`. The pipeline handles input version resolution, automatic AST-based code fingerprinting, reuse of unchanged versions, S3 upload, provenance recording, and Dagster UI rendering. Every stage automatically exists in both `prod/<name>` (full data) and `dev/<name>` (coordinated samples). Background: [pipeline-design.md](pipeline-design.md).

## 1. Domain logic and stage function

Keep the computation itself in its domain package (`src/wdi/translation/`, `src/wdi/identity_resolution/`, `src/wdi/data_fusion/`, or `src/wdi/reports/`) so it can be unit-tested cleanly without Dagster.

Then add a thin stage wrapper in the corresponding module under `src/wdi/pipeline/assets/` (`translation.py`, `identity_resolution.py`, `fusion.py`, or `reports.py`):

```python
import json

from wdi.identity_resolution import matches as match_mod
from wdi.pipeline.stages import StageRun


def matches_stage(run: StageRun) -> dict:
    dblp = run.input("dblp_unified", "dblp.jsonl")       # local Path, downloaded & cached on first use
    oa = run.input("openalex_unified", "openalex.jsonl")
    threshold = run.config["threshold"]                  # resolved section from PipelineConfig / launchpad

    n = 0
    with open(run.output("matches.jsonl"), "w", encoding="utf-8") as out:
        for pair in match_mod.match(dblp, oa, threshold):
            out.write(json.dumps(pair) + "\n")
            n += 1
    return {"pairs": n, "precision": ..., "recall": ..., "f1": ...}  # numeric metrics plotted over runs
```

- Name inputs by their short name (`dblp_unified`): in `prod/matches` this resolves to `prod/dblp_unified`, and in `dev/matches` to `dev/dblp_unified`.
- `run.version("dblp_unified")` returns the resolved input `Version` record (ID, config, inputs), or `None` for an optional input without an official version.
- Every version shows a **record preview** in the UI: the first three records of `records[0]` (or the first JSONL/JSON/CSV/Parquet/XML output), with long lists truncated to three items. Return a `record_preview` key in the metrics dict to customize it.

## 2. Declare the stage

Add the `Stage` to the group's list in `src/wdi/pipeline/assets/<group>.py` (assembled into `STAGES` by `src/wdi/pipeline/assets/__init__.py`):

```python
Stage(
    "matches",
    matches_stage,
    inputs=["dblp_unified", "openalex_unified"],           # datasets read (stages or sources)
    outputs={"matches.jsonl": "matching/matches.jsonl"},   # file -> published path in data/ and S3 when official
    entrypoints=["wdi.identity_resolution.matches"],       # domain module(s) for automatic AST code fingerprinting
    config="matches",                                      # section in PipelineConfig & config.example.yaml
    records=("matches.jsonl", "pair_id"),                  # JSON Lines file + key for record-level comparison
    group=IDENTITY_RESOLUTION,
    description="Pairs of DBLP and OpenAlex records of the same researcher.",
)
```

### Automatic AST code fingerprinting

Stages do **not** declare a manual `code=[...]` file list. Instead, each stage declares its domain `entrypoints` module(s), and `src/wdi/pipeline/stages.py` statically parses their AST and recursively follows all local `wdi.*` imports (excluding `wdi.pipeline.*` orchestration glue), hashing every transitively imported domain file in sorted order. Changes to any domain module the stage depends on automatically produce a new fingerprint and recompute the stage; changes to unrelated modules or pipeline glue do not invalidate cached versions.

## 3. Typed configuration

If your stage takes parameters:

1. Add a typed Pydantic `BaseModel` section to `PipelineConfig` in `src/wdi/core/settings.py` (loaded via `load_pipeline_config()`).
2. Document the matching defaults in `config.example.yaml` (and copy the section into your local `config.yaml` if you have one):

```yaml
matches:
  # Minimum combined similarity for two records to match.
  threshold: 0.8
```

Every field in the config model automatically becomes a typed field in the Dagster Launchpad prefilled with the resolved value, and can also be overridden via environment variables (`WDI_MATCHES__THRESHOLD=0.85`).

## 4. Run and iterate

1. Start the local stack with `make setup && make dev` (or use the prod stack with `make up`).
2. In the Dagster UI (`http://localhost:3000`), click **Reload definitions**: your stage appears as `dev/matches` and `prod/matches` (code edits under `src/` are bind-mounted and need no image rebuild).
3. **Materialize** `dev/matches` first on the small samples, or run `make run-demo` to seed the local dev stack.
4. Override parameters for a single run via the Launchpad (Shift-click **Materialize**), then compare versions using `compare_versions` or `wdi.core.datasets.compare(v1, v2)`.
5. When ready for production, materialize `prod/matches`, commit and push your changes, and promote the version with `promote_version`.

While tracked code has uncommitted changes, every run computes a fresh version that is neither reused nor promotable.

## Extending identity resolution or data fusion

Identity resolution follows the lecture workflow with one module per step under `src/wdi/identity_resolution/`:
`blocking` → `similarity_metrics` → `probing` → (`llm_labels` / `label_checks`) → `gold_standard` → `combine_scores` → `decide_matches` → `matching_evaluation` (`evaluation.py`).

- **Adding a similarity metric:** Edit `src/wdi/identity_resolution/similarity_metrics.py`. Compute the metric in `pair_features()` (or `features()` if it depends on other candidates) and add its column name to `NAME`, `WORKS`, or `OTHER`.
- **Adding a matcher:** Edit `src/wdi/identity_resolution/combine_scores.py`. Register the model and hyperparameter grid in `learner()` (and `fit_fixed_matcher()` if needed), then include its name in `combine_scores.matchers` in `config.example.yaml` / `config.yaml`.
- **Adding labels:** Offline labelling tools live in `auxiliary-datasets/labelling/`. Register outputs as `llm_labels` or `label_checks` via `register_dataset`, naming the `prod/probing` version they label in `inputs`.
- **Modifying data fusion:** Edit `src/wdi/data_fusion/fusion.py` and configure `data_fusion` (`last_valid_year`, `debug`) in `src/wdi/core/settings.py` / `config.example.yaml`. Debug output is opt-in (`debug: false` by default) and written inside the stage's `out_dir`, never the repository root.

Domain invariants enforced by unit tests:

- ORCID iDs are never matching features (only `blocking.py`, `probing.py`, and `gold_standard.py` read them).
- DOIs are never used in identity resolution (works are compared by title).
- `matching_evaluation` (`evaluation.py`) is the sole reader of `test_set.jsonl`.

## Sources, refreshes, and dev samples

Data entering from outside Python stages is declared in `src/wdi/pipeline/assets/sources.py` (prod only); matching dev samplers live in `src/wdi/pipeline/assets/samples.py` (using `src/wdi/sources/sample.py`):

- **Offline file registration:** Declare a `Source` in `SOURCES` (with optional `validate` callback) and ingest files with the `register_dataset` job.
- **API/HTTP refresh:** Attach a `refresh` callback to `Source` (using `run.save()` / `run.saved()` for resumable chunked harvests). This automatically creates a `refresh_<name>` job that never runs during `run_pipeline`.
- **External mappings (e.g. MapForce):** Declare `Source(..., kind="external")`, commit the mapping under `mappings/`, and register outputs with `mapping` and `inputs` version IDs.

## Tests

- Add offline unit tests under `tests/` and run `make test` (runs `tests/` excluding `test_orchestration.py`, plus `auxiliary-datasets/recent_works_collector/tests/`).
- Pipeline orchestration against Postgres and S3 is tested in `tests/test_orchestration.py` and browser flows in `e2e/` against `compose.test.yaml` (`make test-stack-up`).
