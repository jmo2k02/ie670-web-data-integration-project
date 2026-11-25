# Blocking

The `blocking` stage (`src/wdi/identity_resolution/blocking.py`) builds candidate pairs for OpenAlex to DBLP and
OpenAlex to ORCID from the translated Researcher records: `openalex_recent_unified` (the OpenAlex seed) against `dblp_unified` and
`orcid_unified`. Blocking is the first step of identity resolution; a candidate pair is a record pair to score in the second, matching. Without an `orcid_unified`
version (it has no official one yet, and dev has no ORCID sample), only DBLP is blocked.

## Run

Materialize `dev/blocking` first, then `prod/blocking`. While `openalex_recent_unified` and `orcid_unified` have no
official version, select them in the same run: `prod/openalex_recent_unified`, `prod/orcid_unified`,
`prod/blocking`. The settings are in the `blocking` section of `config.yaml`. Tests: `tests/test_blocking.py`.

## Blocking and selection

1. Normalize names and aliases with Unicode case folding and accent folding. Generate a surname-plus-first-initial
   key in both name orders to account for reversed names.
2. Add exact normalized publication titles of at least four tokens (`min_title_tokens`) when the title occurs for at
   most 30 records across both sources (`title_cap`). Counts are per distinct researcher ID.
3. Try an additional route for shared name tokens that occur for at most 180 records across both sources
   (`token_cap`).

PyDI's `StandardBlocker` generates pairs within each route. Configuration 1 uses the first route, configuration 2
adds publication titles, and configuration 3 adds rare name tokens. The code chooses the configuration with the
fewest candidate pairs that retains over 97% of validation references (`target_pair_completeness`). If none
qualifies, it chooses the best completeness and breaks ties by candidate count. The held-out test evaluates only the
selected configuration.

## Evaluation and input quality

ORCID agreement supplies weak positive reference pairs when the checksum-valid identifier appears once in each
source. Shared ORCID groups with multiple records are excluded from reference construction. ORCID and DOI values are
excluded from blocking keys. The deterministic 60/20/20 split uses the ORCID value (`split_seed`) so the same
labeled person stays in one split across both comparisons, and in matching.

Pair completeness is retained positive references divided by all positive references in the split, including
positives missed by every route. Reduction ratio is one minus the number of distinct candidate pairs divided by all
possible left-to-right pairs across the audited inputs. These are blocking measures. Matcher precision, recall, and
F1 come later.

Identical repeated rows with the same source ID count once. IDs with conflicting rows and rows without a usable ID
are excluded. A record without a name can enter a title block. ORCID reference metrics apply to the ORCID-labeled
subset. Use the review queue to build the manually verified labels described in the exercise, including difficult
cases and records without independent reference labels where practical.

## Output files

- `blocking.json` records input hashes, data-quality counts, all validation configurations, selected test results,
  and timing and block diagnostics.
- `openalex_dblp_candidate_pairs.csv` and `openalex_orcid_candidate_pairs.csv` each contain one row per distinct
  pair and the routes that retained it. `id1` is the OpenAlex `source_id`, `id2` the target source's `source_id`.
  The `blocking_keys` column is a JSON array of the shared keys from the selected routes, for example `["wang|x"]`.
  `wdi.identity_resolution.blocking.candidate_pairs(path)` reads the pair IDs.
- `openalex_<target>_reference_pairs.csv` lists weak positive references, splits, and which survived blocking.
- `openalex_<target>_review_queue.csv` contains sampled reference pairs, missed references, plausible lookalikes,
  and random cases. Empty label cells are ready for manual review. A different ORCID is a cue to inspect a pair.

## Handoff to the next stages

- **Matching.** Joins the candidate pairs to the same input versions this stage read, and uses the same
  ORCID split.
- **Test-set creation.** Combine the review queues with a sample of high-scoring, borderline, and rejected pairs
  from the matcher. Include manually checked matches missed by blocking for end-to-end recall. Label pairs
  independently of the matcher's decision, freeze the test set, and tune attributes or thresholds on validation.
  Record the matcher configuration with its scores and predictions so the experiment is reproducible.

## Results of the first local run

Run before the stage existed, on `prod/openalex_recent_unified@20261104-164833-31b835db`,
`prod/dblp_unified@20261025-153732-b95a21c0` and `prod/orcid_unified@20261104-190725-bdf4f0c0`:

| Comparison | Validation-selected blocker | Candidate pairs | Held-out ORCID references retained | Pair completeness | Reduction ratio |
|---|---|---:|---:|---:|---:|
| OpenAlex to DBLP | Surname + first initial in both name orders | 1,474,867 | 2,271 / 2,271 | 100.00% | 99.9526% |
| OpenAlex to ORCID | Surname + first initial in both name orders | 398,501 | 6,458 / 6,559 | 98.46% | 99.9626% |

For OpenAlex to DBLP the other configurations added candidates with identical validation completeness. For OpenAlex
to ORCID, adding titles raised validation completeness from 98.58% to 99.32% and increased candidates from 398,501
to 554,898. Adding rare name tokens raised validation completeness to 99.80% with 1,323,058 candidates. The
surname-plus-initial route met the validation target with the fewest candidates for both comparisons.

The ORCID input contained three byte-identical duplicate rows, which were collapsed, and 77 remaining records with
neither a usable name nor alias. Some spot-checked misses came from mononyms, reordered initials, and sparse
profiles. The selected ORCID configuration missed 101 held-out reference pairs, so those cases are available for
review.

28 pair assessments from inspection of the local records, including unresolved cases, were recorded in two
`spot_review.csv` files of that local run. This small audit is separate from the measured ORCID reference results
and from the instructor's full manually verified gold standard.

## Comparing StandardBlocker and SortedNeighbourhoodBlocker

Run the standalone experiment with the three unified JSONL snapshots:

```bash
uv run python -m wdi.identity_resolution.blocking_experiment \
  --seed path/to/openalex_recent.jsonl --dblp path/to/dblp.jsonl \
  --orcid path/to/orcid.jsonl --out-dir outputs/blocking/comparison
```

Both PyDI blockers start with the same surname and first-initial keys, including aliases and both name
orders. The experiment also scores both cumulative StandardBlocker configurations that add shared titles
and rare name tokens. Each additional route contributes its own candidate pairs to the union.
For sorted neighbourhood, PyDI sorts the combined key rows and scans up to 5, 15, or 30 rows ahead from
each row. Rows from opposite sources yield candidate pairs. Aliases can give a researcher multiple rows.
The experiment selects the window on validation using the existing pair-completeness and candidate-count
rule. It tunes the weighted rule's threshold on validation with the surname-and-initial baseline and uses
that threshold and greedy one-to-one selection for all configurations on the same target.

`comparison.csv` contains the final comparison. `comparison.json` also records input hashes, the validation
window sweep, matcher settings and held-out reference counts. Blocking time includes candidate generation,
deduplication, and preparation of any additional blocking keys. Total runtime adds scoring and final
selection. The timers exclude shared input preparation and parameter selection. End-to-end recall counts reference pairs missed during blocking as
false negatives. Precision uses the ORCID-verifiable pairs, with unverified test predictions reported separately.

The comparison reused the three full snapshots listed above and tried windows of 5, 15, and 30.
Validation selected window 30 for DBLP and 15 for ORCID. The fixed matcher thresholds were 0.7 and 0.2,
respectively. All four rows for each target used the same threshold.

| Target | Blocker | Keys | Candidates | Test pair completeness | Reduction ratio | Blocking time (s) | Total time (s) | Correspondences | Test P / R / F1 |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| DBLP | Standard | Surname + initial | 1,474,867 | 100.00% | 99.9526% | 3.56 | 12.33 | 12,452 | 94.29% / 98.90% / 96.54% |
| DBLP | Standard | Add shared titles | 1,925,766 | 100.00% | 99.9381% | 14.60 | 25.95 | 12,287 | 90.06% / 94.14% / 92.06% |
| DBLP | Standard | Add titles and rare tokens | 2,905,516 | 100.00% | 99.9066% | 18.10 | 36.66 | 12,287 | 90.06% / 94.14% / 92.06% |
| DBLP | Sorted neighbourhood, 30 | Surname + initial | 3,144,765 | 97.49% | 99.8989% | 7.07 | 30.59 | 12,170 | 94.24% / 96.48% / 95.34% |
| ORCID | Standard | Surname + initial | 398,501 | 98.46% | 99.9626% | 1.50 | 9.63 | 32,083 | 98.73% / 97.23% / 97.97% |
| ORCID | Standard | Add shared titles | 554,898 | 99.28% | 99.9479% | 10.74 | 21.24 | 32,023 | 96.79% / 94.83% / 95.80% |
| ORCID | Standard | Add titles and rare tokens | 1,323,058 | 99.70% | 99.8757% | 13.57 | 38.42 | 32,203 | 96.16% / 94.80% / 95.48% |
| ORCID | Sorted neighbourhood, 15 | Surname + initial | 1,012,049 | 97.73% | 99.9049% | 2.45 | 20.82 | 31,989 | 97.86% / 96.14% / 96.99% |

The surname-and-initial StandardBlocker had the highest final F1, the fewest candidates and the lowest
total runtime for both targets. For ORCID, adding titles and rare tokens retained 81 more test reference
pairs at the blocking stage but yielded 159 fewer true positives after matching. These timings are from
one local run using PyDI 0.2.1 and pandas 2.2.3. The underlying results are in
`outputs/blocking/all-key-configurations/`.
