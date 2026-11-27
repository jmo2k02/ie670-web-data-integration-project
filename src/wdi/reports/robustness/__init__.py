"""Robustness to newer source data: identity resolution and fusion once more on newer DBLP and ORCID data, with the
same OpenAlex seed, the same labels and the same code, and how much the result changes and why.

The baseline is one run of the pipeline (its gold_standard, combine_scores, decide_matches and data_fusion, and the
records, candidate pairs and similarity metrics they read). Per target:

1. the refreshed source in the integrated schema (dblp.convert, orcid.convert, with the config of the baseline's
   dblp_unified);
2. blocking and similarity metrics with the configs of the baseline's versions;
3. the labels of the baseline (train, validation, test) joined by pair_id to the new candidate pairs; a labelled pair
   is lost only if blocking no longer produces it;
4. control: the baseline's winner (matcher, feature set, hyperparameters of models.json) fitted on the old similarity
   values with the baseline labels, decided with the baseline's threshold and selection, must give exactly the
   baseline's correspondences (else ControlFailed);
5. (b) the control model scores the new similarity values, same threshold and selection: the effect of the data;
6. (a) combine_scores and decide_matches again on the new values with the same labels (winner and threshold chosen
   anew, as a rerun of the pipeline would): data and retraining; (a) - (b) is the effect of retraining;
7. the fusion of (a) (fusion.run);
8. (a) and (b) on the test pairs that still exist.

Outputs: robustness.json (every number and the versions read), profiles_changed.jsonl, identification.jsonl,
fused_changes.jsonl, correspondences.jsonl and fused_authors.jsonl (of (a)).
"""

import json
import shutil
from pathlib import Path

from wdi.core.schema import read
from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution.combine_scores import fit_fixed_matcher as fixed_model
from wdi.identity_resolution.records import TARGETS
from wdi.reports.robustness.counterfactual import control_differences, decided, evaluate_target, test_scores
from wdi.reports.robustness.diff import (
    EXAMPLES,
    FUSED_ATTRIBUTES,
    STATUSES,
    by_id,
    cause,
    comparable,
    counted,
    differences,
    fused_changes,
    identification,
    metrics,
    number,
    pct,
    profiles,
    work_keys,
    write_identification,
    write_profile_changes,
)
from wdi.reports.robustness.prepare import (
    OUTPUTS,
    Baseline,
    Configs,
    ControlFailed,
    labelled_pairs,
    prepare_inputs,
    translate,
)


def run(
    base: Baseline,
    dump: Path | None,
    export: Path | None,
    c: Configs,
    out_dir: Path,
    versions: dict,
    say=lambda m: None,
) -> dict:
    """The robustness experiment (module docstring).

    dump: the refreshed DBLP dump (dblp.dtd next to it), export: the refreshed ORCID export; None keeps a source
    as it was. versions: the version ids read, for robustness.json. Writes OUTPUTS into out_dir and returns
    robustness.json. Raises ControlFailed (after writing robustness.json with the control's differences) when
    the control does not reproduce the baseline.
    """
    records, blocked, candidates, work = prepare_inputs(base, dump, export, c, out_dir, say)

    models = json.loads(base.models.read_text(encoding="utf-8"))
    decision = json.loads(base.decision.read_text(encoding="utf-8"))
    baseline_correspondences = list(read(base.correspondences))
    seed_ids = [r["source_id"] for r in read(base.openalex)]
    result = {
        "versions": versions,
        "refreshed": {"dblp": dump is not None, "orcid": export is not None},
        "seed_researchers": len(seed_ids),
        "control": {"reproduced": True},
        "targets": {},
    }
    targets, per_target = result["targets"], {}

    for source in TARGETS:
        targets[source], per_target[source] = evaluate_target(
            source,
            base,
            records,
            blocked,
            candidates,
            work,
            models,
            decision,
            baseline_correspondences,
            c,
            out_dir,
            result,
            say,
        )

    write_identification(seed_ids, per_target, targets, out_dir / "identification.jsonl")
    changed_records = write_profile_changes(
        base.records, records, per_target, targets, out_dir / "profiles_changed.jsonl"
    )

    # 7. the fusion of (a)
    with open(out_dir / "correspondences.jsonl", "w", encoding="utf-8") as out:
        for source in TARGETS:
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in per_target[source]["a"].values())
    say("fusion of (a)")
    fusion = datafusion.run(
        base.openalex, records["dblp"], records["orcid"], out_dir / "correspondences.jsonl", out_dir, say
    )
    result["fused"] = {
        "a": fusion,
        **fused_changes(
            base.fused,
            out_dir / datafusion.FUSED_AUTHORS,
            per_target,
            changed_records,
            out_dir / "fused_changes.jsonl",
        ),
    }
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(out_dir / "new", ignore_errors=True)
    (out_dir / "robustness.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    return result


__all__ = [
    "Baseline",
    "Configs",
    "ControlFailed",
    "EXAMPLES",
    "FUSED_ATTRIBUTES",
    "OUTPUTS",
    "STATUSES",
    "by_id",
    "cause",
    "comparable",
    "control_differences",
    "counted",
    "decided",
    "differences",
    "evaluate_target",
    "fixed_model",
    "fused_changes",
    "identification",
    "labelled_pairs",
    "metrics",
    "number",
    "pct",
    "prepare_inputs",
    "profiles",
    "run",
    "test_scores",
    "translate",
    "work_keys",
]
