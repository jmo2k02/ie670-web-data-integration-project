# ie670-web-data-integration-project

AI researchers from DBLP and OpenAlex in one integrated schema (project abstract, Table 3),
plus the overlap between the two data sets.

## Layout

| Path | Content |
|---|---|
| `src/wdi/` | converters into the integrated schema (DBLP, OpenAlex, ORCID), the overlap check, and identity resolution in `identity_resolution/` (blocking: [docs/report-notes/blocking.md](docs/report-notes/blocking.md)) |
| `tests/` | pipeline tests (`uv run pytest`) |
| `notebooks/` | `datasets_prod` / `datasets_dev`: every dataset of a lineage loaded; walk-throughs: 00 loading datasets, 01 DBLP parsing and AI filter, 02 overlap, 03 integrated schema |
| `samples/dblp/` | 7.8 MB raw-XML sample of the dump (300 AI persons and their papers) |
| `report/` | final report (LNCS LaTeX) |
| `docs/` | course slides, submitted abstract (`abstract.pdf`, LaTeX in `abstract/`), evaluation of the candidate sources (`source-evaluation/`) |
| `data/` | dumps, exports and pipeline outputs (git-ignored) |

## Run the pipeline (Dagster UI)

```bash
cp .env.example .env                  # S3 bucket, shared Postgres, your name (ask the team for the values)
cp config.example.yaml config.yaml    # the parameters; the defaults reproduce the results below
docker compose up -d                  # the pipeline UI on http://127.0.0.1:3000
```

Code changes need no rebuild, only **Reload definitions** in the UI. After a change of the dependencies
(`pyproject.toml`, `uv.lock`), rebuild the image: `docker compose up -d --build`. After a change of
`config.example.yaml`, copy its new sections into your `config.yaml`.

The UI has two code locations, **prod** and **dev**, each with its own lineage and jobs:

- **prod/** works on the full data: the sources (`prod/dblp_dump`, `prod/openalex_export`, `prod/openalex_works`)
  and the stages computed from them (`prod/dblp_unified`, `prod/openalex_unified`, `prod/overlap`).
- **dev/** runs the same stages on small samples of the official prod data, in about a second: 300 random
  DBLP AI persons with all their papers (cut out of the dump), the OpenAlex authors with the same ORCID
  iDs plus 300 random others, and their works (`dev_sample` in `config.yaml`; `src/wdi/sample.py`). Try a
  change in dev, then run it in prod. Dev samples the *official* prod versions, so it needs an official
  `prod/dblp_unified` and `prod/openalex_export`.

Jobs → `run_pipeline` of a location shows that lineage alone, with **Materialize all** for it. The global
**Lineage** page shows both, with arrows from the prod datasets that dev samples. A stage whose code, config
and input versions match an existing version (made by anyone) reuses it within seconds. Every run, by every
teammate, is in the shared history.

| Job (Jobs page) | Location | What it does |
|---|---|---|
| `run_pipeline` | prod, dev | all stages of the location (prod: full data; dev: samples of the official prod data) |
| `refresh_dblp_dump` | prod | fetch the current dump from dblp.org as a new version |
| `refresh_openalex_works` | prod | fetch the works of the seed authors of the official export from the OpenAlex API (needs `OPENALEX_API_KEY`; ~26,000 requests for the high-profile export = 3 days of a free key's budget; resumes where it stopped; `max_authors` for a quick try) |
| `refresh_orcid_records` | prod | fetch the ORCID record of every ORCID iD of the official OpenAlex export from the ORCID public API (32,611 iDs; `ORCID_CLIENT_ID`/`ORCID_CLIENT_SECRET` optional; resumes where it stopped; `max_ids` for a quick try) |
| `refresh_orcid_export` | prod | make the ORCID export (`orcid.json`, input of `orcid_unified`) from the official ORCID records |
| `register_dataset` | prod | upload files made elsewhere (an OpenAlex export, a MapForce output) as a new version |
| `promote_version` | prod, dev | make a version official; stages and notebooks read official versions |
| `compare_versions` | prod, dev | report on two or more versions: config, input versions, metrics, changed records |
| `pull_official` | prod, dev | download the official versions into `data/` (dev ones into `data/dev/`; also `uv run wdi-pull`) |

Every job's Launchpad opens with a working example: the values of `config.yaml`, or for `promote_version`
and `compare_versions` a dataset name instead of a version id (`version: overlap` = its newest version,
`versions: [overlap]` = its two newest). Edit it and launch.

Every version is kept in the bucket (`versions/<env>/<dataset>/<version>/`) with the config, input versions, git
commit and metrics it was made with. Promotion needs committed and pushed code. Shift-click **Materialize**
to change the config for one run. A stage is declared once and exists in both lineages. To add one:
[docs/adding-a-stage.md](docs/adding-a-stage.md); the
design and its reasons: [docs/pipeline-design.md](docs/pipeline-design.md).

### Datasets in notebooks

`wdi.datasets` loads any version of any dataset as a pandas DataFrame (downloaded once, then cached in
`data/.versions/`); run Jupyter with `uv run jupyter lab`. `notebooks/datasets_prod.ipynb` and
`notebooks/datasets_dev.ipynb` load every dataset of a lineage; `notebooks/00_datasets.ipynb` walks through the API.

```python
from wdi import datasets as ds

ds.datasets("prod")                               # every dataset of a lineage: files, official, newest
ds.official()                                     # the official version of every dataset
ds.versions("dblp_unified")                       # all versions: who, when, commit, config, metrics
df = ds.load("dblp_unified")                      # official prod version (JSON Lines -> DataFrame)
df = ds.load("dblp_unified", env="dev")           # official dev version
df = ds.load("dblp_unified", env="dev", latest=True)   # newest version, official or not
df = ds.load("prod/dblp_unified@20261025-140312-5b2d9d49")   # one exact version
df = ds.load("overlap", run="<Dagster run id>")   # what that run made or reused
df = ds.load("dblp_unified", columns=["source_id", "name", "orcid"])   # fewer fields, less memory
ds.path("dblp_dump", "dblp.xml.gz")               # local path of any file
ds.compare(v1, v2)                                # the compare_versions report
```

Tests: `uv run pytest` and `npx playwright test` need the local test stack (made-up credentials, never the
real bucket): `docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test up -d --build --wait`.

## Setup

Needs [uv](https://docs.astral.sh/uv/). From the repo root:

```bash
uv sync
```

## Commands

| Command | Input | Output |
|---|---|---|
| `uv run dblp-to-unified` | DBLP XML dump in `data/dblp/` (downloaded automatically, 1.1 GB) | `data/unified/dblp.jsonl` |
| `uv run openalex-to-unified <export.json>` | an OpenAlex author export | `data/unified/openalex.jsonl` |
| `uv run overlap [left.jsonl] [right.jsonl]` | two unified files (default: dblp vs openalex) | `data/overlap/<left>__<right>.json` |

```bash
uv run dblp-to-unified                                                     # ~5 min
uv run openalex-to-unified all_authors_by_subfield.json --min-ai-share 0.2 # seed of the abstract
uv run overlap
```

Options:

- `dblp-to-unified --min-ai-papers 5` selects DBLP persons with at least 5 AI papers. Default 3. AI papers
  are papers at the 12 AI conferences of CSRankings (AAAI, IJCAI, CVPR, ECCV, ICCV, ICML, ICLR, KDD,
  NeurIPS, ACL, EMNLP, NAACL) and articles in 12 AI journals (the top 3 journals of four Google Scholar
  Metrics subcategories, `AI_JOURNALS` in `src/wdi/dblp.py`).
- `openalex-to-unified --min-ai-share 0.2` keeps authors with at least 20 % of their topics in AI or
  Computer Vision. Default: keep all. Every team export works as input (they share the same fields);
  the broken JSON of `all_authors_by_subfield.json` is repaired while reading.
- `--name <name>` on both converters writes `data/unified/<name>.jsonl`, so several versions can sit
  side by side (e.g. `--name openalex_h12`, then `uv run overlap data/unified/dblp.jsonl data/unified/openalex_h12.jsonl`).

`data/` is git-ignored. Run `uv run pytest` for the tests.

## Integrated schema

One JSON object per line and researcher (`data/unified/schema.json` has the JSON Schema):

| Attribute | Type | DBLP | OpenAlex |
|---|---|---|---|
| `source`, `source_id` | string | `dblp`, person id (`56/953`) | `openalex`, author id (`A5023888391`) |
| `name` | string | first name of the person record, `0001` numbers removed | `display_name` |
| `name_variants` | list | other names of the person record | `display_name_alternatives` ("Last, First" flipped) |
| `orcid` | string | person record, else most frequent on its papers | `orcid` |
| `current_affiliation` | string | affiliation note without label | first last known institution |
| `country` | string | – | its country code |
| `homepage` | string | first non-profile URL | – |
| `paper_count` | integer | number of works | `works_count` |
| `first_publication_year`, `last_publication_year` | integer | from the works | from `counts_by_year` |
| `citation_count`, `h_index` | integer | – | `cited_by_count`, `summary_stats.h_index` |
| `works` | list of `{title, doi, year, venue}` | all papers of the person | `null` (exports contain no works) |

`null` means the source has no value. Fill rates per attribute are written to
`data/unified/<name>_profile.json`.

## Identity resolution

Identity resolution has two steps in `3_identity_resolution`, both provisional: blocking, then matching in the
stages of the lecture's process (WDI05, slide 21), one module each in `src/wdi/identity_resolution/`:

- **`blocking`** (`blocking.py`, [docs/report-notes/blocking.md](docs/report-notes/blocking.md)): candidate pairs
  of the OpenAlex seed (`openalex_recent_unified`) with DBLP and ORCID.
- **`similarity_metrics`**: the similarity of names, work titles, years and affiliation of every candidate pair
  (`<target>_similarities.parquet`).
- **`probing`**: the labelling pool (`<target>_labelling_pool.jsonl`), the candidate pairs to be labelled, with
  what the labeller reads of both records: random pairs, and corner cases by the metric extremes, by the borderline
  pairs of simple matching techniques (probes, explained in `probing.json`) and by today's iD rule. `scripts/label_pool.py` labels it with an LLM (headless Claude Code,
  outside Dagster; docs/adr/0002); its answers enter as the source `llm_labels`, people's checks as `label_checks`
  (`register_dataset`, with the probing version as input). People check on a shared page (`scripts/label_page.html`,
  its pairs from `scripts/label_page.py`): 100 random LLM-labelled pairs per target and every test pair where the LLM
  and the iD disagree, blind to both.
- **`gold_standard`**: from the labelling pool and its labels (a person's answer wins over the LLM's; unsure pairs
  are left out), the train and validation pairs of one `strategy` (`gold_standard.jsonl`: the random part and the
  `metric` or `boundary` corner cases, or `id_rule`, today's rule with iD labels), the shared test set
  (`test_set.jsonl`, the same for every strategy), and the iD labels and known pairs for the evaluation on all pairs.
  Reads no similarity metric; without an official `llm_labels` version (dev) it makes no version.
- **`combine_scores`**: every feature set with every matcher (a weighted rule, logistic regression, random forest,
  XGBoost), trained on train and compared on validation (`models.json`); the winner scores every pair
  (`<target>_scores.parquet`, with the pair ids and record positions).
- **`decide_matches`**: the threshold and the 1:1 selection with the best F1 on all pairs of the validation people
  make the correspondences (`correspondences.jsonl`, `decision.json`). Reads only `combine_scores` and
  `gold_standard`; `decision.json` keeps the models of `models.json` for the evaluation.
- **`matching_evaluation`**: the only reader of the test set. Reads `similarity_metrics`, `gold_standard` and
  `decide_matches`. `evaluation.json` holds every result per source, `hand_check.jsonl` correspondences of target
  records without an iD to check by hand (`same_person`).

Works are compared by title: DOIs are not used at all (course rule). The ORCID iD is never a matching attribute: only
blocking, probing and gold_standard read it, to pick and split pairs and as a second opinion on the label. Every person is in train, validation or test by a hash of the iD, the same in blocking and matching. The
options are in the sections of the same names in `config.yaml`. While `openalex_recent_unified` and `orcid_unified`
have no official version, select them in the same run: `prod/openalex_recent_unified`, `prod/orcid_unified`,
`prod/blocking` and the matching stages.

### Fusion cluster sizes

In Dagster, click **Reload definitions**, then find `dev/cluster_sizes` or `prod/cluster_sizes` under
**Data Fusion** in **Lineage**. Select the asset and materialize it directly. The materialization's
**record preview** shows the full distribution, and both report files are saved with the asset version.
The `run_pipeline` job excludes this asset. By default it reads inputs from the same run or official versions.
To report on an existing snapshot, open the asset's Launchpad and set `decision_version` to the full saved
`decide_matches` version ID. Dagster resolves the OpenAlex seed from that version's lineage and records both
input versions on the materialization. For example, select only `prod/cluster_sizes` and use this run config:

```yaml
ops:
  prod__cluster_sizes:
    config:
      decision_version: "prod/decide_matches@20261111-144853-0e7d2acf"
```

Use `openalex_recent.jsonl` from the same seed version that the `correspondences.jsonl` run used:

```bash
uv run python -m wdi.identity_resolution.cluster_sizes path/to/openalex_recent.jsonl \
  path/to/correspondences.jsonl --out-dir data/cluster_sizes
```

The script prints the distribution and writes `cluster_size_distribution.csv` and `clusters.jsonl`.
PyDI groups all OpenAlex seeds and their linked DBLP and ORCID records into connected components.
Unmatched OpenAlex seeds form singleton groups. `openalex_ids` lists the seeds in each group and
`shared_targets` identifies target records linked to multiple seeds. `openalex_id` is set for groups with exactly one seed.

## Overlap

`overlap` measures what the abstract describes, with the ORCID iD used only for checking:

- **Confirmed by ORCID iD:** researchers whose iD is in both files.
- **Name matching without ORCID:** exact normalised name or name variant; if several records share
  the name, the current affiliation must single one out, otherwise the record counts as ambiguous.
  Each name match is checked against the iDs (correct / wrong / unverified) to get its precision.
- **Estimated overlap** = confirmed + unverified name matches × precision.

Result for DBLP (17 Oct 2026 dump, 95,143) vs. the high-profile OpenAlex export
(`data/openalex/high_profile_ai_authors.json`, 32,649): 11,362 confirmed by ORCID, 15,541 name matches with a precision
of 73 %, estimated overlap 12,181.
