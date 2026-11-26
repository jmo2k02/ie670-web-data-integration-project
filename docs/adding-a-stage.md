# Adding a stage

A stage turns input datasets into a new dataset. You write one Python function and declare it in
`src/wdi/pipeline/assets.py`; the pipeline does the rest: it resolves which input versions to read,
skips the stage when an identical version already exists, uploads the result as a new version, records
who made it with which code and config, and shows it all in the UI. Every stage exists in two lineages:
`prod/<name>` on the full data and `dev/<name>` on small samples of it. Background: [pipeline-design.md](pipeline-design.md).

## 1. The function

```python
from wdi.pipeline.stages import StageRun

def matches(run: StageRun) -> dict:
    dblp = run.input("dblp_unified", "dblp.jsonl")         # local Path, downloaded on first use
    oa = run.input("openalex_unified", "openalex.jsonl")
    threshold = run.config["threshold"]                     # your section of config.yaml (or the launchpad)

    n = 0
    with open(run.output("matches.jsonl"), "w") as out:     # write every declared output into run.output(...)
        for pair in match(dblp, oa, threshold):
            out.write(json.dumps(pair) + "\n")
            n += 1
    return {"pairs": n, "precision": ..., "recall": ..., "f1": ...}   # metrics: numbers, plotted over runs
```

Name inputs by their short name (`dblp_unified`): in `prod/matches` that means `prod/dblp_unified`, in
`dev/matches` `dev/dblp_unified`. `run.version("dblp_unified")` gives the input's version record (id, config,
inputs), `None` for an optional input without a version.

Every version shows a **record preview** in the UI: the first three records of the `records` file (else of the first
output that is JSON Lines, JSON, CSV, Parquet or XML), with long lists cut to three items. Return a `record_preview` metric
to show something else (`openalex_recent_unified` does).

Keep the logic itself in its own module (`src/wdi/matches.py`), like `dblp.py` and `overlap.py`, so it can be
used and tested without the pipeline. The stage function only connects it to inputs, config and outputs.

## 2. The declaration

Add it to `STAGES` in `src/wdi/pipeline/assets.py`:

```python
Stage("matches", matches,
      inputs=["dblp_unified", "openalex_unified"],          # datasets it reads (stages or sources)
      outputs={"matches.jsonl": "matching/matches.jsonl"},   # file -> path in data/ and the bucket when official
      code=["matches.py"],                                   # files in src/wdi/ whose change means new results
      config="matches",                                      # section in config.example.yaml
      records=("matches.jsonl", "pair_id"),                  # JSON Lines file + key, for record-level comparison
      description="Pairs of DBLP and OpenAlex records of the same researcher."),
```

## 3. The config

Add a section with documented defaults to `config.example.yaml` (and your own `config.yaml`):

```yaml
matches:
  # Minimum combined similarity for two records to match.
  threshold: 0.8
```

Every value becomes a field in the Dagster launchpad, prefilled with this default.

## 4. Try it

1. In the UI (http://127.0.0.1:3000), click **Reload definitions**: the new stage appears in both code
   locations, as `dev/matches` and `prod/matches`.
2. **Materialize** `dev/matches` first: it runs on the samples within seconds. Its inputs are read from their
   official versions (or from this run, if you selected them too).
3. Change a value in the launchpad (shift-click Materialize) and run again: a second version. Compare both
   with the `compare_versions` job, or in a notebook with `ds.compare(...)` (`from wdi import datasets as ds`).
4. When dev looks right, materialize `prod/matches` on the full data.
5. Commit, push, and promote the version you want as official with the `promote_version` job of the prod
   location (`prod/matches@…`).

While your code has uncommitted changes, every run computes a fresh version that is never reused or
promoted. That is fine for experimenting.

## Adding a similarity metric or a matcher

Matching is not one stage but the stages of the lecture's process (WDI05, slide 21), one module each in
`src/wdi/identity_resolution/`: `similarity_metrics` -> `probing` -> (labels) -> `gold_standard` -> `combine_scores` ->
`decide_matches` -> `matching_evaluation` (`evaluation.py`). Most changes go into one of them, and the stages after it run again on its new version.
Each reads as few stages as it can: `decide_matches` reads only `combine_scores` and `gold_standard`, so what it needs
of a pair is in the scores of `combine_scores`; `matching_evaluation` gets the models of `combine_scores` from
`decision.json` of `decide_matches`:

- **A similarity metric** (WEB-14): `similarity_metrics.py`. Compute it in `pair_features()` (or `features()` if
  it depends on the other candidates), add its column to `NAME`, `WORKS` or `OTHER`; the feature sets that contain
  that list try it. The module docstring has the details.
- **A matcher** (WEB-29): `combine_scores.py`. Add the model and its hyperparameter grid to `learner()`, then its
  name to `matchers` in the `combine_scores` section of `config.yaml`.
- **Labels** (WEB-30): the LLM's (`llm_labels`) and people's checks (`label_checks`) are sources registered against
  a `probing` version; `gold_standard.py` says how they make the label of a pair.

The ORCID iD is never a matching attribute: only `blocking.py`, `probing.py` and `gold_standard.py` read it (a test
checks this).

## Sources and MapForce outputs

Data that is not computed by a Python stage enters through jobs instead:

Sources exist in prod only; the dev lineage gets its sources from `SAMPLES` in `assets.py`, stages that cut
a sample out of the official prod data (`src/wdi/sample.py`). A new source needs a sampling stage there too
(or the dev stages that read it run without it, if the input is optional).

- **A file made elsewhere** (an OpenAlex export): declare a `Source` in `SOURCES`, then run the
  `register_dataset` job with its files and a description of where they come from.
- **A source the pipeline can fetch itself** (the DBLP dump, the OpenAlex works): give the `Source` a
  `refresh` function. It gets a `StageRun` like a stage: `run.input(...)` for the official versions of its
  `inputs`, `run.config` for its `config.yaml` section, `run.output(...)` for its files, and returns where the
  data came from. This adds a `refresh_<name>` job; it never runs as part of "Materialize all". Long fetches
  save finished parts with `run.save(name, path)` and pick them up with `run.saved(name)` after a restart
  (see `fetch_openalex_works` in `assets.py`).
- **A MapForce mapping** (schema matching of OpenAlex and ORCID): commit the `.mfd` file under `mappings/`,
  declare a `Source(..., kind="external")`, run the mapping in MapForce, then `register_dataset` with
  `mapping: mappings/<file>.mfd` and `inputs: {<asset>: <version you mapped>}`. Promotion then requires the
  mapping file to be committed and pushed, like code.

## Tests

Test the logic module with plain pytest (see `tests/test_pipeline.py`). The pipeline machinery itself is
covered by `tests/test_orchestration.py` and the end-to-end tests in `e2e/`.
