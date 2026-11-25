"""The matching stages as a chain, and wired as pipeline stages."""

import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

import dagster as dg
import pytest

from researchers import B, STAGES, config, llm_labels, match, world_of_researchers
from wdi.identity_resolution import blocking, labels
from wdi.pipeline import assets

SMALL = {"matchers": ["rule", "logreg"], "feature_sets": ["name", "name_works"]}


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    """The outputs of every matching stage on 100 researchers in DBLP and ORCID, with the matchers that give the same
    scores in every run (random_forest sums its trees in threads, in any order). XGBoost gives the same scores on
    any number of threads."""
    from wdi.identity_resolution import combine_scores

    def one_thread(name, seed):  # the same model in a fraction of the time when other processes keep the CPUs busy
        model, grid = learner(name, seed)
        return (model.set_params(n_jobs=1) if name == "xgboost" else model), grid

    learner = combine_scores.learner
    tmp = tmp_path_factory.mktemp("chain")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(combine_scores, "learner", one_thread)
        return match(world_of_researchers(tmp, n=100), tmp / "out", config(matchers=["rule", "logreg", "xgboost"]))


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_chain_finds_the_people(chain):
    evaluation = json.loads(chain["matching_evaluation"]["evaluation.json"].read_text())
    for source in ("dblp", "orcid"):
        assert len(evaluation[source]["models"]) == 9 and evaluation[source]["final"]["test_all_pairs"]["f1"] > 0.9
    assert evaluation["dblp"]["final"]["features"] != "name"  # the name alone cannot tell the namesakes apart
    rows = lines(chain["decide_matches"]["correspondences.jsonl"])
    assert len(rows) == sum(evaluation[s]["final"]["correspondences"] for s in ("dblp", "orcid"))
    assert rows[0]["pair_id"] == f"dblp|{rows[0]['source_id']}|{rows[0]['openalex_id']}"
    checks = lines(chain["matching_evaluation"]["hand_check.jsonl"])
    assert checks and all(c["same_person"] is None for c in checks)


def test_only_the_evaluation_reads_the_test_set(chain, tmp_path):
    """The gold standard has no test pair, and other test labels change no model and no correspondence."""
    from wdi.identity_resolution import combine_scores, decide_matches, gold_standard

    assert {g["split"] for g in lines(chain["gold_standard"][gold_standard.GOLD])} == {"train", "validation"}
    test = lines(chain["gold_standard"][gold_standard.TEST])
    assert test and {g["split"] for g in test} == {"test"}
    flipped = dict(chain["gold_standard"], **{gold_standard.TEST: tmp_path / gold_standard.TEST})
    flipped[gold_standard.TEST].write_text("".join(json.dumps({**g, "label": 1 - g["label"]}) + "\n" for g in test))
    c = config(**SMALL)
    for name, files in (("same", chain["gold_standard"]), ("flipped", flipped)):
        out = {stage: tmp_path / name / stage for stage in ("combine_scores", "decide_matches")}
        for d in out.values():
            d.mkdir(parents=True)
        combine_scores.run(chain["similarity_metrics"], files, out["combine_scores"], c["combine_scores"])
        decide_matches.run(files, {n: out["combine_scores"] / n for n in combine_scores.OUTPUTS},
                           out["decide_matches"], c["decide_matches"])
    for path in (tmp_path / "same").rglob("*.*"):
        assert path.read_bytes() == (tmp_path / "flipped" / path.relative_to(tmp_path / "same")).read_bytes()


def test_only_blocking_probing_and_gold_standard_read_the_orcid_id():
    """The iD: a record's "orcid" field, Person.orcid, the helpers of blocking. "orcid" alone names the source.
    probing reads it to pick pairs to label (eligible pairs, iD labels, splits) and makes no correspondences.
    blocking_experiment is no stage: it scores the blockers on the iD pairs (docs/report-notes/blocking.md)."""
    reads_id = re.compile(r"""\[\s*["']orcid["']\s*\]|get\(\s*["']orcid["']|\.orcid\b|\w_orcid\b|\bsplit_for\b""")
    package = Path(blocking.__file__).parent
    readers = ("blocking.py", "probing.py", "gold_standard.py", "blocking_experiment.py")
    for name in readers[1:]:
        assert reads_id.findall((package / name).read_text(encoding="utf-8")), name
    for path in package.glob("*.py"):
        if path.name not in readers:
            assert not reads_id.findall(path.read_text(encoding="utf-8")), path.name
    for stage in STAGES:
        assert not reads_id.findall(inspect.getsource(getattr(assets, f"{stage}_stage")))


def version(asset: str, inputs: dict | None = None, config_: dict | None = None):
    return SimpleNamespace(asset=f"prod/{asset}", id=f"{asset}@1", inputs=inputs or {}, config=config_ or {})


def stage_runs(tmp_path, paths: dict, blocking_inputs: dict):
    """A fake StageRun per matching stage that reads the outputs of the stages before it; after probing, an LLM
    labels its pool (researchers.llm_labels)."""
    records = {"openalex_recent_unified": version("openalex_recent_unified"), "dblp_unified": version("dblp_unified"),
               "orcid_unified": None}
    read = {"openalex_recent_unified": {"openalex_recent.jsonl": paths["openalex_recent.jsonl"]},
            "dblp_unified": {"dblp.jsonl": paths["dblp.jsonl"]},
            "blocking": {blocking.files("dblp")["candidates"]: paths["dblp_candidates"]}}
    versions = {**records, "blocking": version("blocking", blocking_inputs, B)}
    c = config(**SMALL)
    for i, stage in enumerate(STAGES):
        out = tmp_path / stage
        out.mkdir(parents=True)
        made = {f"prod/{s}": f"{s}@1" for s in [*STAGES[:i], "blocking", "openalex_recent_unified", "dblp_unified"]}
        run = SimpleNamespace(input=lambda asset, name: read[asset][name], version=versions.get, out_dir=out,
                              output=lambda name, out=out: out / name, config=c[stage], log=None, env="prod")
        yield stage, run
        read[stage] = {p.name: p for p in out.iterdir()}
        versions[stage] = version(stage, made)
        if stage == "probing":
            path = tmp_path / labels.LLM_FILE
            llm_labels([p for name, p in read[stage].items() if name.endswith("_labelling_pool.jsonl")], path)
            read["llm_labels"] = {labels.LLM_FILE: path}
            versions["llm_labels"] = version("llm_labels", {"prod/probing": "probing@1"})


def test_stages_read_inputs_of_the_same_versions(tmp_path):
    paths = world_of_researchers(tmp_path, with_orcid=False)
    same = {"prod/openalex_recent_unified": "openalex_recent_unified@1", "prod/dblp_unified": "dblp_unified@1"}
    metrics = {}
    for stage, run in stage_runs(tmp_path / "ok", paths, same):
        metrics[stage] = getattr(assets, f"{stage}_stage")(run)
        declared = next(s for s in assets.STAGES if s.name == stage)
        assert sorted(p.name for p in run.out_dir.iterdir()) == sorted(declared.outputs)
        assert metrics[stage]["orcid.skipped"]
    assert {(p["kind"], p["label"]) for p in metrics["gold_standard"]["record_preview"]} >= {("random", 0), ("random", 1)}
    assert metrics["gold_standard"]["dblp.test_pairs"] > 0 and metrics["gold_standard"]["dblp.label_by.llm"] > 0
    assert metrics["matching_evaluation"]["dblp.correspondences"] == metrics["decide_matches"]["dblp.correspondences"] > 0
    assert metrics["matching_evaluation"]["dblp.test.f1"] > 0.9
    other = {**same, "prod/openalex_recent_unified": "openalex_recent_unified@0"}
    stage, run = next(stage_runs(tmp_path / "other", paths, other))
    with pytest.raises(dg.Failure, match="another version"):
        assets.similarity_metrics_stage(run)


def test_a_stage_fails_on_outputs_of_other_versions():
    """gold_standard does not read similarity_metrics, but the rows of its pair labels and of the similarity table
    must be the same candidate pairs of blocking."""
    run = SimpleNamespace(env="prod", version={
        "gold_standard": version("gold_standard", {"prod/blocking": "blocking@0"}),
        "similarity_metrics": version("similarity_metrics", {"prod/blocking": "blocking@1"})}.get)
    with pytest.raises(dg.Failure, match="gold_standard and similarity_metrics read other versions of blocking"):
        assets.combine_scores_stage(run)


def test_the_gold_standard_fails_on_labels_of_another_pool():
    probing = {"prod/blocking": "blocking@1"}
    run = SimpleNamespace(env="prod", version={
        "blocking": version("blocking"), "probing": version("probing", probing),
        "llm_labels": version("llm_labels", {"prod/probing": "probing@0"})}.get)
    with pytest.raises(dg.Failure, match="llm_labels read another version of prod/probing"):
        assets.gold_standard_stage(run)
