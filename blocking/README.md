# Local PyDI blocking

This experiment builds candidate pairs for OpenAlex to DBLP and OpenAlex to ORCID using the translated Researcher records downloaded under `data/blocking-inputs/prod`. It uses the OpenAlex seed for both comparisons. A candidate pair is a record pair to score in the next project step.

## Reproduce

From the repository root, use Python 3.12 with `uma-pydi==0.2.1` installed in your environment. The three expected input paths are pinned in [`run.py`](run.py). You can pass `--input-dir` to use the same layout under a different local directory.

- [`records.py`](records.py) reads the translated records and creates reference splits.
- [`candidates.py`](candidates.py) generates, evaluates, and exports candidate pairs.
- [`run.py`](run.py) runs both comparisons and writes metrics and review queues.

```bash
python -B -m unittest discover -s blocking/tests
python -B -m blocking --output-dir outputs/blocking/new-run
```

Use a new output directory for each run. Inputs under `data/` and results under `outputs/` are ignored by the repository. The script streams the local inputs, records their SHA-256 hashes, and uses a temporary local SQLite database to deduplicate the PyDI batches.

## Blocking and selection

1. Normalize names and aliases with Unicode case folding and accent folding. Generate a surname-plus-first-initial key in both name orders to account for reversed names.
2. Add exact normalized publication titles of at least four tokens when the title occurs for at most 30 records across both sources. Counts are per distinct researcher ID.
3. Try an additional route for shared name tokens that occur for at most 180 records across both sources.

PyDI's `StandardBlocker` generates pairs within each route. Configuration 1 uses the first route, configuration 2 adds publication titles, and configuration 3 adds rare name tokens. The code chooses the configuration with the fewest candidate pairs that retains over 97% of validation references. If none qualifies, it chooses the best completeness and breaks ties by candidate count. The held-out test evaluates only the selected configuration.

## Evaluation and input quality

ORCID agreement supplies weak positive reference pairs when the checksum-valid identifier appears once in each source. Shared ORCID groups with multiple records are excluded from reference construction. ORCID and DOI values are excluded from blocking keys. The deterministic 60/20/20 split uses the ORCID value so the same labeled person stays in one split across both comparisons.

Pair completeness is retained positive references divided by all positive references in the split, including positives missed by every route. Reduction ratio is one minus the number of distinct candidate pairs divided by all possible left-to-right pairs across the audited inputs. These are blocking measures. Matcher precision, recall, and F1 come later.

Identical repeated rows with the same source ID count once. IDs with conflicting rows and rows without a usable ID are excluded. A record without a name can enter a title block. ORCID reference metrics apply to the ORCID-labeled subset. Use the review queue to build the manually verified labels described in the exercise, including difficult cases and records without independent reference labels where practical.

## Output files

- `metrics.json` records input versions and hashes, data-quality counts, all validation configurations, selected test results, and timing and block diagnostics.
- `openalex_dblp_candidate_pairs.csv` and `openalex_orcid_candidate_pairs.csv` each contain one row per distinct pair and the routes that retained it. The `blocking_keys` column is a JSON array of the shared keys from the selected routes, for example `["wang|x"]`.
- `orcid_reference_pairs.csv` lists weak positive references, splits, and which survived blocking.
- `manual_review_queue.csv` contains sampled reference pairs, missed references, plausible lookalikes, and random cases. Empty label cells are ready for manual review. A different ORCID is a cue to inspect a pair.

## Handoff to the next stages

- **Entity matching.** In each candidate CSV, `id1` is the OpenAlex `source_id` and `id2` is the target source's `source_id`. Join them to the same input versions recorded in `metrics.json`. Keep one record per ID using the input audit policy above. A matcher can read the pair IDs with `pandas.read_csv(path, usecols=["id1", "id2"], dtype=str)`. The route and key columns are available for debugging.
- **Dagster.** The prod candidate assets accept CSV snapshots from the local run. Follow the registration steps below. To run blocking inside Dagster later, a [stage adapter](../docs/adding-a-stage.md) would use stage-resolved input versions, with PyDI installed in the Dagster runtime and the blocking code covered by stage fingerprints.
- **Test-set creation.** Combine the review queues with a sample of high-scoring, borderline, and rejected pairs from the matcher. Include manually checked matches missed by blocking for end-to-end recall. Label pairs independently of the matcher's decision, freeze the test set, and tune attributes or thresholds on validation. Record the matcher configuration with its scores and predictions so the experiment is reproducible.

## Register the candidate CSVs in Dagster

1. Open [local Dagster](http://127.0.0.1:3000). In **Deployment → Code locations**, reload **prod** so the two candidate assets appear.
2. Open **Jobs → prod → register_dataset → Launchpad**. Replace the example config with the first block below. Click **Launch Run**, wait for **Succeeded**, and copy the exact version ID from the run log.
3. Return to the same Launchpad and repeat with the second block. Share both version IDs with the person doing entity matching.

**OpenAlex–DBLP**

```yaml
ops:
  register_dataset_op:
    config:
      dataset: openalex_dblp_candidates
      files:
        openalex_dblp_candidate_pairs.csv: outputs/blocking/results/openalex_dblp/openalex_dblp_candidate_pairs.csv
      origin: "Local PyDI blocking using surname and first initial in both name orders"
      inputs:
        prod/openalex_recent_unified: "prod/openalex_recent_unified@20261104-164833-31b835db"
        prod/dblp_unified: "prod/dblp_unified@20261025-153732-b95a21c0"
```

**OpenAlex–ORCID**

```yaml
ops:
  register_dataset_op:
    config:
      dataset: openalex_orcid_candidates
      files:
        openalex_orcid_candidate_pairs.csv: outputs/blocking/results/openalex_orcid/openalex_orcid_candidate_pairs.csv
      origin: "Local PyDI blocking using surname and first initial in both name orders"
      inputs:
        prod/openalex_recent_unified: "prod/openalex_recent_unified@20261104-164833-31b835db"
        prod/orcid_unified: "prod/orcid_unified@20261104-190725-bdf4f0c0"
```

These configs refer to the pinned inputs in this report. For another run, use its output paths and exact input versions. Your teammate can load a registered file by passing its exact version ID and filename to `wdi.datasets.path()`, then reading the CSV with pandas. Registration creates a shared version. Promotion is a separate action with upstream version checks.

## Results on the downloaded versions

| Comparison | Validation-selected blocker | Candidate pairs | Held-out ORCID references retained | Pair completeness | Reduction ratio |
|---|---|---:|---:|---:|---:|
| OpenAlex to DBLP | Surname + first initial in both name orders | 1,474,867 | 2,271 / 2,271 | 100.00% | 99.9526% |
| OpenAlex to ORCID | Surname + first initial in both name orders | 398,501 | 6,458 / 6,559 | 98.46% | 99.9626% |

For OpenAlex to DBLP the other configurations added candidates with identical validation completeness. For OpenAlex to ORCID, adding titles raised validation completeness from 98.58% to 99.32% and increased candidates from 398,501 to 554,898. Adding rare name tokens raised validation completeness to 99.80% with 1,323,058 candidates. The surname-plus-initial route met the validation target with the fewest candidates for both comparisons.

The ORCID input contained three byte-identical duplicate rows, which were collapsed, and 77 remaining records with neither a usable name nor alias. Some spot-checked misses came from mononyms, reordered initials, and sparse profiles. The selected ORCID configuration missed 101 held-out reference pairs, so those cases are available for review.

The two `spot_review.csv` files in `outputs/blocking/results-previous/` record 28 pair assessments from inspection of the local records, including unresolved cases. The fresh run regenerated the review queues. This small audit is separate from the measured ORCID reference results and from the instructor's full manually verified gold standard. Review queues contain at least 300 suggested cases per split and source comparison.
