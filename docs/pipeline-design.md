# Pipeline design: versioned datasets, shared history, Dagster UI

Decided on 2026-10-25 (Justus, design session with Claude). Replaces the first S3 setup
(`wdi-pipeline` with fingerprint manifests), which had no history and no UI.

## Goal

The whole project pipeline (sources -> translation -> identity resolution -> fusion -> PDL comparison)
runs as one system that

- keeps every version of every dataset, each with the context it was made in,
- lets all six team members see the same history and compare runs,
- shows in a UI what happens: which stages exist, what ran, what was reused, what is official.

## Decisions

| # | Question | Decision |
|---|---|---|
| 1 | Scope | The whole planned pipeline, with generic stages. A stage is one Python function plus a declaration (inputs, outputs, config section, metrics). A run records the stage graph as it was, so old runs stay readable after stages change. |
| 2 | Tool and history store | **Dagster** (data assets, lineage graph, run history, launchpad) with a **shared free hosted Postgres** as its history store; the data itself lives in the **S3 bucket**. MLflow was rejected: it tracks ML experiments and does not model a pipeline, lineage or reuse. A custom UI was rejected: it would rebuild an orchestrator. |
| 3 | Which version a stage reads | Every run writes new versions and overwrites nothing. Each dataset has one **official** version. A stage reads the official version of its inputs, unless the same run produced that input. A version becomes official only by an explicit **promote** action, recorded with who and when. `unified/…` etc. in S3 stay a copy of the official versions, so the notebooks keep working. |
| 4 | Code provenance | Any code may run. Every run records commit, branch, dirty flag and the uncommitted diff (stored in S3). **Promotion requires a clean tree at a commit that exists on `origin`**; the promote job refuses otherwise and says why. |
| 5 | Configuration | `config.yaml` (git-ignored, template `config.example.yaml`) gives the defaults; the Dagster launchpad opens prefilled with them and may change values for one run. Every run stores its **complete resolved config** (Postgres and next to its outputs in S3). |
| 6 | Reuse | A version's fingerprint = code commit of the stage + its config section + ids of its input versions. If a selected stage's fingerprint equals **any** existing version (any teammate), the stage does not execute; the run records "reused version X" and the UI links to it. A force option recomputes. Runs from uncommitted code never reuse and are never reused. |
| 7 | Raw sources | Sources (DBLP dump, OpenAlex export, ORCID harvest, OpenAlex works) are datasets with versions, promotion and lineage. A source version is identified by content checksum + fetch date + origin (URL, API query, or "file uploaded by <person>"). Normal runs never fetch; fetching happens only through a source's explicit **refresh** job. Files made elsewhere enter through a **register file** job. Long API harvests save progress and resume. |
| 8 | Comparing runs | Dagster's per-dataset metric charts, plus a **compare** job: pick two or more versions of a dataset; it writes a report shown in the UI with the config values that differ, metrics side by side with deltas, and record-level differences (added / removed / changed, with samples). Reports are kept as versions. |
| 9 | First build | See below. |
| 10 | MapForce mappings (OpenAlex and ORCID schema matching, Simon and Lars) | **External stages.** The `.mfd` files are committed under `mappings/`. After running a mapping in MapForce, its output enters through a **register output** job that records the mapping file (commit and hash) and the input version that was mapped, so lineage stays complete (input version -> mapping -> output). Promotion requires the mapping file to be committed, like code. |
| 11 | Dev and prod (decided 2026-10-25) | Every dataset exists twice, as **`prod/<name>`** (full data) and **`dev/<name>`** (small samples), as **two Dagster code locations** in one UI (`dagster/workspace.yaml`), each with its own lineage and jobs (`run_pipeline`, promote, compare, pull; refresh and register only in prod). A run cannot span both locations, so dev always samples the official prod versions. The stages are declared once. The dev sources are not uploaded but **computed from the official prod versions**, so the lineage records which dump a sample came from: N random persons of `prod/dblp_unified` cut out of `prod/dblp_dump` with all their publications, then the OpenAlex authors **with the same ORCID iDs** plus N random others (so the overlap stays measurable), then their works. Versions, reuse, promotion and comparison work per dataset, so each environment has its own history and official versions. Rejected: two deployments (no lineage from prod to the samples) and Dagster partitions (one graph, and the version machinery would need a partition dimension). |
| 12 | Notebooks | `wdi.datasets` reads the registry and the bucket: `load()` gives any version (official, exact id, or the one of a run) of either environment as a pandas DataFrame, `versions()` the history with metrics. Dagster's own loader was rejected: it needs IO managers and knows only the latest materialization. |

The team workflow (`docs/ProjectWorkflow.drawio`) has a loop "expand the OpenAlex work-limit query, check the
overlap, repeat until it suffices". With this design each work limit is one version of the OpenAlex source
(recorded with its query), the overlap stage runs on each, and the compare job shows the overlaps side by side.

## First build

1. Commit the current state, so the first Dagster run has a clean commit.
2. Assets: sources `dblp_dump` (refresh from dblp.org) and `openalex_export` (register file);
   `dblp_unified`, `openalex_unified` (the existing `convert()` functions, unchanged); `overlap`.
3. Machinery: versioned storage in S3, history in Postgres, promote (with the clean-commit check),
   reuse of identical versions, compare job.
4. Clean slate: one full run from that commit, promoted as the first official versions. The DBLP dump and
   OpenAlex export already in the bucket are registered as source versions (no re-upload). `wdi-pipeline`,
   its manifests and the earlier test outputs are removed.
5. For teammates: an "Adding a stage" guide and a commented example stage. The ORCID, OpenAlex-works,
   identity-resolution, fusion and PDL stages are written by their owners.

Not in the first build: scheduled refreshes, authentication for the UI (it binds to 127.0.0.1 only),
hosting the UI centrally.

## Open points

- Someone creates the shared Postgres and shares its connection string (it goes into `.env`).
- Memory: the DBLP stage needs a few GB of RAM; Docker Desktop's memory limit must allow it.
