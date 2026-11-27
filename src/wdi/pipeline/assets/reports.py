"""Report stages: DBLP/OpenAlex overlap and robustness to refreshed source data."""

import dagster as dg

from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution import gold_standard, similarity_metrics
from wdi.identity_resolution.records import TARGETS
from wdi.pipeline.assets.helpers import RECORDS, REPORTS, outputs_of, say
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import Stage, StageRun, full_name
from wdi.reports import overlap, robustness

BASELINE = ("decide_matches", "gold_standard", "combine_scores", "data_fusion")  # pinned in the robustness config
REFRESHED = {"dblp_dump": "dblp_unified", "orcid_export": "orcid_unified"}  # refreshed source -> its old records


def overlap_stage(run: StageRun) -> dict:
    left = run.input("dblp_unified", "dblp.jsonl")
    right = run.input("openalex_unified", "openalex.jsonl")
    c = run.config
    res, out = overlap.write(
        left,
        right,
        run.out_dir,
        affiliation_stopwords=c["affiliation_stopwords"],
        sample_size=c["sample_size"],
        seed=c["seed"],
        min_shared_dois=c["min_shared_dois"],
    )
    out.rename(run.output("overlap.json"))
    nm = res["name_matching"]
    return {
        "confirmed_by_orcid": res["confirmed_by_orcid"],
        "name_matches": nm["matches"],
        "name_match_precision": nm["precision"],
        "estimated_overlap": res["estimated_overlap"],
        **{f"orcid_check.{k}": v for k, v in nm["orcid_check"].items()},
        "confirmed_by_doi": res["confirmed_by_doi"],
        "doi_match_precision": res["doi_matching"]["precision"],
        **{f"doi_orcid_check.{k}": v for k, v in res["doi_matching"]["orcid_check"].items()},
    }


def robustness_inputs(registry: Registry, env_name: str, config: dict) -> dict[str, Version]:
    """Exactly the versions of the robustness config and the inputs they name: the baseline run (decide_matches,
    gold_standard, combine_scores, data_fusion), the similarity_metrics and blocking it read, the records and the seed
    of those, and the refreshed dblp_dump and orcid_export. The dev lineage has no labels: no inputs, so it skips."""
    if env_name != "prod":
        return {}
    pinned = {a: config[a].strip() for a in (*BASELINE, *REFRESHED)}
    if blank := [a for a, vid in pinned.items() if not vid]:
        raise dg.Failure(f"Set the version ids of {', '.join(blank)} in the robustness config.")
    got = {}
    for asset, vid in pinned.items():
        v = registry.get(vid)
        if v is None or v.asset != full_name(asset, env_name):
            raise dg.Failure(f"{vid!r} is no version of {full_name(asset, env_name)}.")
        got[v.asset] = v

    def named(by: str, asset: str) -> Version:
        vid = got[full_name(by, env_name)].inputs.get(full_name(asset, env_name))
        if vid is None:
            raise dg.Failure(f"{got[full_name(by, env_name)].id} names no {asset} version.")
        if full_name(asset, env_name) in got and got[full_name(asset, env_name)].id != vid:
            raise dg.Failure(f"{by} read {vid}, not {got[full_name(asset, env_name)].id}: pin one baseline run.")
        got[full_name(asset, env_name)] = registry.get(vid)
        return got[full_name(asset, env_name)]

    named("decide_matches", "gold_standard")
    named("decide_matches", "combine_scores")
    named("data_fusion", "decide_matches")
    named("combine_scores", "gold_standard")
    named("combine_scores", "similarity_metrics")
    for asset in ("blocking", *RECORDS):
        named("similarity_metrics", asset)
        named("gold_standard", asset)  # the labels name candidate pairs of the same records
    return got


def robustness_stage(run: StageRun) -> dict:
    base = robustness.Baseline(
        openalex=run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        records={t: run.input(f"{t}_unified", f"{t}.jsonl") for t in TARGETS},
        similarities={t: run.input("similarity_metrics", similarity_metrics.file(t)) for t in TARGETS},
        gold=outputs_of(run, "gold_standard", gold_standard.OUTPUTS),
        models=run.input("combine_scores", "models.json"),
        decision=run.input("decide_matches", "decision.json"),
        correspondences=run.input("decide_matches", "correspondences.jsonl"),
        fused=run.input("data_fusion", datafusion.FUSED_AUTHORS),
    )
    old = {source: run.version(records).inputs.get(full_name(source, run.env)) for source, records in REFRESHED.items()}
    same = {source for source in REFRESHED if run.version(source).id == old[source]}  # not refreshed: keep it
    for source in same:
        say(run)(f"{run.version(source).id} is the version the baseline read: {source} is not refreshed.")
    dump = None
    if "dblp_dump" not in same:
        run.input("dblp_dump", "dblp.dtd")  # read next to the dump
        dump = run.input("dblp_dump", "dblp.xml.gz")
    export = None if "orcid_export" in same else run.input("orcid_export", "orcid.json")
    configs = robustness.Configs(
        **{
            a: run.version(a).config
            for a in ("dblp_unified", "blocking", "similarity_metrics", "combine_scores", "decide_matches")
        }
    )
    versions = {
        **{a: v.id for a, v in run.inputs.items()},
        **{f"{source} (baseline)": vid for source, vid in old.items()},
    }
    try:
        result = robustness.run(base, dump, export, configs, run.out_dir, versions, say(run))
    except robustness.ControlFailed as e:
        raise dg.Failure(str(e)) from e
    return robustness.metrics(result)


REPORT_STAGES = [
    Stage(
        "overlap",
        overlap_stage,
        inputs=["dblp_unified", "openalex_unified"],
        outputs={"overlap.json": "overlap/dblp__openalex.json"},
        entrypoints=["wdi.reports.overlap"],
        config="overlap",
        group=REPORTS,
        description="Overlap of DBLP and OpenAlex, to check that the data sets meet the project requirements: "
        "confirmed by ORCID iD, by DOI (a DOI partner with at least min_shared_dois shared DOIs) "
        "and by name matching, both checked against the iDs (precision, estimated overlap).",
    ),
    Stage(
        "robustness",
        robustness_stage,
        inputs=[*BASELINE, "similarity_metrics", "blocking", *RECORDS, *REFRESHED],
        optional=["similarity_metrics", "blocking", *RECORDS, *REFRESHED],
        skip_without=list(BASELINE),
        input_overrides=robustness_inputs,
        config="robustness",
        outputs={name: f"robustness/{name}" for name in robustness.OUTPUTS},
        entrypoints=["wdi.reports.robustness"],
        records=("identification.jsonl", "openalex_id"),
        group=REPORTS,
        description="Robustness to newer source data: identity resolution and fusion again on the refreshed "
        "dblp_dump and orcid_export, with the same OpenAlex seed, labels (by pair_id) and code as the "
        "baseline run pinned in the config. A control refits the baseline's winner on the old data "
        "and must reproduce its correspondences. (b) scores the new data with that model (the effect "
        "of the data), (a) retrains and decides again (as a rerun would). Measures how many records, "
        "identifications and fused authors change, and why. Materialize separately.",
    ),
]
