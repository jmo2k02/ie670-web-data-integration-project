# OpenAlex–ORCID overlap analysis

This folder is an independently installable Python 3.11+ project containing the
sampled pilot and full-collection Markdown report mode. Its packaging settings
are in `overlap_analysis/pyproject.toml`.

**Run the commands below from the repository's main folder**, which contains
`run.py`, `tests/`, and `datasets/`. Install this analysis package with
`python -m pip install -e ./overlap_analysis`. The shared Dagster/S3 pipeline has
its own root project configuration and requires Python 3.12+; the standalone
analysis and recent-works collector can still use Python 3.11.

For task 1 (collect recent works for the full author dataset with resumable batches
and teammate handoff), use the separate [recent-works collector](../recent_works_collector/README.md).

This project tests whether recent OpenAlex publications provide useful evidence
for matching researchers to the profiles in the existing ORCID export. It is a
Phase I feasibility experiment, not a finished identity-resolution system.

## Full collection: Markdown report only

Once the separate recent-works collector has finished, analyze its existing files
against the local ORCID export:

```bash
python run.py \
  --works-collection outputs/recent_works_collection \
  --limits 5 10 20 50 \
  --output-dir outputs/orcid_openalex_overlap_full
```

This mode compares **every eligible unambiguous reference pair**, rather than a
200-author sample. It makes **no API requests**, needs no key, and writes only:

```text
outputs/orcid_openalex_overlap_full/report.md
```

No new publication dataset, CSV, JSON summary, or cache is created. The script
reads one saved author record at a time from `authors/`, streams the original
OpenAlex and ORCID exports, and keeps compact metrics and a DOI index in memory.
The combined multi-gigabyte `authors_with_recent_works.json` is not needed.

The report includes the 5/10/20/50 prefix comparison and detailed title analysis:

- Independent exact normalized title overlap: at least one/two shared titles,
  rates among all compared pairs and among pairs with usable titles in both sources.
- Author pairs with both DOI and title overlap, DOI overlap only, title overlap
  only, or neither. Among DOI-overlap pairs, how many also share titles somewhere
  in their publication lists.
- Title agreement for **the same DOI**: agree, differ, or missing titles in
  OpenAlex, ORCID, or both. Duplicated DOI records are grouped, and any shared
  normalized title variant counts as agreement. The denominator is shared
  author–DOI groups, not globally distinct publications or author pairs.
- Missing/unusable titles, null/blank values, duplicate title entries, unique
  titles per author, title fill rates, and authors without usable title evidence.
- Name similarity combined with one/two shared titles. The default name threshold
  is 0.8 and can be changed with `--name-threshold`; no DOI equality is required.
- Existing DOI metrics, missing-works/DOI breakdowns, DOI-sharing similar-name
  competitors, bounded title/disagreement examples, collection settings, fetch
  timestamps, and source checksums.

The same title metrics also appear in pilot reports and their CSV/JSON outputs.
Title normalization decodes HTML entities, applies Unicode NFKC and case folding,
replaces non-alphanumeric characters with spaces, and collapses whitespace.
Accents and word order are preserved. This is **exact normalized matching**, not
fuzzy title similarity; missing titles never match. The first k works are selected
before filtering missing titles, without replacement by older works.

DOI and ORCID are identifiers used for evaluation. They are **not features** in
the name-plus-title evidence counts. Reference pairs still use unambiguous shared
ORCID IDs as weak evaluation labels, so results describe that subset. This is
evidence coverage, not a complete author matcher or a precision/recall evaluation.
Legacy competitor counts use DOI sharing and do not measure title-based ambiguity.

To keep the earlier report and generate the extended version separately:

```bash
conda run --no-capture-output -n env3.11 python run.py \
  --works-collection outputs/recent_works_collection \
  --limits 5 10 20 50 \
  --output-dir outputs/orcid_openalex_title_overlap_full
```

The output is `outputs/orcid_openalex_title_overlap_full/report.md`. Using `python`
from any environment with this package installed works too; Conda is optional.

The dates and publication scope come from the saved collection. Omit
`--sample-size`, `--as-of`, and `--years`; an explicitly conflicting date/window or
a work limit larger than the saved cap is rejected. Missing or invalid author
files abort report generation, so run this after collection has finished. Existing
reports are replaced only after successful analysis. The collection is not modified.
Use `--openalex` and `--orcid` if the original source exports are elsewhere; the
OpenAlex source must match the checksum recorded by the collector.

Without `--works-collection`, the existing pilot commands below retain their
sampling, API/cache behavior and full evidence outputs.

## Run

Use **Python 3.11 or newer**. The project works in a standard virtual environment,
Conda environment, or another Python environment; no particular environment name
or Conda installation is required.

From the project folder, install it into your active environment and run:

```bash
python -m pip install -e ./overlap_analysis
python run.py
```

The default run samples **200 distinct reference pairs**, collects publications
from the **last ten years**, and keeps at most the **latest fifty per author**.
It compares prefixes of **5, 10, 20 and 50**, using fewer records when the window
contains fewer publications. Results go to `outputs/orcid_openalex_overlap_10y_50/`.

For example, using a fixed cutoff date:

```bash
python run.py --sample-size 200 --seed 42 --as-of 2026-10-25 \
  --years 10 --limits 5 10 20 50
```

This uses the inclusive date window **2016-10-25 through 2026-10-25**. A researcher
with eight eligible publications returns eight; a researcher with two hundred
returns the newest fifty. Work-type filtering is also applied before the limit.
The minimum date for a February 29 cutoff is February 28 if the destination year
is not a leap year.

To reproduce the earlier fifty-publication experiment **without a year window**:

```bash
python run.py --sample-size 200 --seed 42 --as-of 2026-10-25 \
  --years 0 --limits 5 10 20 50 --output-dir outputs/orcid_openalex_overlap_50
```

Installation reads the dependencies (`requests` and `ijson`) and the minimum
Python version from `overlap_analysis/pyproject.toml`. Always use `python -m pip` so packages are
installed for the same interpreter that runs the script.

## Optional: create a virtual environment

If you already have a Python 3.11+ environment, you can keep using it. Otherwise,
create one from the project folder using a Python 3.11+ interpreter:

```bash
python -m venv .venv
```

Activate it on macOS/Linux:

```bash
source .venv/bin/activate
```

Or in Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

Then install and run using the commands above. If you prefer Conda, activate any
environment containing Python 3.11+ and use the same installation/run commands.

## Local data and API key

The two expected local input files are:

- `datasets/high_profile_ai_authors.json`
- `datasets/orcid_ai_researchers_dataset.json`

The datasets are excluded from Git. Collaborators need to obtain them separately
and place them in `datasets/`, or provide their locations with `--openalex` and
`--orcid`.

Each collaborator should create a local `.env` based on `.env.example` and set
their own key. Keep an existing `.env` if it is already configured. The file is
ignored by Git:

```dotenv
OPENALEX_API_KEY=your-key-here
```

Quoted values and `export OPENALEX_API_KEY=...` are also supported. An existing
`OPENALEX_API_KEY` environment variable takes precedence. This loader reads only
that variable; it does not perform shell expansion or execute `.env` contents.
The real `.env` is never modified. No ORCID API key is needed.

## First try five authors

```bash
python run.py --sample-size 5 --as-of 2026-10-25 --output-dir outputs/pilot_5_10y_50
```

Keep the same `--seed` and input files to repeat the sample. The date is an
inclusive upper publication cutoff. `--years` sets the lower date boundary
relative to that cutoff. Omit `--as-of` to use the local date when the command starts.

## What the experiment does

1. Streams both complete input arrays. It retains compact identity metadata,
   rather than loading the full JSON documents into memory.
2. Finds IDs present as a primary ORCID in OpenAlex and as an ORCID record locally.
   IDs associated with multiple records in either source are excluded from the
   reference sampling frame and counted in the population statistics. Empty
   ORCID publication lists remain eligible.
3. Uniformly samples eligible pairs using a fixed seed, default `42`. ORCID
   agreement establishes **weak evaluation labels**, not an author-matching
   feature. Multiple observed ORCIDs are flagged for review.
4. Queries the OpenAlex **Works API**, using the OpenAlex author ID. It filters
   work types and inclusive publication-date window **on the server**, sorts by
   publication date descending, and requests only the fields needed for this study.
   Compatible cached fifty-work lists can also be filtered locally without API calls.
5. Compares the first 5/10/20/50 publication records within the window against the author's **entire
   saved ORCID works list**. Prefixes are chosen before DOI filtering, so missing
   DOIs do not get replaced with older publications to inflate coverage.
6. Normalizes DOI resolver URLs, `doi:` prefixes and letter case; deduplicates
   within each list; and reports exact DOI intersection counts. Exact normalized
   title overlap is separate supplementary evidence.
7. Scans all local ORCID profiles for the sampled OpenAlex DOIs, then lists
   similarly named alternatives. Coauthors can share one or several papers, so
   publication overlap alone does not establish identity.

Publications are collected across all venues and topics. Selecting AI researchers
and filtering their publication lists are separate steps. This script uses your
existing OpenAlex author population; it does not redefine the seed.

## Publication scope

The configured allow-list is:

```text
article, conference-paper, review, book-chapter, data-paper, software-paper
```

`data-paper` and `software-paper` are scholarly papers describing data/software.
The artifacts `dataset` and `software`, as well as supplementary materials and
paratext, are excluded. Preprints are excluded for this initial paper-focused
comparison. These types approximate the journal/conference scope discussed with
the group; they are not a claim to reproduce an undocumented DBLP extraction
filter exactly. OpenAlex's newer type labels are still being rolled out.

The request uses `corpus=core`. The core still contains datasets; the type filter
is what excludes those artifacts. No full-text PDFs are downloaded.

## Outputs

| File | Contents |
|---|---|
| `report.md` | Short report with results, denominators, method and limitations |
| `summary.json` | Aggregate metrics for each prefix and population/exclusion counts |
| `per_author.csv` | One row per sampled author and prefix, including missing-data counts |
| `publications.csv` | Retrieved publications, normalized DOIs, and counterpart-overlap flags |
| `candidate_pairs.csv` | Expected counterparts and similarly named DOI-sharing alternatives |
| `review_cases.csv` | Up to five examples per category for manual inspection |
| `sample_pairs.csv` | Reproducible reference-pair sample |
| `openalex_works.jsonl` | Reusable retrieved OpenAlex publication lists, grouped by author |
| `manifest.json` | Input SHA-256 hashes, exact sample, cutoff, types and retrieval provenance |

`publications.csv` includes boolean comparison flags; `openalex_works.jsonl`
contains the collected author IDs and works without expected ORCID labels.
`candidate_pairs.csv` uses `same_orcid` as a reference-label indicator; a different
ORCID is not automatically a verified nonmatch.

Counts of shared DOIs use sets, so repeated ORCID entries cannot inflate overlap.
The report gives rates over successful retrievals and over DOI-usable pairs;
`summary.json` also records the rate over the complete sample. Failed retrievals
have blank overlap values, never artificial zero-overlap values. Valid responses
containing zero publications are successful retrievals. Missing OpenAlex works or
DOIs are counted explicitly among successful retrievals. The headline zero-overlap
count uses only DOI-usable pairs; the JSON also preserves the broader count over
all successful responses.

The name screen defaults to `0.8`. It uses the best SequenceMatcher similarity
between normalized name variants after accent folding and token sorting. This
is a review aid, not a trained or validated decision threshold. Inspect the
candidate table before drawing conclusions about matching accuracy.

## Cache, resume and offline analysis

Successful responses are cached under `cache/openalex/`. Re-running an identical
request reuses the cache and retries failed or unattempted authors. Authentication
or budget failures stop collection; three consecutive network/server failures
also stop it. Partial outputs are still written, with a nonzero exit code.

The cache identity includes author ID, work types, number of requested works,
corpus and both date boundaries. **Use the same `--as-of` date and `--years`
when resuming across days.**
The fetched timestamps are saved so cache reuse does not pretend to be a fresh
retrieval. To deliberately refresh data, use another cache directory.

When an older, unrestricted newest-first list has the same author, upper cutoff,
types, corpus and cap, the script can filter it to the requested date window.
That is equivalent to filtering before taking the latest N records. The derived
cache retains the original query and retrieval timestamp; reports count these
cases explicitly. The `total_matching_openalex_publications` field is left blank
if the cached capped response cannot establish the uncapped date-window total.

To recompute reports without any API calls or key:

```bash
python run.py --sample-size 5 --as-of 2026-10-25 \
  --output-dir outputs/pilot_5_10y_50_offline --offline
```

Offline mode needs matching input files, seed, limits and date settings, or a
compatible unrestricted cache that can be narrowed to the requested window.
Missing cache entries are reported as incomplete retrievals. The source files
still need to be streamed for the comparison and competitor scan.

## Other options

```bash
python run.py --help
python run.py --sample-size 200 --seed 42 --as-of 2026-10-25
python run.py --years 5 --limits 5 10 20 50
python run.py --years 10 --limits 5 10 20 100
python run.py --years 0 --limits 5 10 20 50
```

One request retrieves up to the largest prefix (maximum 100), after date and type
filtering. `--limits` sets publication-count caps; `--years` independently sets the
rolling calendar window. Use `--years 0` to disable the lower date bound.
By default, output folders include both the window and cap, such as
`outputs/orcid_openalex_overlap_5y_50/`. Set `--output-dir` for a custom location.
Alternative dataset paths are
accepted via `--openalex` and `--orcid`; use `--output-dir` and `--cache-dir` to
keep separate experiments.

When using `run.py`, default paths are anchored to the folder containing that
script, so `python /absolute/path/to/run.py` also works from another working
directory. When using the installed `openalex-orcid-overlap` command or
`python -m overlap_analysis`, defaults refer to the current working directory.
Run those commands from a workspace containing `datasets/` and `.env`.
Explicit path arguments are resolved relative to the current working directory.

All three entry points accept the same experiment options:

```bash
python run.py --help
python -m overlap_analysis --help
openalex-orcid-overlap --help
```

## Tests

```bash
python -m pip install -e "./overlap_analysis[dev]"
python -m pytest -c overlap_analysis/pyproject.toml \
  tests/test_client.py tests/test_collection_report.py \
  tests/test_core.py tests/test_overlap_pipeline.py
```

The analysis test configuration selects only the four overlap-analysis test
modules, including `tests/test_overlap_pipeline.py`. To run the separate shared
pipeline tests, follow the root README's Python 3.12/uv and local test-stack setup.

Tests use small controlled datasets and fake HTTP responses; they do not consume
the OpenAlex allowance. They cover normalization, sampling, missing-data
denominators, coauthor ambiguity, retry behavior, safe authentication, cache
reuse, offline execution, and report generation.

The development extra also includes Ruff for optional development checks.

## Interpretation

This is **evidence availability**, not final matching accuracy or a manually
verified gold standard. The eligible population already has ORCID IDs in both
sources, so it is not representative of researchers without ORCID. The ORCID
export may be incomplete or stale and has no per-work date/type fields. Its
entire saved works list is used as comparison material; OpenAlex filtering
defines the publications under study. Work-type classification and preprint /
published DOI differences can affect overlap. Inspect the provided review cases.

The script makes read-only metadata API requests. Its key is sent in an
authorization header, never a URL, and is excluded from caches, reports and
error messages. `.env`, raw datasets, caches, outputs, Python build products and
local caches are ignored by Git. No Git operations are performed by the script.

## OpenAlex documentation

- [Work types](https://help.openalex.org/data/work-types/)
- [Filtering](https://help.openalex.org/api/filtering/)
- [Sorting](https://help.openalex.org/api/sorting/)
- [Authentication and allowance](https://help.openalex.org/api/authentication/)
