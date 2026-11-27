# Pipeline design: versioned datasets, shared history, Dagster UI

Decided on 2026-10-25. Replaces the initial S3 setup (`wdi-pipeline` with fingerprint manifests), which had no run history and no UI.

## Goal

The full project pipeline (`sources -> translation -> identity resolution -> data fusion -> reports`) runs as one system that:

- keeps every version of every dataset together with the exact code, config, and input versions it was made with,
- lets all team members inspect the same run history and compare versions side by side,
- shows in a UI which stages exist, what ran, what was reused, and which versions are official,
- supports a self-contained local development and demo stack alongside the shared production environment.

## Decisions

| # | Question | Decision |
|---|---|---|
| 1 | Scope | The full pipeline, expressed as generic `Stage` and `Source` declarations under `src/wdi/pipeline/assets/` (`sources.py`, `translation.py`, `identity_resolution.py`, `fusion.py`, `reports.py`, `samples.py`, assembled via `helpers.py` and `__init__.py`). Each stage is a thin wrapper calling domain logic in `src/wdi/{sources,translation,identity_resolution,data_fusion,reports}/`. |
| 2 | Tool and history store | **Dagster** (asset graph, lineage, run history, launchpad) with **Postgres 17** as its run history and version registry store; dataset files and compute logs live in **S3-compatible object storage**. Local development (`compose.dev.yaml` + `.env.dev`) bundles Postgres 17 and SeaweedFS S3; production (`compose.yaml` + `.env.prod`) connects to the shared hosted Postgres and bucket. |
| 3 | Which version a stage reads | Every run writes new immutable versions and overwrites nothing. Each dataset has one **official** version. A stage reads the official version of its inputs unless the same run produced or reused that input. A version becomes official only through an explicit **promote** action recording who promoted it and when. Official outputs are also published to stable bucket paths (e.g. `unified/dblp.jsonl`). |
| 4 | Code provenance | Any code may run. Every run records commit, branch, dirty flag, and uncommitted diff (stored in S3). **Promotion of computed versions requires a clean tree at a commit reachable on `origin`**; `promote_version` refuses otherwise and explains why. When running without a reachable `.git` directory (for example, inside a git worktree container mount), provenance degrades cleanly to `dirty=True`. |
| 5 | Configuration | Typed configuration lives in `src/wdi/core/settings.py` using `pydantic-settings`: `RuntimeSettings` loads connection and environment settings from env vars and `.env` (or `WDI_ENV_FILE`), while `PipelineConfig` (via `load_pipeline_config()`) defines a typed nested `BaseModel` for every stage section (including `data_fusion`), loading `init -> env (WDI_<SECTION>__<KEY>) -> config.yaml / WDI_CONFIG -> config.example.yaml` with partial nested overrides. The Dagster launchpad opens prefilled with the resolved config, and every version stores its complete resolved config in Postgres and S3. |
| 6 | Reuse & AST code fingerprinting | A version's fingerprint hashes: (a) the stage's code files, (b) its resolved config section, and (c) its input version IDs. Stages do **not** list `code=[...]` files manually: each stage declares its domain `entrypoints` module(s) and `src/wdi/pipeline/stages.py` automatically derives the code set by static AST import resolution, transitively collecting all local `wdi.*` dependencies while excluding `wdi.pipeline.*` orchestration glue. If a selected stage's fingerprint matches any reusable version on a clean commit, the stage is skipped and the existing version is reused unless `force=True`. Runs from uncommitted code never reuse and are never reused. |
| 7 | Raw & offline sources | Sources (`dblp_dump`, `openalex_export`, `openalex_recent_works`, `orcid_records`, `orcid_export`, `llm_labels`, `label_checks`) are versioned datasets with promotion and lineage. Content checksum, origin, and optional boundary validation identify each version. Normal `run_pipeline` executions never fetch external APIs: fetching happens only through explicit `refresh_*` jobs (which checkpoint progress in S3 and resume on restart), while offline datasets built by `auxiliary-datasets/` enter through `register_dataset`. |
| 8 | Comparing runs | Dagster plots numeric asset metrics across runs, and the `compare_versions` job compares two or more versions: differing config values, metrics side by side with deltas, and record-level diffs (added, removed, changed with samples), archived as `comparison_reports`. |
| 9 | Package & repo organization | Domain logic is separated into seven packages under `src/wdi/`: `core`, `sources`, `translation`, `identity_resolution`, `data_fusion`, `reports` (including modular `reports/robustness/`), and `pipeline` (with `assets/` and `jobs/` packages). Offline dataset generators live in `auxiliary-datasets/` (`recent_works_collector/`, `labelling/`), standalone analysis scripts in `experiments/`, demo fixtures and runner in `demo/`, and historical exploratory notebooks remain untouched in `notebooks/`. |
| 10 | External / MapForce outputs | Supported as `Source(..., kind="external")` registered via `register_dataset` with `mapping` and `inputs` version IDs so full lineage is preserved and promotion enforces a committed mapping file. |
| 11 | Dev and prod lineages | Every stage exists twice — as **`prod/<name>`** (full data) and **`dev/<name>`** (small coordinated samples) — exposed as **two Dagster code locations** in one UI (`dagster/workspace.yaml`), each with its own lineage and jobs (`run_pipeline`, `promote_version`, `compare_versions`, `pull_official`, `fill_record_previews`; `refresh_*` and `register_dataset` live in `prod` only). Dev sources are computed by `SAMPLES` (`src/wdi/pipeline/assets/samples.py`, using `src/wdi/sources/sample.py`) from the official prod versions, preserving ORCID overlap so every downstream stage stays testable on small samples. |
| 12 | Programmatic dataset access | `wdi.core.datasets` reads the registry and S3 bucket (with local caching under `data/.versions/`): `load()` returns any version (official, exact ID, latest, or by run ID) as a pandas DataFrame, `versions()` lists version history with metrics, `path()` resolves cached files, and `compare()` runs version comparisons. |

## Stack Topology

- **Local development & demo (`compose.dev.yaml`, `.env.dev`, `make dev` / `make run-demo`):** Self-contained Postgres 17, SeaweedFS S3, automatic `s3-init` bucket setup, and Dagster UI on `http://localhost:3000` (overridable via `DAGSTER_PORT`). Uses `./data-dev` for local caching and never touches external production services.
- **Production (`compose.yaml`, `.env.prod`, `make up`):** Dagster UI container connected to external Postgres and S3 credentials from `.env.prod`, caching official versions under `./data`.
- **Integration & E2E test stack (`compose.yaml` + `compose.test.yaml`, `.env.test`):** Ephemeral Postgres 17 (`127.0.0.1:55432`), SeaweedFS (`127.0.0.1:59000`), and Dagster UI (`127.0.0.1:3001`) for `tests/test_orchestration.py` and Playwright tests in `e2e/`.

## Operational Notes

- The UI binds to `127.0.0.1` only; there is no scheduled refresh daemon or public authentication layer.
- Full DBLP XML translation requires several GB of RAM; ensure Docker Desktop's memory limit is configured accordingly for full production runs.
