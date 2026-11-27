"""Data fusion and cluster-size stages."""

import dagster as dg

from wdi.data_fusion import fusion as datafusion
from wdi.pipeline.assets.helpers import FUSION, RECORDS, same_inputs, say
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import Stage, StageRun, env, full_name
from wdi.reports import cluster_sizes


def data_fusion_stage(run: StageRun) -> dict:
    same_inputs(run, "decide_matches", ["gold_standard"])
    same_inputs(run, "gold_standard", RECORDS)  # the correspondences name the records of these versions
    orcid = run.input("orcid_unified", "orcid.jsonl") if run.version("orcid_unified") else None
    c = run.config
    return datafusion.run(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        run.input("dblp_unified", "dblp.jsonl"),
        orcid,
        run.input("decide_matches", "correspondences.jsonl"),
        run.out_dir,
        say(run),
        last_valid_year=c["last_valid_year"],
        debug=c["debug"],
    )


def decision_seed_id(registry: Registry, decision: Version, env_name: str) -> str | None:
    # The decision records its gold standard, which records the exact seed used to label the pairs.
    gold_id = decision.inputs.get(full_name("gold_standard", env_name))
    gold = registry.get(gold_id) if gold_id else None
    return gold.inputs.get(full_name("openalex_recent_unified", env_name)) if gold else None


def cluster_size_inputs(registry: Registry, env_name: str, config: dict) -> dict[str, Version]:
    decision_id = config["decision_version"].strip()
    if not decision_id:
        return {}
    decision_asset = full_name("decide_matches", env_name)
    decision = registry.get(decision_id)
    if decision is None or decision.asset != decision_asset:
        raise dg.Failure(f"Choose a saved {decision_asset} version. Got {decision_id!r}.")

    seed_id = decision_seed_id(registry, decision, env_name)
    seed = registry.get(seed_id) if seed_id else None
    seed_asset = full_name("openalex_recent_unified", env_name)
    if seed is None or seed.asset != seed_asset:
        raise dg.Failure(f"No saved {seed_asset} version could be resolved from {decision.id}.")
    return {decision_asset: decision, seed_asset: seed}


def cluster_sizes_stage(run: StageRun) -> dict:
    seed = run.version("openalex_recent_unified")
    decision = run.version("decide_matches")
    _, registry = env()
    expected_seed = decision_seed_id(registry, decision, run.env)
    if expected_seed != seed.id:
        raise dg.Failure(
            f"Cannot use OpenAlex seed version {seed.id} with {decision.id}. "
            f"Recorded seed version: {expected_seed or 'unavailable'}. "
            "Materialize with matching input versions."
        )
    return cluster_sizes.write_reports(
        run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        run.input("decide_matches", "correspondences.jsonl"),
        run.out_dir,
    )


FUSION_STAGES = [
    Stage(
        "data_fusion",
        data_fusion_stage,
        inputs=["decide_matches", "gold_standard", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
        optional=["orcid_unified"],
        skip_without=["decide_matches", "gold_standard", "openalex_recent_unified", "dblp_unified"],
        outputs={name: f"data_fusion/{name}" for name in datafusion.OUTPUTS},
        entrypoints=["wdi.data_fusion.fusion"],
        config="data_fusion",
        records=(datafusion.FUSED_AUTHORS, "_id"),
        group=FUSION,
        description="One record per matched author, fused from OpenAlex, DBLP and ORCID along the correspondences "
        "of decide_matches. Works are merged by DOI, then by normalized title and year; OpenAlex works "
        "that neither DBLP nor ORCID confirm are dropped, unless the author has no works there.",
    ),
    Stage(
        "cluster_sizes",
        cluster_sizes_stage,
        inputs=["openalex_recent_unified", "decide_matches"],
        skip_without=["openalex_recent_unified", "decide_matches"],
        config_defaults={"decision_version": ""},
        input_overrides=cluster_size_inputs,
        outputs={
            name: f"cluster_sizes/{name}"
            for name in (cluster_sizes.DISTRIBUTION_FILE, cluster_sizes.MEMBERSHIP_FILE)
        },
        entrypoints=["wdi.reports.cluster_sizes"],
        group=FUSION,
        description="PyDI record groups and their size distribution, including unmatched OpenAlex seeds. "
        "Materialize separately. Set decision_version to use a saved decide_matches version and its seed.",
    ),
]
