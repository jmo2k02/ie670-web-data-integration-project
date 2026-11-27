# Robustness to newer source data

Plan: `docs/plans/robustness-experiment.md`. Run 2026-11-27 (night), stage `robustness`
(`src/wdi/robustness.py`), version `prod/robustness@20261127-013028-b2053f9e` (commit `4bad6be`, clean).

Question: if we run identity resolution and fusion again on newer DBLP and ORCID data, with the same OpenAlex seed,
the same labels and the same code, how much does the result change, and is every change explained?

## Setup

| | Baseline (old) | Refreshed (new) |
|---|---|---|
| DBLP | `prod/dblp_dump@20261025-152718-82cacf56`, dump of 2026-10-23 | `prod/dblp_dump@20261127-002612-15f876b1`, dump of 2026-11-25 (Last-Modified of dblp.xml.gz) |
| ORCID | `prod/orcid_export@20261031-232034-70958a21`, registered 2026-10-31 (Simon's scripts) | `prod/orcid_export@20261127-002926-f690f698`, made by `to_export()` from `prod/orcid_records@20261126-125600-ea29f82f` (fetched 2026-11-26) |
| OpenAlex seed | `prod/openalex_recent_unified@20261101-134544-d57c7d64` | the same |
| Labels | `prod/gold_standard@20261127-002302-125bf67c` (all splits, by `pair_id`) | the same |
| Code | commit `4bad6be` | the same (dblp.py, orcid.py, blocking, similarity metrics unchanged since the baseline versions were made) |

Baseline = prod run `125bf67c` (commit `a9c16cf` of `feat/datafusion`, clean), official since 2026-11-27:
`gold_standard@20261127-002302`, `combine_scores@20261127-002403`, `decide_matches@20261127-003442`,
`matching_evaluation@20261127-003604`, `data_fusion@20261127-003642` (all `-125bf67c`). It read the fully
hand-labelled test set `prod/label_checks@20261125-211345-9e652592`, promoted for it. Checks before promoting, against
run `865e861c`: same train/validation pairs and labels (965), same winner, hyperparameters and threshold per target,
byte-identical `correspondences.jsonl` (DBLP 12,294, ORCID 31,431), byte-identical fused authors (31,884), test-set
F1 DBLP 0.969 (496 pairs), ORCID 0.955 (453 pairs). So the official lineage now matches the report.

The stage, per target: translate the new source (configs of the baseline's `dblp_unified`), blocking and similarity
metrics (configs of the baseline's versions), labels joined by `pair_id`, then

- **control**: the baseline's winner with its hyperparameters, refitted on the *old* similarity values and labels,
  decided with the baseline's threshold and selection, must give exactly the baseline's correspondences (pair ids
  and scores to 4 decimals). **Reproduced for both targets.**
- **(b) data effect**: the control model scores the *new* values; same threshold and selection.
- **(a) headline**: `combine_scores` and `decide_matches` again on the new values with the same labels (winner,
  hyperparameters, threshold and selection chosen anew, as a rerun of the pipeline would). (a) − (b) = retraining.
- the fusion of (a) with `datafusion.run`.

## Results

| | DBLP | ORCID |
|---|---:|---:|
| Target records (new / old) | 96,299 / 95,312 | 32,601 / 32,603 |
| Candidate pairs (new / old) | 1,498,283 / 1,474,867 | 398,520 / 398,501 |
| Blocking configuration | surname_initial (unchanged) | surname_initial (unchanged) |
| Labelled pairs lost | 2 of 992 (1 validation, 1 test) | 0 of 922 |
| Records of candidate pairs changed | 37.8 % of 76,849 | 19.9 % of 32,246 |
| … works changed | 34.9 % | 19.2 % |
| … paper count changed | 36.6 % | 18.7 % |
| … last publication year changed | 5.0 % | 4.4 % |
| … affiliation changed | 0.1 % | 1.0 % |
| … name changed | 0.02 % | 0.09 % |
| Records added / removed | 1,014 / 147 | 0 / 0 |
| Winner (a) | random_forest/all (same, same hyperparameters) | xgboost/name_works (same; min_child_weight 3 → 1) |
| Threshold, selection (a) | 0.6, greedy (same) | **0.5 → 0.3**, bipartite |
| Correspondences: baseline / (a) / (b) | 12,294 / 12,327 / 12,333 | 31,431 / 31,625 / 31,431 |
| Identification (a): same / new / lost / switched | 12,260 / 51 / 18 / 16 | 31,352 / 227 / 33 / 46 |
| Identification (b): same / new / lost / switched | 12,271 / 47 / 8 / 15 | 31,408 / 18 / 18 / 5 |
| Identified differently, of 32,649 seed researchers: (a) | **0.26 %** | **0.94 %** |
| … (b) data effect | 0.21 % | 0.13 % |
| … (a) − (b) retraining effect | 0.05 points | 0.81 points |
| Test-set F1: baseline / (a) / (b) | 0.969 / 0.969 / 0.969 (495 pairs) | 0.955 / 0.955 / 0.955 (453 pairs) |
| Test-set P / R (a) | 0.993 / 0.947 (same) | 0.951 / 0.960 (baseline 0.960 / 0.950) |
| F1 on all pairs of the test people: baseline / (a) | 0.969 / 0.969 | 0.977 / 0.979 |

"Records changed": any attribute of the integrated schema differs (works compared as the set of normalized title and
year, the normalization of the fusion), among the target records that occur in an old or new candidate pair; added
and removed records count as changed. Test F1 on the test pairs that still exist (DBLP lost one; with all 496 the
baseline is also 0.969).

**Fusion (a)**: 32,012 fused authors (before 31,884): 148 added, 20 removed, 10,617 changed, 21,247 unchanged, so
33.7 % of the 32,032 authors in either fusion changed. Per attribute (of the authors in both): works 32.9 %, paper
count 32.7 %, last publication year 5.1 %, affiliation 1.1 %, first publication year 0.6 %, ORCID iD 0.2 %,
homepage 0.2 %, name variants 0.1 %, name 0.08 %.

Causes: **source_changed 10,406**, **match_changed 378** (all 168 added or removed authors and 210 changed ones),
**neither 1** (explained below, not an instability of the fusion).

The changes are drift, not noise: the works added to the DBLP records are almost all new papers (of the examples
listed, up to five per record, 44,782 are from 2026, 3,701 from 2027, 1,112 from 2025); DBLP added 54,948 works and removed 741; 26,293 of 26,443 records
with changed works only gained works. ORCID: 33,425 works added (again mostly 2026/2027), 1,361 removed; 5,538 of 6,178
records only gained works. Paper counts went up for 27,669 DBLP and 5,966 ORCID records, down for 60 and 55.

## Data effect and retraining effect

- **DBLP**: (b) 0.21 %, (a) 0.26 %. Retraining found the same winner, hyperparameters, threshold and selection; the
  tuned threshold of the matcher moved from 0.2926 to 0.2893, which the threshold sweep of `decide_matches` overrides
  with 0.6 in both. Almost all of the change is the data.
- **ORCID**: (b) 0.13 %, (a) 0.94 %. The data alone changed 41 identifications. Retraining changed more: the grid
  search picked `min_child_weight` 1 instead of 3 (the validation pairs tie often; slightly different similarity
  values, for example TF-IDF weights and best-partner margins that depend on the other candidates, decide the tie),
  and the threshold sweep on all pairs of the validation people then chose 0.3 instead of 0.5. That adds 194
  correspondences (227 new identifications). Test-set F1 stays 0.955 (precision −0.009, recall +0.010); F1 on all
  pairs of the test people rises from 0.977 to 0.979.

So the matcher is robust to the data; the instability is in model selection: with few validation pairs, a rerun can
pick other hyperparameters and another threshold at the same validation F1.

## Examples

1. **A switched match that is right (DBLP disambiguation).** OpenAlex `A5055458864`, Xiaoqian Jiang (iD
   0000-0001-9933-2205). The old DBLP had one profile `43/3924` with 310 papers. The new dump has `43/3924-1`
   (279 papers, the same iD, University of Texas Health Science Center at Houston) and split other papers off, and
   `43/3924` is gone. Both (a) and (b) switch to `43/3924-1` (score 0.989 → 0.996). Of the 16 DBLP switches, the old
   record was removed in 13 and the new record is new in 15, all with the same base key (`43/3924` → `43/3924-1`):
   DBLP splitting homonym profiles, not matching errors.
2. **A fused change from a changed source.** OpenAlex `A5000019783`, Mark Harman: the same DBLP (`h/MarkHarman`) and
   ORCID records as before. The DBLP record gained two 2026 papers ("Library Hallucinations in LLM-Generated Code: A
   Risk Analysis Grounded in Developer Queries", "OpenRUA: Robot-Use Agents Are Zero-Shot Visuomotor Policies"; DBLP
   paper count 472 → 474), the ORCID record did not change. The fused author gains these two works and its paper
   count goes from 476 to 478. 10,287 fused changes are of this kind (works from a
   refreshed source).
3. **The one `neither` case.** OpenAlex `A5017891661`, matched to the same DBLP (`81/4570`) and ORCID
   (`0000-0003-2170-3103`) records as before. Its fused works lost one work without a year ("Pedestrian Crossing
   Prediction for Automated Vehicles …"). The old ORCID record listed this paper twice, once with DOI and year 2026,
   once without DOI and year; in the new record the second copy has the DOI too. The fusion merges works by DOI first,
   so the two copies now merge into one. The source did change, but only in a DOI, which the record comparison (title
   and year) does not see: the fusion itself is stable.
4. **Labelled pairs lost.** Both are non-matches whose DBLP record no longer exists: `dblp|68/2176|A5002816626`
   (validation, Yu-Wang Chen vs Changzhong Wang) and `dblp|28/7458|A5105297718` (test, Kui Ren vs Kan Ren).

## Limits

- About four to five weeks of drift (DBLP 2026-10-23 → 2026-11-25, ORCID 2026-10-31 → 2026-11-26), mostly new 2026
  papers. Larger drift (new people, affiliation moves) is barely tested.
- OpenAlex is fixed (seed and its recent works); a real rerun would also refresh it.
- The old ORCID export was made by Simon's scripts, the new one by `to_export()` (the same scripts moved into the
  pipeline, `orcid_records.py`). Some ORCID differences may come from that and not from ORCID; the added works being
  mostly from 2026 suggests drift dominates.
- The labels were carried over by `pair_id`; a label stays right only if the records still describe the same
  people. With DBLP splitting profiles, a carried label can go stale (none of the 2 lost pairs was a match).
- The record comparison ignores DOIs (example 3).

## Not done

- The `robustness` version is not promoted: promotion with inputs would make the refreshed `dblp_dump` and
  `orcid_export` official, which the plan forbids (step 3: do not promote them). It stays a computed, clean version.

## Open issues

None of the stop conditions was hit: step 2's checks passed, both refresh jobs succeeded, the control reproduced the
baseline. A local dry run of the stage was stopped during the fusion step because the machine ran low on memory
(other applications open); the prod run in Dagster then ran through, lowest available
memory 3.5 GB. The stage now frees the similarity tables of each target before the fusion.
