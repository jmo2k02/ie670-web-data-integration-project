import hashlib
import json
import re

import numpy as np
import pandas as pd
import pytest

from researchers import CONFIG, SPLIT, rec, world_of_researchers
from wdi.identity_resolution import blocking, probing
from wdi.identity_resolution import similarity_metrics as sm

C = CONFIG["probing"]
SMALL = {**C, "random_test": [5, 5], "random_train_validation": [10, 10], "corner_test": 6,
         "corner_train_validation": 12}  # the world of 150 researchers has few eligible pairs
ORCID_ID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")


def pool_of(tmp_path, c=SMALL, with_orcid=True, n=150):
    paths = world_of_researchers(tmp_path, n=n, with_orcid=with_orcid)
    out, sim = tmp_path / "out", tmp_path / "sim"
    out.mkdir()
    sim.mkdir()
    sources = [s for s in ("dblp", "orcid") if f"{s}.jsonl" in paths]
    sm.run(paths["openalex_recent.jsonl"], {s: (paths[f"{s}.jsonl"], paths[f"{s}_candidates"]) if s in sources
                                            else None for s in ("dblp", "orcid")}, sim, CONFIG["similarity_metrics"])
    targets = {s: (paths[f"{s}.jsonl"], sim / sm.file(s)) if s in sources else None for s in ("dblp", "orcid")}
    res = probing.run(paths["openalex_recent.jsonl"], targets, out, c, SPLIT)
    pools = {s: [json.loads(line) for line in open(out / probing.file(s), encoding="utf-8")] for s in targets}
    return res, pools, {**paths, "sim": sim}, out


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return pool_of(tmp_path_factory.mktemp("probing"))


def eligible_of(paths, source="dblp"):
    seed, target = probing.identities(paths["openalex_recent.jsonl"]), probing.identities(paths[f"{source}.jsonl"])
    table = pd.read_parquet(paths["sim"] / sm.file(source))
    return table, probing.eligible(seed, target, table, source, SPLIT), seed, target


def test_eligible_pairs_have_an_id_on_both_records_in_one_split(world):
    res, pools, paths, _ = world
    table, pairs, seed, target = eligible_of(paths)
    assert len(pairs) == res["dblp"]["eligible_pairs"] < len(table)
    a, b = seed.orcid[pairs.s].to_numpy(), target.orcid[pairs.t].to_numpy()
    assert pd.notna(a).all() and pd.notna(b).all()
    assert (pairs.split == [blocking.split_for(o, SPLIT) for o in a]).all()
    assert (pairs.split == [blocking.split_for(o, SPLIT) for o in b]).all()
    assert (pairs.id_label == (a == b)).all() and set(pairs.id_label) == {0, 1}
    assert (pairs.pair_id == "dblp|" + pairs.source_id + "|" + pairs.openalex_id).all()


def test_random_part_per_group_of_splits(world):
    res, pools, _, _ = world
    for source in ("dblp", "orcid"):
        rows = pd.DataFrame(pools[source])
        assert len(rows) == res[source]["pool"] > 0 and rows.pair_id.is_unique
        rows = rows[rows.part == "random"]
        assert (rows.strategies.map(len) == 0).all() and (rows.probes.map(len) == 0).all()
        for group, frame in (("test", rows[rows.split == "test"]), ("train_validation", rows[rows.split != "test"])):
            assert [(frame.id_label == 1).sum(), (frame.id_label == 0).sum()] == SMALL[f"random_{group}"]
        assert (rows.reason == "random match").eq(rows.id_label == 1).all() and (rows.label_by == "llm").all()


def test_the_random_part_stays_when_the_probes_change(world, tmp_path):
    _, pools, _, _ = world
    other = {**SMALL, "base_probe": {**SMALL["base_probe"], "name": "name_monge_elkan", "rule": "non_linear"},
             "corner_test": 3}
    _, again, _, _ = pool_of(tmp_path, other)
    randoms = lambda rows: {r["pair_id"] for r in rows if r["part"] == "random"}
    assert randoms(again["dblp"]) == randoms(pools["dblp"])


def test_probes_are_named_by_their_settings():
    found = probing.probes(C)
    ids = [p["id"] for p in found]
    assert len(ids) == len(set(ids)) and all(re.fullmatch("[0-9a-f]{8}", i) for i in ids)
    for p in found:
        assert p["id"] == hashlib.sha1(json.dumps(p["settings"], sort_keys=True).encode()).hexdigest()[:8]
        assert probing.valid(p["settings"]) and len(p["reasons"]) == len(probing.metrics_of(p["settings"])) + 3
    alone = [p for p in found if p["family"] == "alone"]
    assert len(alone) == sum(map(len, probing.ATTRIBUTES.values()))
    assert {p["settings"]["selection"] for p in found} == set(probing.SELECTIONS)
    assert {p["settings"]["rule"] for p in found} == set(probing.RULES)
    assert all(p["settings"]["name_gate"] == C["non_linear_name_gate"] for p in found
               if p["settings"]["rule"] == "non_linear")
    assert not probing.valid({**dict.fromkeys(probing.ATTRIBUTES), "works": "title_overlap", "rule": "non_linear",
                              "selection": "all_above"})  # the non-linear rule needs a name and another metric
    assert [p["id"] for p in probing.probes(C)] == ids


def test_rules_and_thresholds():
    table = pd.DataFrame({"name_jaro_winkler": [0.9, 0.7, 1.0], "title_overlap": [0.5, 1.0, np.nan]})
    linear = {**dict.fromkeys(probing.ATTRIBUTES), "name": "name_jaro_winkler", "works": "title_overlap",
              "rule": "linear", "selection": "all_above"}
    assert np.allclose(probing.score(table, linear), [0.7, 0.85, 1.0])  # the mean of the known metrics
    gated = {**linear, "rule": "non_linear", "name_gate": 0.8}
    assert np.allclose(probing.score(table, gated), [0.5, 0.0, 0.0])  # the name gate, then the other metrics
    y, scores = np.array([0, 0, 0, 1, 0, 1, 1, 1]), np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
    cut = probing.thresholds(y, scores, 0.85)
    # best F1 at 0.4 (precision 0.8, recall 1: 0.889); at 0.3 F1 is 0.8 >= 0.85 * 0.889, at 0.2 only 0.727
    assert (cut["beta"], cut["train_f1"], cut["alpha"]) == (0.4, 0.8889, 0.3)
    assert probing.thresholds(np.ones(3), scores[:3], 0.9) is None


def test_corner_cases_of_each_strategy(world):
    res, pools, _, _ = world
    for source in ("dblp", "orcid"):
        rows = pd.DataFrame(pools[source])
        corner = rows[rows.part == "corner"]
        assert (corner.strategies.map(len) > 0).all() and corner.reason.str.len().gt(0).all()
        count = lambda strategy, test: int((corner.strategies.map(lambda s: strategy in s)
                                            & ((corner.split == "test") == test)).sum())
        assert count("metric", True) == SMALL["corner_test"] >= count("boundary", True) > 0  # few borderline pairs
        assert count("id_rule", True) == 0  # the test set takes the metric and boundary strategies only
        test = corner[corner.split == "test"]
        assert (test.strategies.map(len) == 1).all()  # the test corner cases of the two strategies are distinct
        assert count("metric", False) == SMALL["corner_train_validation"]
        assert ((corner.label_by == "id") == corner.strategies.map(lambda s: s == ["id_rule"])).all()
        metric = corner[corner.strategies.map(lambda s: "metric" in s)]
        assert metric.reason.str.contains("iD match with the lowest|iD non-match with the highest").all()
        boundary = corner[corner.strategies.map(lambda s: "boundary" in s)]
        assert (boundary.probes.map(len) > 0).all() and boundary.reason.str.contains("C = ").all()
        assert res[source]["corner_cases"]["test"] == {"metric": count("metric", True),
                                                       "boundary": count("boundary", True)}


def test_metric_extremes_take_turns():
    pairs = pd.DataFrame({"pair_id": [f"p{i}" for i in range(6)], "id_label": [1, 1, 1, 0, 0, 0],
                          "a": [0.1, 0.5, 0.9, 0.2, 0.6, 0.8], "b": [0.9, 0.2, 0.5, 0.9, 0.1, np.nan]})
    order = pd.Series(list("abcdef"), index=pairs.index)
    picked = probing.metric_extremes(pairs, ["a", "b"], 4, {"p0"}, order)
    assert list(picked) == ["p1", "p5", "p2", "p3"]  # a: lowest match (p0 skipped), highest non-match; then b
    assert "lowest a (0.500, rank 2 of 3)" in picked["p1"]["reason"]
    assert picked["p1"]["finders"] == {"a", "b"} and picked["p2"]["finders"] == {"b"}  # b read past p1 to take p2


def test_boundary_ranks_by_disagreement_with_a_quota():
    pairs = pd.DataFrame({"pair_id": [f"p{i}" for i in range(5)], "id_label": [1, 0, 1, 0, 1]})
    decided = pd.DataFrame({"x": [1, 1, 1, 0, 1], "y": [0, 1, 0, 0, 1], "z": [1, 0, 0, 0, 1],
                            "w": [0, 0, 0, 0, 1]}, dtype=bool)
    band = pd.DataFrame({"x": [1, 1, 1, 0, 1], "y": [0, 0, 0, 1, 0], "z": [0, 0, 0, 0, 0], "w": [0, 0, 0, 0, 0]},
                        dtype=bool)
    order = pd.Series(list("abcde"), index=pairs.index)
    picked = probing.boundary(pairs, decided, band, 2, set(), order)
    assert list(picked) == ["p0", "p3"]  # p0 and p1 split 2:2 (C = 1), but x's quota of 1 goes to p0; then y's p3
    assert picked["p0"]["finders"] == {"x"} and "(C = 1.00)" in picked["p0"]["reason"]
    assert list(probing.boundary(pairs, decided, band, 3, {"p0"}, order)) == ["p1", "p2", "p3"]  # quota 2 now


def test_strategies_without_pairs_pick_none():
    """Dev samples: the random part can take every eligible pair of a group."""
    pairs = pd.DataFrame({"pair_id": ["p0", "p1"], "id_label": [1, 0], "a": [0.1, 0.9]})
    order = pd.Series(["a", "b"], index=pairs.index)
    band = decided = pd.DataFrame({"x": [True, True]})
    assert probing.boundary(pairs, decided, band, 2, {"p0", "p1"}, order) == {}
    assert probing.metric_extremes(pairs, ["a"], 2, {"p0", "p1"}, order) == {}
    assert list(probing.metric_extremes(pairs[pairs.id_label == 1], ["a"], 2, set(), order)) == ["p0"]


def test_probing_json_explains_every_probe(world):
    _, _, _, out = world
    report = json.loads((out / "probing.json").read_text())
    assert set(report["reasons"]) >= {m for ms in probing.ATTRIBUTES.values() for m in ms}
    for p in report["dblp"]["probes"]:
        assert {"id", "settings", "reasons", "changes", "corner_cases_found", "corner_cases_only_it_found"} <= set(p)
        assert "skipped" in p or ({"beta", "alpha", "errors", "train_examples"} <= set(p) and p["alpha"] <= p["beta"])
    rows = [r for r in json.loads("[" + ",".join(open(out / probing.file("dblp")).read().split("\n")[:-1]) + "]")
            if r["part"] == "corner" and len(r["probes"]) == 1]
    only = sum(p["corner_cases_only_it_found"] for p in report["dblp"]["probes"])
    assert only == len(rows)


def test_the_same_pairs_are_drawn_whatever_else_changes():
    table = pd.DataFrame({"pair_id": [f"dblp|t{i}|A{i}" for i in range(50)]})
    picked = set(probing.draw(table, 5, 42).pair_id)
    fewer = table[~table.pair_id.isin(set(table.pair_id[:20]) - picked)]  # other pairs gone, in another order
    assert set(probing.draw(fewer.iloc[::-1], 5, 42).pair_id) == picked
    assert set(probing.draw(table, 5, 7).pair_id) != picked


def test_the_same_config_gives_the_same_pool(world, tmp_path):
    _, _, _, out = world
    _, _, _, again = pool_of(tmp_path)
    for name in probing.OUTPUTS:
        assert (again / name).read_text() == (out / name).read_text()


def test_the_labeller_sees_no_id_and_no_doi(world):
    _, pools, _, _ = world
    for row in pools["dblp"]:
        shown = json.dumps([row["openalex"], row["target"]])
        assert not ORCID_ID.search(shown) and "doi" not in shown and "10.9/" not in shown
        assert set(row["openalex"]) == {"name", "name_variants", "affiliation", "first_year", "last_year",
                                        "paper_count", "shared_titles", "titles", "links"}
        assert row["openalex"]["links"] == [f"https://openalex.org/{row['openalex_id']}"]
        assert row["target"]["links"][0] == f"https://dblp.org/pid/{row['source_id']}"
    orcid = pools["orcid"][0]
    assert orcid["target"]["links"] == [f"https://orcid.org/{orcid['source_id']}"]  # as asked: the profile link


def test_shared_titles_come_first(world):
    _, pools, _, _ = world
    row = max(pools["dblp"], key=lambda r: r["openalex"]["shared_titles"])
    titles, n = row["openalex"]["titles"], row["openalex"]["shared_titles"]
    assert 0 < n == row["target"]["shared_titles"] and len(titles) <= C["display_titles"]
    assert [t["shared"] for t in titles] == sorted((t["shared"] for t in titles), reverse=True)
    assert sum(t["shared"] for t in titles) == min(n, C["display_titles"])


def test_display_hides_impossible_years_and_orcid_homepages():
    a = rec("openalex", "A1", "Ada Lovelace", works=["x"], first=1990, last=10000)
    b = rec("dblp", "d1", "Ada Lovelace", works=["x"])
    b["homepage"] = "https://orcid.org/0000-0002-1825-0097"
    shown = probing.shown(a, b, C)
    assert (shown["first_year"], shown["last_year"]) == (1990, None) and shown["titles"][0]["shared"]
    assert probing.shown(b, a, C)["links"] == ["https://dblp.org/pid/d1"]
    b["homepage"] = "https://example.org/ada"
    assert probing.shown(b, a, C)["links"] == ["https://dblp.org/pid/d1", "https://example.org/ada"]


def test_display_hides_ids_and_dois_inside_texts():
    a = rec("openalex", "A1", "Emilio Corchado", variants=["Emilio [0000-0001-8560-3991] Corchado", "E. Corchado"],
            titles=["Corrigendum 10.1016/j.neucom.2020.01.001 to a paper"])
    shown = probing.shown(a, rec("dblp", "d1", "Emilio Corchado"), C)
    assert shown["name_variants"] == ["Emilio Corchado", "E. Corchado"]
    assert shown["titles"][0]["title"] == "Corrigendum to a paper"


def test_targets_without_eligible_pairs_are_skipped(tmp_path):
    files = {}
    for name, records in (("openalex", [rec("openalex", "A1", "Ada Lovelace", orcid="0000-0002-1825-0097")]),
                          ("dblp", [rec("dblp", "d1", "Ada Lovelace")])):  # no iD in DBLP
        files[name] = tmp_path / f"{name}.jsonl"
        files[name].write_text(json.dumps(records[0]) + "\n")
    candidates = tmp_path / "candidates.csv"
    candidates.write_text("id1,id2,blocking_routes,blocking_keys\nA1,d1,surname_initial,[]\n")
    sim, out = tmp_path / "sim", tmp_path / "out"
    sim.mkdir()
    out.mkdir()
    sm.run(files["openalex"], {"dblp": (files["dblp"], candidates), "orcid": None}, sim, CONFIG["similarity_metrics"])
    res = probing.run(files["openalex"], {"dblp": (files["dblp"], sim / sm.file("dblp")), "orcid": None}, out, C, SPLIT)
    assert res["dblp"]["skipped"].startswith("No candidate pair") and res["orcid"] == {"skipped": "no orcid version"}
    assert sorted(p.name for p in out.iterdir()) == sorted(probing.OUTPUTS)
    assert (out / probing.file("dblp")).read_text() == ""


def test_probes_without_both_labels_among_the_train_people_are_skipped(tmp_path):
    """Dev samples are small: a probe without a threshold is left out, the pool is still drawn."""
    table = pd.DataFrame({"s": [0, 1], "t": [0, 1], "openalex_id": ["A0", "A1"], "source_id": ["t0", "t1"],
                          **{m: [0.5, 0.6] for ms in probing.ATTRIBUTES.values() for m in ms},
                          "shared_titles": [0, 0], "openalex_name": ["a", "b"], "target_name": ["a", "b"]})
    pairs = table.assign(id_label=[1, 1], split=["train", "test"], pair_id=["dblp|t0|A0", "dblp|t1|A1"])
    found, decided, band = probing.run_probes(table, pairs, C, lambda m: None)
    assert all("skipped" in p for p in found) and decided.empty and band.empty
