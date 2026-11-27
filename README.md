# IE670 Web Data Integration — AI Researchers Pipeline

End-to-end web data integration pipeline combining AI researcher profiles from **OpenAlex**, **DBLP**, and **ORCID** into a unified, fused dataset with versioned artifacts, lineage tracking, and a Dagster UI.

## Quickstart (Local Demo)

Requires [Docker](https://docs.docker.com/get-docker/) (with Compose v2) and GNU `make`. Everything runs locally against bundled Postgres 17 and SeaweedFS (S3) containers — no external credentials or API keys required.

```bash
make setup      # creates git-ignored .env.dev (ready to run) and .env.prod (template)
make dev        # builds & starts Postgres 17, SeaweedFS S3, and Dagster UI on http://localhost:3000
make run-demo   # seeds tiny synthetic fixtures and materializes all 5 pipeline groups end-to-end
```

Open **http://localhost:3000** in your browser and inspect **Assets → View global asset lineage** to see all five pipeline groups materialized green with metrics, record previews, and full provenance:

1. **Data Collection & Profiling** (`prod_1_data_collection_and_profiling`): `dblp_dump`, `openalex_export`, `openalex_recent_works`, `orcid_export`
2. **Integrated Schema & Data Translation** (`prod_2_integrated_schema_and_data_translation`): `dblp_unified`, `openalex_unified`, `openalex_recent_unified`, `orcid_unified`
3. **Identity Resolution** (`prod_3_identity_resolution`): `blocking`, `similarity_metrics`, `probing`, `llm_labels`, `gold_standard`, `combine_scores`, `decide_matches`, `matching_evaluation`
4. **Data Fusion** (`prod_4_data_fusion`): `data_fusion`
5. **Reports** (`prod_5_reports`): `overlap`

> If port `3000` is already occupied on your machine, override it via `DAGSTER_PORT=3010 make dev` and `DAGSTER_PORT=3010 make run-demo`.

Stop the local stack cleanly when finished:

```bash
make down
```

## Architecture Overview

The pipeline is orchestrated by **Dagster** with two code locations (`prod` on full datasets and `dev` on coordinated ORCID-preserving samples) backed by Postgres (run history and version registry) and S3-compatible object storage (immutable versioned dataset files and run logs).

### Repository Layout

| Path | Purpose |
|---|---|
| `src/wdi/core/` | Typed configuration (`settings.py`: `RuntimeSettings`, `PipelineConfig`, `load_pipeline_config()`), integrated schema & JSONL I/O (`schema.py`), and dataset loader API (`datasets.py`) |
| `src/wdi/sources/` | Source acquisition & dev sampling (`dblp.py`, `openalex_works.py`, `orcid_records.py`, `sample.py`) |
| `src/wdi/translation/` | Converters into the unified researcher schema (`dblp.py`, `openalex.py`, `recent_works.py`, `orcid.py`) |
| `src/wdi/identity_resolution/` | Blocking, attribute similarity metrics, phonetic encodings, probing pool construction, label validation, gold standard, score combination (rule, logistic regression, random forest, XGBoost), 1:1 matching decisions, and held-out test evaluation |
| `src/wdi/data_fusion/` | PyDI-based record fusion (`fusion.py`) resolving conflicts across OpenAlex, DBLP, and ORCID |
| `src/wdi/reports/` | Source overlap analysis (`overlap.py`, `overlap_schema.py`), connected-component cluster size reports (`cluster_sizes.py`), and temporal robustness experiment (`robustness/`) |
| `src/wdi/pipeline/` | Dagster definitions (`prod.py`, `dev.py`, `definitions.py`), stage runner & AST code fingerprinting (`stages.py`), S3 store (`store.py`), Postgres registry (`registry.py`), git provenance (`provenance.py`), version comparison (`compare.py`), previews (`preview.py`), modular `assets/` (`helpers`, `sources`, `translation`, `identity_resolution`, `fusion`, `reports`, `samples`), and `jobs/` |
| `demo/` | Tiny committed fixtures (`demo/fixtures/`), `.env.dev` template, and end-to-end demo script (`demo/run_demo.py`) |
| `auxiliary-datasets/` | Offline dataset generators ingested via `register_dataset`: `recent_works_collector/` (resumable 10-year/50-work OpenAlex collector) and `labelling/` (pool labelling & blind review page) |
| `experiments/` | Standalone offline experiments and sensitivity analysis scripts |
| `notebooks/` | Historical exploratory notebooks from earlier project phases (preserved untouched) |
| `report/` | Final project report (LNCS LaTeX) |
| `docs/` | Architecture design ([pipeline-design.md](docs/pipeline-design.md)), stage authoring guide ([adding-a-stage.md](docs/adding-a-stage.md)), ADRs (`docs/adr/`), report notes (`docs/report-notes/`), and project abstract |
| `tests/` & `e2e/` | Offline unit tests (`tests/`), isolated Docker stack orchestration tests (`tests/test_orchestration.py`), and Playwright UI end-to-end tests (`e2e/`) |

### Pipeline Design Highlights

- **Versioned & Reusable Stages:** Every materialization hashes its inputs, resolved config section, and automatic AST-derived code fingerprint (all transitive `wdi.*` modules imported by the stage, excluding `wdi.pipeline.*`). Unchanged stages on clean git commits automatically reuse existing versions.
- **Typed Configuration:** `src/wdi/core/settings.py` defines `RuntimeSettings` (S3, Postgres, `WDI_USER`, `WDI_DATA`, `WDI_REPO`, `WDI_ENV_FILE`) and `PipelineConfig` (typed nested Pydantic models for every stage section in `config.example.yaml`, overridable via `config.yaml`, `WDI_CONFIG`, `WDI_<SECTION>__<KEY>` environment variables, or the Dagster Launchpad).
- **Identity Resolution Invariants:** ORCID iDs are never used as matching features (read only by `blocking`, `probing`, and `gold_standard` for splitting and reference evaluation); DOIs are never used in identity resolution (works are matched by title); `matching_evaluation` is the sole reader of `test_set.jsonl`.

## Environments & Production Stack

| Stack | Compose File | Env File | Port | Command |
|---|---|---|---|---|
| Local dev / demo | `compose.dev.yaml` | `.env.dev` | `3000` (`DAGSTER_PORT`) | `make dev` |
| Production (external S3 + Postgres) | `compose.yaml` | `.env.prod` | `3000` (`DAGSTER_PORT`) | `make up` |
| Isolated test stack | `compose.yaml` + `compose.test.yaml` | `.env.test` | `3001` (`DAGSTER_TEST_PORT`) | `make test-stack-up` |

To connect to the shared production Postgres and S3 bucket:

1. Run `make setup` to create `.env.prod` from `.env.example` (if not already present).
2. Fill in your S3, Postgres, and `WDI_USER` credentials in `.env.prod` (git-ignored).
3. Optionally copy `config.example.yaml` to `config.yaml` (git-ignored) to customize pipeline parameters.
4. Start the production UI with `make up`.

## Dagster Jobs & Dataset Loader

### Jobs in the Dagster UI

| Job | Code Location | Purpose |
|---|---|---|
| `run_pipeline` | `prod`, `dev` | Materializes all pipeline stages (excluding standalone `cluster_sizes` and `robustness`) |
| `refresh_dblp_dump` | `prod` | Downloads the latest DBLP XML dump from `dblp.org` |
| `refresh_openalex_works` | `prod` | Fetches author works from the OpenAlex API (resumable; uses `OPENALEX_API_KEY`) |
| `refresh_orcid_records` | `prod` | Fetches public ORCID records for seed iDs (resumable) |
| `refresh_orcid_export` | `prod` | Builds `orcid.json` from the official `orcid_records` version |
| `register_dataset` | `prod` | Registers offline datasets (`openalex_export`, `openalex_recent_works`, `llm_labels`, `label_checks`, or external mappings) |
| `promote_version` | `prod`, `dev` | Marks a version official (computed versions require a clean, pushed git commit) |
| `compare_versions` | `prod`, `dev` | Compares configs, metrics, and record-level diffs across versions |
| `pull_official` | `prod`, `dev` | Downloads official dataset files into `data/` (also available via `uv run wdi-pull`) |
| `fill_record_previews` | `prod`, `dev` | Backfills UI record previews for earlier versions |

### Loading Datasets in Python

Requires [uv](https://docs.astral.sh/uv/) (`uv sync`). Point `WDI_ENV_FILE` to `.env.prod` or `.env.dev` when running outside Docker:

```python
from wdi.core import datasets as ds

ds.datasets("prod")                                        # datasets, files, official & newest versions
ds.official()                                              # official version of every dataset
ds.versions("dblp_unified")                                # version history with metrics and commits
df = ds.load("dblp_unified")                               # official prod version as a DataFrame
df = ds.load("data_fusion")                                # fused authors table
df = ds.load("prod/dblp_unified@20261025-153732-b95a21c0") # exact version
ds.path("dblp_dump", "dblp.xml.gz")                        # cached local file path
ds.compare(v1, v2)                                         # version comparison report
```

## Testing

### Offline Unit Tests

```bash
uv sync
make test
```

Runs the full offline pytest suite (`tests/` excluding `test_orchestration.py`) as well as `auxiliary-datasets/recent_works_collector/tests/`.

### Containerized Orchestration & E2E Tests

Start the isolated test stack (SeaweedFS on `127.0.0.1:59000`, Postgres on `127.0.0.1:55432`, Dagster UI on `http://127.0.0.1:3001` — uses `.env.test` and never touches prod or dev data):

```bash
make test-stack-up
uv run pytest tests/test_orchestration.py
npx playwright test      # optional browser E2E suite in e2e/
make test-stack-down
```

## Further Documentation

- [docs/pipeline-design.md](docs/pipeline-design.md) — architectural decisions, versioning, AST fingerprinting, and lineage model
- [docs/adding-a-stage.md](docs/adding-a-stage.md) — step-by-step guide to adding a new pipeline stage, metric, matcher, or source
- [docs/report-notes/](docs/report-notes/) — blocking, gold standard, DOI overlap, and robustness analysis notes
- [docs/adr/](docs/adr/) — architecture decision records
