# Plan: robustness experiment (for the next agent)

Written 2026-11-27 (Thursday evening). Hand-in: Sunday 2026-11-29. Run the steps tonight, unattended. The team works
the results into the report on Friday and Saturday.

## Goal

A short subsection for the report, at the end of `report/sections/05-DataFusion.tex`, "Robustness to newer source
data": run identity resolution and fusion again on newer DBLP and ORCID data, with the same OpenAlex seed and the same
labels, and measure how much the result changes and why. If the system is robust, the matches stay the same where the
records stayed the same, and every change of a fused author is explained by a changed match or a changed source value.

## Decisions (settled with the user, do not reopen)

| # | Decision |
|---|---|
| 1 | Result for the report: `docs/report-notes/robustness.md` (numbers, explanations) and a LaTeX draft of the subsection (about 0.5 page, one table, 2–3 explained examples). The team writes the final text. |
| 2 | Only the data changes, not the code. The `orcid.py` fix of PR #5 stays out. |
| 3 | Refreshed: DBLP (newest monthly dump) and ORCID (records of 2026-11-26). Fixed: the OpenAlex seed and its recent works (`openalex_recent_unified` of the baseline). |
| 4 | Same labels, no new gold standard and no new labelling. A label belongs to a `pair_id` (`<target>\|<target id>\|<OpenAlex id>`) and carries over. A labelled pair only drops out if blocking no longer produces it (measured for ORCID: all 1401 pool pairs survive, see below). |
| 5 | Matching, two variants. **(a) headline:** retrain the matchers on the same labels with the new similarity values (what a rerun of our pipeline does). **(b) decomposition:** fit once on the old values and score old and new values with that one model; (b) = data effect, (a) − (b) = retraining effect. Report whether the winning matcher/feature set or the threshold changed in (a). |
| 6 | Control first: on the old data, the experiment must reproduce the baseline correspondences exactly. If not, stop (see stop conditions). |
| 7 | One new Dagster stage `robustness` in prod. Its config pins the version ids it reads; it is registered as one version whose inputs list them. Existing stages are not changed. |
| 8 | The baseline is the official lineage, and it must match the report (step 2). |
| 9 | Branches: report work on `report/test-set-by-hand` (off `main`), the experiment on `exp/robustness` (this branch). |

## What the agent may do

Everything needed, including pushing branches, opening PRs, promoting versions and starting refresh jobs and runs,
**except**:

- merging PRs
- changing existing stages (`src/wdi/pipeline/assets.py` may get the new stage; the existing `Stage(...)` entries and
  stage functions stay as they are)
- changing the report's results (numbers already in the report)

No Claude or Co-Authored-By attribution in commit messages.

## Facts (checked 2026-11-27)

- `main` contains ir-lineage (PR #12) and the ORCID refresh (PR #11). `data_fusion` is only on `feat/datafusion`
  (PR not merged yet, merges cleanly into `main`). This branch starts from `feat/datafusion`, so it has the fusion
  stage. Open the PR of this branch against `feat/datafusion` while that is unmerged, else against `main`.
- Baseline today: prod run `865e861c` (commit `e1d6eaa`, clean). Its versions:
  - `prod/gold_standard@20261125-201710-865e861c`, `prod/combine_scores@20261125-201834-865e861c`,
    `prod/decide_matches@20261125-202122-865e861c`, `prod/data_fusion@20261125-202229-865e861c` (not official)
  - it read `prod/label_checks@20261116-163443-6489c982` (official, 325 checks of 260 pairs)
- The report draft uses the fully hand-labelled test set: `prod/label_checks@20261125-211345-9e652592`
  (note "whole test set labelled by hand", 1184 checks of 1119 pairs, all 1000 test pairs). It is **not promoted**, and
  no pipeline run used it; the test columns were rescored locally (`data/labels/rescore_2026-11-25/`, section "Test set
  labelled by hand" in `docs/report-notes/gold-standard.md` of the `source-ir-lineage` worktree).
  It is a superset of the official checks and adds checks on test pairs only (train 95 / validation 24 checked pairs
  in both versions), so models, thresholds and correspondences must stay identical; only the test F1 changes:
  DBLP 0.975 → 0.969, ORCID 0.969 → 0.955 (test pairs 496 / 453).
- Other official inputs: `prod/probing@20261114-020209-03db8a10`, `prod/llm_labels@20261114-123801-0e2bb09e`,
  `prod/blocking@20261110-190723-662aeb7f`, `prod/similarity_metrics@20261114-013441-be4101b6`,
  `prod/dblp_unified@20261025-153732-b95a21c0`, `prod/orcid_unified@20261104-190725-bdf4f0c0`,
  `prod/openalex_recent_unified@20261101-134544-d57c7d64`, `prod/orcid_export@20261031-232034-70958a21`,
  `prod/dblp_dump@20261025-152718-82cacf56`.
- Refreshed ORCID records: `prod/orcid_records@20261126-125600-ea29f82f` (complete, not promoted). An export made
  from it with `orcid_records.to_export()` has 32,601 researchers (old: 32,603); identical works for 99 % of them.
- `combine_scores` does not save fitted models (`models.json` holds the parameters and the winner, the scores are in
  `<target>_scores.parquet`). Variant (b) and the control have to fit them again.
- Blocking, similarity metrics, probing and the 1:1 selection run per target; DBLP and ORCID are independent until
  fusion.
- A stage reads the version made in its run, else the official one (`src/wdi/pipeline/stages.py:179`); a stage can
  override this with `input_overrides` (example: `cluster_size_inputs` in `assets.py`).
- `gold_standard` refuses labels of another `probing` version (`same_inputs` in `assets.py`). This is why the
  experiment carries the labels by `pair_id` inside the `robustness` stage instead of rerunning the existing stages.
- Pool measurement (`scripts/measure_pool.py`, 2026-11-27): ORCID blocking → similarity → probing, configs of the
  official versions.
  - Control (official data): official pool reproduced exactly (1401 / 1401).
  - Refreshed ORCID records (with the PR #5 fix, case C): 398,520 candidate pairs (+19), 1331 / 1401 pool pairs kept,
    70 corner cases replaced, and **all 1401 official pool pairs are still candidate pairs**.
- Lecture (docs/WDI05-IdentityResolution-HWS2026.pdf): slide 34 asks to verify ">500 pairs" by hand for the ground
  truth (test set); slide 75: training data balanced, 50 % corner cases, "the more the better, remember the learning
  curve", reduce labelling effort by weak supervision.

## Steps

### 1. Report PR: `report/test-set-by-hand`

The report work after PR #12 exists only as uncommitted files in the worktree
`/home/justice/Work/code/uni-ma/IE670-WDI/source-ir-lineage` (branch `ir-lineage`, already merged):

- modified: `report/sections/04-IdentityResolution.tex`, `docs/report-notes/gold-standard.md`
- untracked: `docs/report-notes/04-IdentityResolution-long.tex`, `docs/report-notes/learning_curve.json`,
  `docs/report-notes/matcher_sweep.json`, `report/figures/learning_curve.png`, `scripts/learning_curve.py`,
  `scripts/learning_curve_plot.py`, `scripts/matcher_sweep.py`
- ignore `compose.override.yaml` (local only)

Make a new worktree or branch `report/test-set-by-hand` off `origin/main`, copy these files over (the two modified
files differ from `origin/main` only by these edits), commit, push, open a PR against `main`. Do not touch the
`ir-lineage` worktree itself.

Add one sentence to `04-IdentityResolution.tex`, where the test F1 is reported: with the test set partly checked by
people (LLM labels elsewhere) the test F1 was DBLP 0.975 and ORCID 0.969; labelled fully by hand it is 0.969 and 0.955;
12 labels flipped (DBLP 3, ORCID 9) and 20 pairs became unsure. Source: section "Test set labelled by hand" in
`gold-standard.md`. Do not change any other number.

### 2. Baseline: make the official lineage match the report

1. Promote `prod/label_checks@20261125-211345-9e652592`.
2. Run prod `run_pipeline` for `gold_standard`, `combine_scores`, `decide_matches`, `matching_evaluation`,
   `data_fusion` from pushed, clean code of `feat/datafusion` (it is `main` + fusion).
3. Check before promoting:
   - the train and validation pairs and labels of the new `gold_standard` equal those of `865e861c`
   - `combine_scores`: same winner, parameters and threshold per target
   - `decide_matches`: the same correspondences as `865e861c` (compare the files, not only the counts)
   - `matching_evaluation`: test F1 DBLP 0.969, ORCID 0.955 (3 decimals), test pairs 496 / 453
4. All checks pass → promote the five versions with their inputs. This run is the baseline of the experiment.

### 3. Refresh the sources (results stay unpromoted)

1. Promote `prod/orcid_records@20261126-125600-ea29f82f` (IR does not read it).
2. Run `refresh_orcid_export` → a new `orcid_export` version. Do not promote it.
3. Run the `dblp_dump` refresh job → a new `dblp_dump` version (newest monthly dump). Do not promote it.

Note both version ids; they go into the config of `robustness`.

### 4. The `robustness` stage

New module `src/wdi/robustness.py`, new stage in `assets.py` (group of the evaluation stages), tests in
`tests/test_robustness.py`. Follow `docs/adding-a-stage.md`.

**Config:** the baseline run's versions (`decide_matches`, `gold_standard`, `combine_scores`, `data_fusion` of step 2)
and the refreshed `dblp_dump` and `orcid_export`. Use `input_overrides` so the version reads exactly these (and the
inputs they name: `openalex_recent_unified`, the configs of `blocking`, `similarity_metrics`, `combine_scores`,
`decide_matches`). Record all of them as inputs of the version.

**What it does, per target:**

1. Translate the refreshed source with the existing functions (`dblp.convert`/the `dblp_unified` code, `orcid.convert`
   of the current `orcid.py`).
2. Blocking and similarity metrics with the existing functions and the configs of the baseline versions.
3. Labels: take the gold standard of the baseline (all splits) and join it by `pair_id` to the new similarity table.
   Count the labelled pairs that are no longer candidate pairs (expected: about 0).
4. **Control:** fit the baseline's winner (matcher, feature set, parameters from `models.json`) on the **old**
   similarity values and the baseline labels, decide with the baseline threshold and selection → must equal the
   baseline correspondences exactly. Otherwise stop the stage with a clear error.
5. **(b)** score the **new** similarity values with the control model, same threshold and selection.
6. **(a)** run `combine_scores` + `decide_matches` logic again on the new values with the same labels (full
   selection of winner and threshold, as the pipeline would).
7. Fuse (a) with the existing `datafusion.run`.
8. Evaluate (a) and (b) on the test pairs that still exist (same labels).

**Outputs** (`robustness/`):

```text
robustness.json            # all metrics below + the version ids read
profiles_changed.jsonl     # per DBLP/ORCID record in a candidate pair: changed attributes, works added/removed
identification.jsonl       # per OpenAlex researcher and target: status, old/new id, old/new score, for (a) and (b)
fused_changes.jsonl        # per fused author: attribute, old -> new value, cause
correspondences.jsonl      # the new correspondences (a)
fused_authors.jsonl        # the new fusion (a)
```

**Metrics** (shown in Dagster):

```text
control.reproduced                                  must be true
<target>.labelled_pairs_lost                        labelled pairs that are no longer candidate pairs
<target>.records_changed_pct                        of target records in a candidate pair (+ per attribute)
<target>.identified.same / new / lost / switched    per OpenAlex researcher (a); the same for (b)
<target>.identified_differently_pct                 (new + lost + switched) / 32,649 seed researchers; (a) and (b)
<target>.winner_changed, <target>.threshold_changed (a)
<target>.test_f1.baseline / a / b
fused.changed_pct                                   fused authors with any attribute change (+ per attribute)
fused.cause.match_changed / source_changed / neither
```

Definitions:

- A record changed if any attribute of the integrated schema differs; works are compared as the set of
  (normalized title, year). Same normalization as the fusion code.
- Identification status per OpenAlex researcher and target: `same` (same target record), `new` (now matched, before
  not), `lost` (before matched, now not), `switched` (matched to another record).
- Cause of a fused change: `match_changed` if the researcher's status is not `same` for a target, else
  `source_changed` if one of the matched records changed, else `neither`. `neither` should be 0: anything else means
  the fusion itself is unstable, and the examples must be explained.

Run the stage in prod from pushed, clean code of this branch. Promoting its version is allowed.

### 5. Write-up

- `docs/report-notes/robustness.md`: setup (versions, dates of the two snapshots: DBLP dumps, ORCID 2026-10-31 vs
  2026-11-26), the metrics table, the split (b) vs (a) − (b), 2–3 explained examples (one switched match, one
  fused change from a changed source, any `neither` case), limits (about 4 weeks of drift; OpenAlex fixed).
- LaTeX draft at the end of `report/sections/05-DataFusion.tex`, "Robustness to newer source data", about 0.5 page,
  one table. Mark it as a draft for the team (`\flag{...}`, as elsewhere in the report).

### 6. PR

Push `exp/robustness`, open the PR (see Facts for the base). Use `/mattpocock-skills:pr` for the body.

## Stop conditions

When a check fails, write down what you found (in `docs/report-notes/robustness.md`, section "Open issues") and go on
with the steps that do not depend on it. Never weaken a check to make it pass.

- Step 2 check fails → do not promote the baseline; steps 3 and 4 can still be built, but the experiment's baseline is
  then run `865e861c` and the test F1 baseline must say which checks it used.
- Control (step 4.4) fails → no (a)/(b) numbers; report the differences of the control instead.
- A refresh job fails (e.g. dblp.org unreachable) → run the experiment with the source that did refresh, and say so.

## Running the pipeline from a worktree

The compose file mounts only the checkout at `/app`. In a git worktree `.git` is a file that points into
`source/.git/worktrees/...`, so the container sees no git repository, every run counts as dirty, nothing is reused,
`probing` gets a new version and `gold_standard` fails. Before a prod run from a worktree:

- commit (and push, for promotion) the code under `src/`, `pyproject.toml`, `uv.lock`, `mappings`
- add a local `compose.override.yaml` (do not commit it):

  ```yaml
  services:
    dagster:
      volumes:
        - /home/justice/Work/code/uni-ma/IE670-WDI/source/.git:/home/justice/Work/code/uni-ma/IE670-WDI/source/.git:ro
  ```

- only one Dagster stack at a time (port 3000); one may still run from `source-datafusion`.
- `.env` is not in git; copy it from `source/`.
