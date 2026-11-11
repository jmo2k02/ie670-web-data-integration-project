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
