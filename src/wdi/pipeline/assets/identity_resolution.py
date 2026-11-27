"""Identity resolution stages: blocking, similarity metrics, probing, gold standard, scoring, matching, evaluation."""

from wdi.core.schema import read
from wdi.identity_resolution import (
    blocking,
    combine_scores,
    decide_matches,
    evaluation,
    gold_standard,
    labels,
    probing,
    similarity_metrics,
)
from wdi.identity_resolution.records import TARGETS
from wdi.pipeline.assets.helpers import IDENTITY_RESOLUTION, RECORDS, outputs_of, per_target, same_inputs, same_rows, say
from wdi.pipeline.stages import Stage, StageRun


def blocking_stage(run: StageRun) -> dict:
    targets = {
        "dblp": run.input("dblp_unified", "dblp.jsonl"),
        "orcid": run.input("orcid_unified", "orcid.jsonl") if run.version("orcid_unified") else None,
    }
    res = blocking.run(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        targets,
        run.out_dir,
        run.config,
        say(run),
    )
    metrics = {}
    for target, pair in res["pairs"].items():
        if "skipped" in pair:
            metrics[f"{target}.skipped"] = pair["skipped"]
            continue
        test = pair["held_out_test"]
        metrics |= {
            f"{target}.configuration": pair["selected"],
            f"{target}.candidate_pairs": test["candidate_pairs"],
            f"{target}.pair_completeness": test["pair_completeness"],
            f"{target}.reduction_ratio": test["reduction_ratio"],
        }
    return metrics


def similarity_metrics_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)  # the candidate pairs must name the records of the versions read here
    targets = {
        source: (
            run.input(f"{source}_unified", f"{source}.jsonl"),
            run.input("blocking", blocking.files(source)["candidates"]),
        )
        if run.version(f"{source}_unified")
        else None
        for source in TARGETS
    }
    res = similarity_metrics.run(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        targets,
        run.out_dir,
        run.config,
        say(run),
    )
    return per_target(
        res,
        lambda r: {
            "candidates": r["candidates"],
            "target_records": r["target_records"],
            **{f"seconds.{k}": v for k, v in r["metric_seconds"].items()},
        },
    )


def probing_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)
    same_inputs(run, "similarity_metrics", ["blocking", *RECORDS])  # its rows name the records read here
    targets = {
        source: (
            run.input(f"{source}_unified", f"{source}.jsonl"),
            run.input("similarity_metrics", similarity_metrics.file(source)),
        )
        if run.version(f"{source}_unified")
        else None
        for source in TARGETS
    }
    res = probing.run(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        targets,
        run.out_dir,
        run.config,
        run.version("blocking").config["split_seed"],
        say(run),
    )
    return per_target(
        res,
        lambda r: {
            "eligible_pairs": r["eligible_pairs"],
            "pool": r["pool"],
            "label_by_llm": r["label_by_llm"],
            "probes": len(r["probes"]),
            **{f"pool.{k}": n for k, n in r["pool_parts"].items()},
        },
    )


def gold_standard_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)
    same_inputs(run, "probing", ["blocking", *RECORDS])  # the pool names candidate pairs of these versions
    same_inputs(run, "llm_labels", ["probing"])  # the labels label this pool
    if run.version("label_checks"):
        same_inputs(run, "label_checks", ["probing", "llm_labels"])
    targets = {
        source: (
            run.input(f"{source}_unified", f"{source}.jsonl"),
            run.input("blocking", blocking.files(source)["candidates"]),
        )
        if run.version(f"{source}_unified")
        else None
        for source in TARGETS
    }
    res = gold_standard.run(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        targets,
        outputs_of(run, "probing", probing.OUTPUTS),
        run.input("llm_labels", labels.LLM_FILE),
        run.input("label_checks", labels.CHECKS_FILE) if run.version("label_checks") else None,
        run.out_dir,
        run.config,
        run.version("blocking").config["split_seed"],
        say(run),
    )
    preview = {}
    for pair in read(run.output(gold_standard.GOLD)):
        preview.setdefault((pair["kind"], pair["label"]), pair)
    return {
        **per_target(
            res,
            lambda r: {
                "pairs": r["pairs"],
                "known_pairs": r["known_pairs"],
                "test_pairs": r["test_set"]["pairs"],
                **{f"{s}.{k}": n for s, m in r["split"].items() for k, n in m.items()},
                **{f"kind.{k}": n for k, n in r["kind"].items()},
                **{f"label_by.{k}": n for k, n in r["label_by"].items()},
                **{f"test.{k}": n for s, m in r["test_set"]["split"].items() for k, n in m.items()},
            },
        ),
        "record_preview": list(preview.values()),
    }


def combine_scores_stage(run: StageRun) -> dict:
    same_rows(run)
    res = combine_scores.run(
        outputs_of(run, "similarity_metrics", similarity_metrics.OUTPUTS),
        outputs_of(run, "gold_standard", gold_standard.OUTPUTS),
        run.out_dir,
        run.config,
        say(run),
    )

    def winner(r: dict) -> dict:
        w = r["winner"]
        row = next(m for m in r["models"] if (m["features"], m["matcher"]) == (w["features"], w["matcher"]))
        return {
            "matcher": f"{w['matcher']}/{w['features']}",
            "threshold": w["threshold"],
            "validation.f1": row["validation"]["f1"],
            "validation_all_pairs.f1": row["validation_all_pairs"]["f1"],
        }

    return per_target(res, winner)


def decide_matches_stage(run: StageRun) -> dict:
    same_inputs(run, "combine_scores", ["gold_standard"])
    res = decide_matches.run(
        outputs_of(run, "gold_standard", gold_standard.OUTPUTS),
        outputs_of(run, "combine_scores", combine_scores.OUTPUTS),
        run.out_dir,
        run.config,
        say(run),
    )

    def chosen(r: dict) -> dict:
        valid = next(s for s in r["selections"] if s["selection"] == r["selection"])
        return {
            "correspondences": r["correspondences"],
            "threshold": r["threshold"],
            "selection": r["selection"],
            **{f"validation_all_pairs.{k}": valid[k] for k in ("precision", "recall", "f1")},
        }

    return per_target(res, chosen)


def matching_evaluation_stage(run: StageRun) -> dict:
    # decide_matches checked that its combine_scores read its gold_standard
    same_inputs(run, "decide_matches", ["gold_standard"])
    same_rows(run)
    res = evaluation.run(
        *(
            outputs_of(run, asset, module.OUTPUTS)
            for asset, module in (
                ("similarity_metrics", similarity_metrics),
                ("gold_standard", gold_standard),
                ("decide_matches", decide_matches),
            )
        ),
        run.out_dir,
        run.config,
        say(run),
    )

    def numbers(ev: dict) -> dict:
        final, base = ev["final"], ev["baseline"]
        return {
            "correspondences": final["correspondences"],
            "matcher": f"{final['matcher']}/{final['features']}",
            "threshold": final["threshold"],
            "selection": final["selection"],
            **{f"test.{k}": final["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
            **{f"baseline_test.{k}": base["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
            "candidates": ev["records"]["candidates"],
        }

    return per_target(res, numbers)


IDENTITY_RESOLUTION_STAGES = [
    Stage(
        "blocking",
        blocking_stage,
        inputs=["openalex_recent_unified", "dblp_unified", "orcid_unified"],
        optional=["orcid_unified"],
        skip_without=["openalex_recent_unified"],
        outputs={
            **{name: f"blocking/{name}" for target in ("dblp", "orcid") for name in blocking.files(target).values()},
            "blocking.json": "blocking/blocking.json",
        },
        entrypoints=["wdi.identity_resolution.blocking"],
        config="blocking",
        group=IDENTITY_RESOLUTION,
        description="Candidate pairs of the OpenAlex seed with DBLP and with ORCID (PyDI StandardBlocker): "
        "surname + first initial in both name orders, optionally shared titles and rare name "
        "tokens. The configuration with the fewest pairs above the target pair completeness on "
        "the validation ORCID references is chosen; blocking.json holds every configuration and "
        "the test result. ORCID iDs and DOIs are never blocking keys. Without an orcid_unified "
        "version only DBLP is blocked.",
    ),
    Stage(
        "similarity_metrics",
        similarity_metrics_stage,
        inputs=["blocking", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
        optional=["orcid_unified"],
        skip_without=["blocking", "openalex_recent_unified"],
        outputs={name: f"similarity_metrics/{name}" for name in similarity_metrics.OUTPUTS},
        entrypoints=["wdi.identity_resolution.similarity_metrics"],
        config="similarity_metrics",
        group=IDENTITY_RESOLUTION,
        description="Normalize and apply attribute-specific similarity metrics (slide 21): one row per candidate "
        "pair of blocking with the similarity of names (edit-based, token-based, hybrid, phonetic, "
        "slides 45 to 64), work titles (shared titles, TF-IDF cosine), years and affiliation. The "
        "ORCID iD is never a metric; DOIs are not used (works compared by title).",
    ),
    Stage(
        "probing",
        probing_stage,
        inputs=["blocking", "similarity_metrics", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
        optional=["orcid_unified"],
        skip_without=["blocking", "similarity_metrics", "openalex_recent_unified"],
        outputs={name: f"probing/{name}" for name in probing.OUTPUTS},
        entrypoints=["wdi.identity_resolution.probing"],
        config="probing",
        records=(probing.file("dblp"), "pair_id"),
        group=IDENTITY_RESOLUTION,
        description="The labelling pool (slide 34): the candidate pairs to be labelled, from which every gold "
        "standard and the test set are drawn. Eligible: both records have an ORCID iD, both people "
        "are in one split of blocking. Random matches and non-matches by iD label; corner cases "
        "by the metric extremes (strategy A), by the borderline pairs of simple matching techniques "
        "(probes: one metric per attribute, linear or non-linear rule, threshold, selection; "
        "strategy B), and by today's iD rule. Every pair with what the labeller reads of both "
        "records (no iD value, no DOIs); probing.json explains every probe. Makes no correspondences.",
    ),
    Stage(
        "gold_standard",
        gold_standard_stage,
        inputs=[
            "blocking",
            "probing",
            "llm_labels",
            "label_checks",
            "openalex_recent_unified",
            "dblp_unified",
            "orcid_unified",
        ],
        optional=["orcid_unified", "label_checks"],
        skip_without=["blocking", "probing", "llm_labels", "openalex_recent_unified"],
        outputs={name: f"gold_standard/{name}" for name in gold_standard.OUTPUTS},
        entrypoints=["wdi.identity_resolution.gold_standard"],
        config="gold_standard",
        records=(gold_standard.GOLD, "pair_id"),
        group=IDENTITY_RESOLUTION,
        description="Gold standard (slides 34 and 36) from the labelling pool of probing: the train and validation "
        "pairs of one strategy (config strategy: metric or boundary corner cases labelled by people "
        "and the LLM, or id_rule, today's rule with iD labels) with the same random part, and the "
        "shared test set (test_set.jsonl, the same for every strategy, read only by "
        "matching_evaluation). A person's answer wins over the LLM's; unsure pairs are left out. Also "
        "the iD label of every candidate pair and every known pair, for the evaluation on all pairs. "
        "Reads no similarity metric. Without an official llm_labels version (dev) it makes no version.",
    ),
    Stage(
        "combine_scores",
        combine_scores_stage,
        inputs=["similarity_metrics", "gold_standard"],
        skip_without=["similarity_metrics", "gold_standard"],
        outputs={name: f"combine_scores/{name}" for name in combine_scores.OUTPUTS},
        entrypoints=["wdi.identity_resolution.combine_scores"],
        config="combine_scores",
        group=IDENTITY_RESOLUTION,
        description="Combine similarity scores (slide 21): every feature set with every matcher (a weighted rule, "
        "logistic regression, random forest, XGBoost) trained on the train gold pairs; the winner on "
        "validation scores every candidate pair, kept with its ids and record positions "
        "(models.json has them all).",
    ),
    Stage(
        "decide_matches",
        decide_matches_stage,
        inputs=["gold_standard", "combine_scores"],
        skip_without=["gold_standard", "combine_scores"],
        outputs={name: f"decide_matches/{name}" for name in decide_matches.OUTPUTS},
        entrypoints=["wdi.identity_resolution.decide_matches"],
        config="decide_matches",
        records=("correspondences.jsonl", "pair_id"),
        group=IDENTITY_RESOLUTION,
        description="Decide match or non-match (slide 21) and global 1:1 matching (slide 19): the threshold and "
        "the selection with the best F1 on all pairs of the validation people make the "
        "correspondences. decision.json also keeps the models of combine_scores for the evaluation.",
    ),
    Stage(
        "matching_evaluation",
        matching_evaluation_stage,
        inputs=["similarity_metrics", "gold_standard", "decide_matches"],
        skip_without=["similarity_metrics", "gold_standard", "decide_matches"],
        outputs={name: f"matching_evaluation/{name}" for name in evaluation.OUTPUTS},
        entrypoints=["wdi.identity_resolution.evaluation"],
        config="matching_evaluation",
        group=IDENTITY_RESOLUTION,
        description="Evaluation of matching (slides 34 to 36), the only reader of the test split: the final "
        "matcher and the title-partner baseline on the shared test set and on all pairs of the test "
        "people, what it gets wrong (evaluation.json), and correspondences to check by hand. The models "
        "of combine_scores come through decide_matches.",
    ),
]
