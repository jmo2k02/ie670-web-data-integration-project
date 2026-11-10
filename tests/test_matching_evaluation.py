"""The matching stages as a chain: equal to the single matching stage they replace, and wired as pipeline stages."""

import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

import dagster as dg
import pytest

from researchers import B, STAGES, config, match, world_of_researchers
from wdi.identity_resolution import blocking
from wdi.pipeline import assets

BEFORE_SPLIT = Path(__file__).parent / "data" / "matching_before_split"
SMALL = {"matchers": ["rule", "logreg"], "feature_sets": ["name", "name_works"], "gold_pairs": 200}


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    """The outputs of every matching stage on 100 researchers in DBLP and ORCID, with the matchers that give the same
    scores in every run (random_forest sums its trees in threads, in any order). XGBoost gives the same scores on
    any number of threads. The feature sets of the single stage, so the outputs can be compared with it."""
    from wdi.identity_resolution import combine_scores

    def one_thread(name, seed):  # the same model in a fraction of the time when other processes keep the CPUs busy
        model, grid = learner(name, seed)
        return (model.set_params(n_jobs=1) if name == "xgboost" else model), grid

    learner = combine_scores.learner
    tmp = tmp_path_factory.mktemp("chain")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(combine_scores, "learner", one_thread)
        return match(world_of_researchers(tmp, n=100), tmp / "out", config(matchers=["rule", "logreg", "xgboost"],
                                                                            feature_sets=["name", "name_works", "all"]))


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_same_results_as_the_single_matching_stage(chain):
    """BEFORE_SPLIT: the outputs of wdi.matching.run, the stage before it was split (commit a99f2d3), on the same
    researchers and config."""
    gold = lines(chain["gold_standard"]["gold_standard.jsonl"])
    assert all(g.pop("pair_id") == f"{g['source']}|{g['source_id']}|{g['openalex_id']}" for g in gold)
    assert gold == lines(BEFORE_SPLIT / "gold.jsonl")
    for stage, name in (("decide_matches", "correspondences.jsonl"), ("matching_evaluation", "hand_check.jsonl"),
                        ("matching_evaluation", "evaluation.json")):
        assert chain[stage][name].read_text(encoding="utf-8") == (BEFORE_SPLIT / name).read_text(encoding="utf-8")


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


def test_only_the_evaluation_reads_the_test_split(chain, tmp_path):
    """Other test labels change no model and no correspondence."""
    from wdi.identity_resolution import combine_scores, decide_matches, gold_standard

    gold = lines(chain["gold_standard"][gold_standard.GOLD])
    flipped = dict(chain["gold_standard"], **{gold_standard.GOLD: tmp_path / gold_standard.GOLD})
    flipped[gold_standard.GOLD].write_text("".join(
        json.dumps({**g, "label": 1 - g["label"]} if g["split"] == "test" else g) + "\n" for g in gold))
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


def test_only_blocking_and_gold_standard_read_the_orcid_id():
    """The iD: a record's "orcid" field, Person.orcid, the helpers of blocking. "orcid" alone names the source."""
    reads_id = re.compile(r"""\[\s*["']orcid["']\s*\]|get\(\s*["']orcid["']|\.orcid\b|\w_orcid\b|\bsplit_for\b""")
    package = Path(blocking.__file__).parent
    assert reads_id.findall((package / "gold_standard.py").read_text(encoding="utf-8"))
    for path in package.glob("*.py"):
        if path.name not in ("blocking.py", "gold_standard.py"):
            assert not reads_id.findall(path.read_text(encoding="utf-8")), path.name
    for stage in STAGES:
        assert not reads_id.findall(inspect.getsource(getattr(assets, f"{stage}_stage")))


def version(asset: str, inputs: dict | None = None, config_: dict | None = None):
    return SimpleNamespace(asset=f"prod/{asset}", id=f"{asset}@1", inputs=inputs or {}, config=config_ or {})


def stage_runs(tmp_path, paths: dict, blocking_inputs: dict):
    """A fake StageRun per matching stage that reads the outputs of the stages before it."""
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


def test_stages_read_inputs_of_the_same_versions(tmp_path):
    paths = world_of_researchers(tmp_path, with_orcid=False)
    same = {"prod/openalex_recent_unified": "openalex_recent_unified@1", "prod/dblp_unified": "dblp_unified@1"}
    metrics = {}
    for stage, run in stage_runs(tmp_path / "ok", paths, same):
        metrics[stage] = getattr(assets, f"{stage}_stage")(run)
        declared = next(s for s in assets.STAGES if s.name == stage)
        assert sorted(p.name for p in run.out_dir.iterdir()) == sorted(declared.outputs)
        assert metrics[stage]["orcid.skipped"]
    assert {p["kind"] for p in metrics["gold_standard"]["record_preview"]} >= {"random_match", "corner_same_name"}
    assert metrics["matching_evaluation"]["dblp.correspondences"] == metrics["decide_matches"]["dblp.correspondences"] > 0
    assert metrics["matching_evaluation"]["dblp.test.f1"] > 0.9
    other = {**same, "prod/openalex_recent_unified": "openalex_recent_unified@0"}
    stage, run = next(stage_runs(tmp_path / "other", paths, other))
    with pytest.raises(dg.Failure, match="another version"):
        assets.similarity_metrics_stage(run)


def test_a_stage_fails_on_outputs_of_other_versions():
    run = SimpleNamespace(version={"gold_standard": version("gold_standard", {"prod/similarity_metrics": "x@0"}),
                                   "similarity_metrics": version("similarity_metrics")}.get)
    with pytest.raises(dg.Failure, match="gold_standard read another version of prod/similarity_metrics"):
        assets.combine_scores_stage(run)


def test_decide_matches_fails_on_scores_of_other_similarities():
    """decide_matches does not read similarity_metrics, but its two inputs must have read the same version of it."""
    run = SimpleNamespace(env="prod", version={
        "gold_standard": version("gold_standard", {"prod/similarity_metrics": "similarity_metrics@1"}),
        "combine_scores": version("combine_scores", {"prod/similarity_metrics": "similarity_metrics@0",
                                                     "prod/gold_standard": "gold_standard@1"})}.get)
    with pytest.raises(dg.Failure, match="combine_scores and gold_standard read other versions of similarity_metrics"):
        assets.decide_matches_stage(run)
