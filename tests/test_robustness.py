import json

import numpy as np
import pandas as pd

from wdi.reports import robustness as rb
from wdi.identity_resolution import combine_scores as cs
from wdi.identity_resolution import similarity_metrics as sm


def test_works_compare_as_normalized_title_and_year():
    old = {"works": [{"title": "Deep Learning!", "year": 2015, "doi": "10.1/x"}], "paper_count": 3.0}
    new = {"works": [{"title": "deep learning", "year": 2015.0, "doi": None}], "paper_count": 3}
    assert rb.differences(old, new, ["works", "paper_count"]) == {}
    new["works"].append({"title": "Attention", "year": 2017})
    diff = rb.differences(old, new, ["works"])["works"]
    assert (diff["added"], diff["removed"], diff["added_examples"]) == (1, 0, [["attention", 2017]])


def test_profiles_count_changed_added_and_removed_records():
    old = {"a": {"name": "A", "works": []}, "b": {"name": "B", "works": []}, "c": {"name": "C"}}
    new = {"a": {"name": "A", "works": []}, "b": {"name": "B.", "works": []}, "d": {"name": "D"}}
    rows, numbers = rb.profiles(old, new, {"a", "b", "c", "d"})
    assert {r["source_id"]: r["status"] for r in rows} == {"a": "unchanged", "b": "changed", "c": "removed",
                                                          "d": "added"}
    assert numbers["records_changed_pct"] == 75.0 and numbers["records_changed_pct.name"] == 50.0


def test_identification_status():
    assert [rb.identification(*p) for p in [("x", "x"), (None, "x"), ("x", None), ("x", "y"), (None, None)]] == \
        ["same", "new", "lost", "switched", "none"]
    counted = rb.counted(["same", "same", "new", "lost", "switched", "none"], 6)
    assert counted["identified_differently_pct"] == 50.0 and counted["none"] == 1


def per_target(old: dict, new: dict) -> dict:
    """{target: {old, a}} of correspondences {openalex id: target id}."""
    rows = lambda m: {oa: {"source_id": t} for oa, t in m.items()}
    return {"dblp": {"old": rows(old), "a": rows(new)}}


def test_cause_of_a_fused_change():
    targets = per_target({"A1": "d1", "A2": "d2", "A3": "d3"}, {"A1": "d9", "A2": "d2", "A3": "d3"})
    changed = {"dblp": {"d2"}}
    assert rb.cause("A1", targets, changed) == "match_changed"
    assert rb.cause("A2", targets, changed) == "source_changed"
    assert rb.cause("A3", targets, changed) == "neither"


def test_fused_changes(tmp_path):
    old = [{"openalex_id": "A1", "name": "Ann", "works": [{"title": "T", "year": 2020}]},
           {"openalex_id": "A2", "name": "Bob", "works": []}]
    new = [{"openalex_id": "A1", "name": "Ann", "works": [{"title": "T", "year": 2020}, {"title": "U", "year": 2021}]},
           {"openalex_id": "A3", "name": "Cy", "works": []}]
    for name, rows in (("old.jsonl", old), ("new.jsonl", new)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
    targets = per_target({"A1": "d1", "A2": "d2"}, {"A1": "d1", "A3": "d3"})
    out = rb.fused_changes(tmp_path / "old.jsonl", tmp_path / "new.jsonl", targets, {"dblp": {"d1"}},
                           tmp_path / "changes.jsonl")
    rows = {r["openalex_id"]: r for r in map(json.loads, open(tmp_path / "changes.jsonl"))}
    assert {k: r["cause"] for k, r in rows.items()} == {"A1": "source_changed", "A2": "match_changed",
                                                         "A3": "match_changed"}
    assert out["changed_pct"] == 100.0 and out["changed_pct.works"] == 100.0 and out["cause.neither"] == 0


def test_the_fixed_model_is_the_winner_of_compare_models():
    """The control refits the winner with its hyperparameters: it scores like the model compare_models chose."""
    rng = np.random.default_rng(1)
    train = pd.DataFrame({c: rng.random(80) for c in sm.FEATURE_SETS["name"]}).assign(s=np.arange(80) // 2)
    train["label"] = (train.name_jaro_winkler + 0.2 * rng.random(80) > 0.6).astype(float)
    for matcher in ("logreg", "random_forest", "xgboost"):
        score, params, _ = cs.fit_matcher(matcher, sm.FEATURE_SETS["name"], train, {}, 42)
        fixed = rb.fixed_model({"features": "name", "matcher": matcher, "params": params}, train, {}, 42)
        assert np.allclose(score(train), fixed(train), rtol=0, atol=1e-12), matcher  # RF sums trees in threads


def test_control_differences_name_the_pairs():
    old = [{"pair_id": "p1", "score": 0.9}, {"pair_id": "p2", "score": 0.8}]
    new = [{"pair_id": "p1", "score": 0.91}, {"pair_id": "p3", "score": 0.7}]
    d = rb.control_differences(old, new)
    assert (d["missing"], d["extra"], d["other_score"]) == (1, 1, 1)
