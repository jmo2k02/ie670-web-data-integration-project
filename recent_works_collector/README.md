# OpenAlex recent-works collector

A standalone project for task 1: collect recent publications for **all authors**
in an OpenAlex author export. It does not run the ORCID overlap experiment.
Python **3.11 or newer** is required; Conda is optional.

For the sampled ORCID comparison or the full-collection Markdown report, see the
separate [overlap-analysis README](../overlap_analysis/README.md). Collection,
resuming, teammate handoff, multiple API keys and author/works merging are covered
in this README.

The defaults are the last **10 years**, at most the **newest 50 publications**
per author. Filtering happens before the limit. Included types are `article`,
`conference-paper`, `review`, `book-chapter`, `data-paper`, and `software-paper`.
This retains papers describing data/software while excluding dataset and software
objects themselves. The request uses the OpenAlex core corpus. It does not impose
an AI-venue filter on these works: it collects eligible publications of the seed
authors. Titles, DOIs, dates, types and `primary_location` (source/venue information)
are saved; these fields may be missing in OpenAlex. PDFs are not downloaded.

## Install

From the repository's main folder, install this separate project into your active
Python environment:

```bash
python -m pip install -e ./recent_works_collector
```

Alternatively, copy this entire project directory anywhere, enter it, and run
`python -m pip install -e .`. The `-e` option installs an editable local project.
No imports from the parent project are needed.

Keep your keys in your own `.env`, in the order you want them used:

```dotenv
OPENALEX_API_KEYS="your_key_here,friend_one_key_here,friend_two_key_here"
```

Use keys whose owners have authorized you to use them. Duplicate keys are used
only once. The collector switches to the next key when the current key's daily
allowance is exhausted and retries the **same unfinished author**. It then keeps
using that next key. If every key is exhausted, it saves progress and exits with
code `2`; add available keys or wait for the allowance reset, then rerun against
the same output folder. No keys or key-position state are stored in that folder.
On restart, keys are checked in the configured order again, so reset or newly
added keys can be used. There is no automatic next-day restart or live `.env`
reload; stop and rerun after changing the key list.

The original single-key format also works:

```dotenv
OPENALEX_API_KEY=your_key_here
```

Within either the environment or the `.env` file, a nonempty `OPENALEX_API_KEYS`
takes precedence over `OPENALEX_API_KEY`. A nonempty setting in the environment
overrides the file, including an exported single key overriding a file's key list.
If your file changes seem ignored, check those exported variables. List values
must be comma-separated, with no empty entries or whitespace inside individual
keys. Credentials are sent in an authorization header and are not saved in
collection files or printed in progress messages; switching messages use only key
positions such as `2/3`.

## First batch: up to 10,000 new author results

Run this from the repository's main folder:

```bash
python recent_works_collector/run.py \
  --authors datasets/high_profile_ai_authors.json \
  --env-file .env \
  --output-dir outputs/recent_works_collection \
  --as-of 2026-10-25 \
  --max-new-authors 10000
```

For a small trial, replace `10000` with `5`. API requests consume your OpenAlex
allowance. A batch size is a stopping limit, not a promise that your allowance
will cover the whole batch.

To attempt **every remaining author**, omit `--max-new-authors` and any
`--start`/`--end` options. Multiple keys are used automatically; no extra CLI
option is needed. The date window and publication cap are unchanged by switching
keys. You may add, replace or reorder keys between runs without changing the
collection manifest or refetching completed authors.

The example freezes the inclusive window **2016-10-25 through 2026-10-25**.
An author with eight eligible works gets eight; an author with two hundred gets
the newest fifty. Authors with no eligible works are saved with `"works": []` and
count as completed. With no `--as-of`, the initial run uses your local date.

The input must be a JSON array with unique OpenAlex author `id` values. It is
streamed once and reduced to a small saved author index. Positions follow the
**original file order**, starting at **1**. Authors are not filtered by ORCID.

## Resume or hand over the next batch

Repeat this command, including after an interrupted or allowance-limited run:

```bash
python recent_works_collector/run.py \
  --output-dir outputs/recent_works_collection \
  --env-file .env \
  --max-new-authors 10000
```

Completed authors are skipped. Unfinished or failed authors are retried, so gaps
are not silently skipped. `--max-new-authors` counts **new successful results in
this run**, not previously saved authors. It does not mean a fixed source range.

To hand over to your friend:

1. Stop your run and copy the **entire collection folder**, including `authors/`,
   `manifest.json`, and `author_index.json`, plus this project's code.
2. Your friend installs this project, supplies **their own** `.env`, and runs the
   continuation command above against the copied folder.

They do not need the large original author export. Sharing only `checkpoint.json`
or the combined JSON is insufficient for resuming. Saved date cutoffs, publication
types and limits remain fixed. Conflicting options or a changed original input
are rejected; use another output folder to collect a different policy.

## Exact author ranges

For precisely the first 10,000 source authors:

```bash
python recent_works_collector/run.py \
  --authors datasets/high_profile_ai_authors.json --env-file .env \
  --output-dir outputs/recent_works_collection --as-of 2026-10-25 \
  --start 1 --end 10000
```

After copying that collection, your friend can select the next 10,000:

```bash
python recent_works_collector/run.py \
  --output-dir outputs/recent_works_collection --env-file .env \
  --start 10001 --end 20000
```

Both endpoints are inclusive. A requested range can be complete while the entire
collection is incomplete; `checkpoint.json` reports both. When using a range,
the script retries only gaps inside that range. Omit range options to fill all gaps.

Use **one active writer per collection folder**. A local operating-system lock
prevents duplicate local runs, but cloud synchronization does not provide a lock
across computers. For simultaneous work, use separate output folders and disjoint
ranges with the identical input and cutoff. To combine them after both stop, copy
the disjoint `authors/*.json` files into one collection and run `--export-only`.
Only files belonging to the same input and policy are accepted; preserve one full
manifest/index pair. Never overwrite another person's author result.

## Saved files and recovery

```text
recent_works_collection/
  manifest.json                   # frozen policy, checksums and collection ID
  author_index.json               # compact ordered identities, all input authors
  authors/A....json               # one durable result per completed author
  errors/A....json                # failed attempts; marked resolved on success
  checkpoint.json                 # counts, pending positions and run status
  summary.json                    # final summary of the latest run
  authors_with_recent_works.json  # combined JSON array of completed authors
```

Each author result includes `id`, `display_name`, `orcid`, `author_index`, `works`,
`recent_works_count`, `total_matching_recent_works`, cutoffs, fetch time and the
request filters. `total_matching_recent_works` is the API count **before** the cap;
`recent_works_count` is the number actually saved. Full original author attributes
are not duplicated; join to the original export by `id` when needed.

Each completed author is written atomically before the checkpoint advances.
Restart scans those result files, so it recovers even if the checkpoint was not
updated before a crash. A request interrupted before saving may need to be repeated.
The combined JSON is rebuilt at normal exit, a handled error, or Ctrl+C. After a
hard termination it may be stale; rebuild it without requests or a key:

```bash
python recent_works_collector/run.py \
  --output-dir outputs/recent_works_collection --export-only
```

Network/server problems and temporary rate limits are retried with backoff using
the same key. Only confirmed allowance exhaustion triggers switching keys;
exhausting all keys stops collection. Authentication failures (including an
invalid key), persistent temporary rate limits, rejected queries, or three
consecutive other errors also stop collection while retaining completed results.
Fix the cause and resume; there is no automatic next-day scheduling. Exit codes:
`0` for success/batch or range
completion/export, `2` for errors or unresolved request failures, `130` for Ctrl+C.

`python recent_works_collector/run.py --help` lists all options. After installation,
`openalex-recent-works` and `python -m openalex_recent_works` are also available;
their default `.env` and output locations are relative to the current directory.
Explicit `--authors`, `--env-file`, and `--output-dir` paths are always relative to
your current directory. `run.py` anchors its default locations to its own folder.

## Merge full author attributes with recent works

The collector's combined JSON contains compact identities and works. To preserve
**every original author attribute** and add the saved works, run this separate
merge command from the repository's main folder:

```bash
python recent_works_collector/merge_authors.py \
  --authors datasets/high_profile_ai_authors.json \
  --collection outputs/recent_works_collection \
  --output outputs/openalex_authors_with_recent_works.json
```

It creates one JSON array in original input order. Each original author object is
preserved, including `works_count`, topics, affiliations, identifiers and impact
statistics. Only `works` is added: the saved recent-publication list, including
valid empty lists. The number of collected works is `len(author["works"])`; the
original overall `works_count` stays unchanged. Collection metadata remain in the
existing collection folder and are not added to the merged author records.

This is an offline join by OpenAlex author ID: no API key, network requests, or
further downloads. The large combined works JSON is not required; results are read
from `authors/` one at a time. The script checks the input checksum, author identity,
saved collection policy, work counts, dates, types and ordering. It refuses to
overwrite any original attributes, existing output file, or file inside the
collection. Neither input is modified.

The destination becomes available only after a successful complete merge. An
error or Ctrl+C discards the temporary output. Rerun the same command after a
failed/interrupted attempt; the merge starts again from the beginning and does
not repeat any API calls. To generate another version after a successful run,
choose a new `--output` filename. Only the enriched JSON is written; final counts
are printed in the terminal. Expect a multi-gigabyte file, approximately 2–5
minutes on the current machine (an estimate), and progress messages every 5,000 authors.

The same functionality is available after installation with
`python -m openalex_recent_works.merge --authors ... --collection ... --output ...`.
All explicit paths are relative to the current directory. Exit codes are `0` for
success, `2` for errors and `130` for Ctrl+C.

## Development

From this standalone project directory:

```bash
python -m pip install -e '.[dev]'
python -m pytest
```

Tests use fake API responses and temporary files; they make no paid requests.
They cover filtering, API errors, atomic storage, interrupted runs, multi-key
switching, exhausted-key stops, resuming with added keys, credential redaction,
resuming gaps, copied-folder continuation, ranges and JSON export.

For the distinction between daily budgets and per-second rate limits, see the
[OpenAlex authentication documentation](https://help.openalex.org/api/authentication/).
