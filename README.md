# ie670-web-data-integration-project

AI researchers from DBLP and OpenAlex in one integrated schema (project abstract, Table 3),
plus the overlap between the two data sets.

## Layout

| Path | Content |
|---|---|
| `src/wdi/` | converters into the integrated schema (DBLP, OpenAlex) and the overlap check |
| `tests/` | pipeline tests (`uv run pytest`) |
| `notebooks/` | walk-throughs: 01 DBLP parsing and AI filter, 02 overlap, 03 integrated schema |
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

In the UI, **Lineage** shows every dataset: the sources (`dblp_dump`, `openalex_export`) and the stages computed
from them (`dblp_unified`, `openalex_unified`, `overlap`). **Materialize all** runs the stages; a stage whose
code, config and input versions match an existing version (made by anyone) reuses it within seconds.
Every run, by every teammate, is in the shared history.

| Job (Jobs page) | What it does |
|---|---|
| `run_pipeline` | all stages (same as Materialize all) |
| `refresh_dblp_dump` | fetch the current dump from dblp.org as a new version |
| `refresh_openalex_works` | fetch the works of the seed authors of the official export from the OpenAlex API (needs `OPENALEX_API_KEY`; ~26,000 requests for the high-profile export = 3 days of a free key's budget; resumes where it stopped; `max_authors` for a quick try) |
| `register_dataset` | upload files made elsewhere (an OpenAlex export, a MapForce output) as a new version |
| `promote_version` | make a version official; stages and notebooks read official versions |
| `compare_versions` | report on two or more versions: config, input versions, metrics, changed records |
| `pull_official` | download the official versions into `data/` (also `uv run wdi-pull`) |

Every version is kept in the bucket (`versions/<dataset>/<version>/`) with the config, input versions, git
commit and metrics it was made with. Promotion needs committed and pushed code. Shift-click **Materialize**
to change the config for one run. To add a stage: [docs/adding-a-stage.md](docs/adding-a-stage.md); the
design and its reasons: [docs/pipeline-design.md](docs/pipeline-design.md).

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
