import hashlib
import json
import random
from types import SimpleNamespace

import dagster as dg
import pandas as pd
import pytest

from wdi import blocking
from wdi import identity_resolution as ir
from wdi.config import CONFIG
from wdi.pipeline import assets
from wdi.schema import FIELDS

C = CONFIG["identity_resolution"]
B = CONFIG["blocking"]
STOP = set(C["affiliation_stopwords"])
SPLIT = B["split_seed"]


def orcid(i) -> str:
    """A checksum-valid ORCID iD for a number (blocking.checked_orcid drops invalid ones)."""
    digits = f"{int(hashlib.md5(str(i).encode()).hexdigest(), 16) % 10**15:015d}"
    total = 0
    for d in digits:
        total = (total + int(d)) * 2
    check = (12 - total % 11) % 11
    full = digits + ("X" if check == 10 else str(check))
    return "-".join(full[i:i + 4] for i in range(0, 16, 4))


def rec(source, id_, name, works=(), titles=(), orcid=None, variants=(), affiliation=None, first=2010, last=2020):
    """works: ids of works with a DOI and a title derived from the id; titles: works with a title only."""
    works = [{"title": f"A study of the topic {w} and other things", "doi": f"10.9/{w}", "year": 2015, "venue": None}
             for w in works] + [{"title": t, "doi": None, "year": 2015, "venue": None} for t in titles]
    values = {"source": source, "source_id": id_, "name": name, "name_variants": list(variants), "orcid": orcid,
              "current_affiliation": affiliation, "country": None, "homepage": None, "paper_count": len(works),
              "first_publication_year": first, "last_publication_year": last, "citation_count": None, "h_index": None,
              "works": works}
    assert set(values) == set(FIELDS)
    return values


def person(*args, **kw):
    return ir.person(rec("dblp", *args, **kw), STOP, C["min_title_tokens"])


def test_year_and_pair_features():
    assert ir.year_sim(2010, 2015) == 0.5 and ir.year_sim(2000, 2020) == 0
    a = person("1", "Ada Lovelace", works=["a", "b", "c"], affiliation="University of London")
    b = person("x", "Ada Lovelace", works=["a", "b"], affiliation="London School of Economics")
    f = dict(zip(["jw", "lev", "tok", "titles", "title_overlap", *ir.OTHER], ir.pair_features(a, b)))
    assert f["jw"] == f["lev"] == f["tok"] == 1 and f["titles"] == 2 and f["title_overlap"] == 1
    assert f["affiliation_overlap"] == 1  # 'london' of one token against the shorter side


def test_namesakes_are_not_mutual_best():
    # two DBLP records with the seed author's name; only the one with the shared works is the person
    seed = [person("a", "Ann Smith", works=list("abcdefgh"))]
    target = [person("ann1", "Ann Smith", works=list("abcdefg")), person("ann2", "Ann Smith", works=list("xyz"))]
    table = ir.features(seed, target, pd.DataFrame({"s": [0, 0], "t": [0, 1]}))
    assert list(table.mutual_best) == [True, False]
    assert list(ir.title_partners(table, 5)) == [True, False]


def test_title_partners_have_no_tie():
    seed = [person("1", "A B", works=list("abcde"))]
    target = [person("x", "A B", works=list("abcde")), person("y", "A B", works=list("abcde"))]
    table = ir.features(seed, target, pd.DataFrame({"s": [0, 0], "t": [0, 1]}))
    assert not ir.title_partners(table, 5).any()


def test_orcid_is_no_feature():
    assert not [c for c in ir.FEATURE_SETS["all"] if "orcid" in c]
    a, b = person("1", "Ada Lovelace", works=["a"], orcid=orcid(1)), person("x", "Ada Lovelace", works=["a"], orcid=orcid(2))
    without = [person(i, "Ada Lovelace", works=["a"]) for i in "1x"]
    assert repr(ir.pair_features(a, b)) == repr(ir.pair_features(*without))  # NaN != NaN


def test_dois_are_no_matching_attribute():
    def with_dois(id_, dois, topic):
        r = rec("dblp", id_, "Ada Lovelace")
        r["works"] = [{"title": f"A long paper {k} about {topic}", "doi": d, "year": 2015, "venue": None}
                      for k, d in zip(("one", "two"), dois)]
        return ir.person(r, STOP, C["min_title_tokens"])

    assert not [c for c in ir.FEATURE_SETS["all"] if "doi" in c]
    same_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "looms")
    assert ir.pair_features(*same_dois)[3] == 0
    same_titles = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "engines")
    other_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.2/y", "10.2/z"], "engines")
    assert repr(ir.pair_features(*same_titles)) == repr(ir.pair_features(*other_dois))


def test_labels_and_splits_follow_the_people():
    ids = [orcid(i) for i in range(200)]
    seed = [person(f"s{i}", "A B", orcid=o) for i, o in enumerate(ids)]
    target = [person(f"t{i}", "A B", orcid=o) for i, o in enumerate(ids)] + [person("none", "A B")]
    table = pd.DataFrame({"s": [0, 0, 0, *range(200)], "t": [0, 1, 200, *range(200)]})
    assert ir.labels(seed, target, table).fillna(-1).tolist()[:3] == [1, 0, -1]
    split = ir.splits(seed, target, table, SPLIT)
    assert split[2] is None  # no iD
    assert split[3:].tolist() == [blocking.split_for(o, SPLIT) for o in ids]  # the split of blocking
    assert split[1] in (None, blocking.split_for(ids[0], SPLIT))


def test_select_one_to_one():
    pairs = pd.DataFrame({"s": [0, 0, 1], "t": [0, 1, 0], "score": [0.9, 0.8, 0.7]})
    assert len(ir.select(pairs, "all_above")) == 3
    for how in ("greedy", "stable"):
        assert list(ir.select(pairs, how).index) == [0]
    assert sorted(zip(*(ir.select(pairs, "bipartite")[c] for c in "st"))) == [(0, 1), (1, 0)]  # sum 1.5 beats 0.9


def test_closed_world_scores_per_split():
    ids = [orcid(i) for i in range(60)]
    seed = [person(f"s{i}", "A B", orcid=o) for i, o in enumerate(ids)]
    target = [person(f"t{i}", "A B", orcid=o) for i, o in enumerate(ids)] + [person("none", "A B")]
    world = ir.ClosedWorld(seed, target, SPLIT)
    assert len(world.truth) == 60 and sum(map(len, world.splits.values())) == 60
    test = sorted(world.splits["test"])
    pairs = pd.DataFrame({"s": [test[0], test[0], 0], "t": [test[0], test[1], 60]})
    s = world.score(pairs, "test")
    assert (s["true_positives"], s["false_positives"], s["unverified"], s["known_pairs"]) == (1, 1, 0, len(test))
    assert world.score(pairs)["unverified"] == 1
    twin = target + [person("twin", "A B", orcid=ids[test[0]])]  # the iD on two records: no known pair
    world = ir.ClosedWorld(seed, twin, SPLIT)
    s = world.score(pd.DataFrame({"s": [test[0], test[0]], "t": [test[0], 61]}), "test")
    assert (s["true_positives"], s["false_positives"], s["known_pairs"]) == (0, 0, len(test) - 1)
    assert s["recall"] <= 1


def world_of_researchers(tmp_path, n=150):
    """Researchers with an iD in both sets, some with a namesake in DBLP, some DBLP records without iD."""
    rng = random.Random(1)
    seed, target = [], []
    for i in range(n):
        family = f"family{chr(97 + i % 26)}{chr(97 + i // 26)}"
        name = f"Anna {family}"
        works = [f"{i} {k}" for k in range(rng.randint(4, 30))]
        seed.append(rec("openalex", f"A{i}", name, works=works[:-1], orcid=orcid(i)))
        target.append(rec("dblp", f"d{i}", name, works=works, orcid=orcid(i) if i % 5 else None))
        if i % 3 == 0:  # another person with the same name in DBLP
            target.append(rec("dblp", f"n{i}", name, works=[f"other {i} {k}" for k in range(6)], orcid=orcid(f"n{i}")))
    paths = {}
    for name, records in (("openalex_recent.jsonl", seed), ("dblp.jsonl", target)):
        paths[name] = tmp_path / name
        paths[name].write_text("".join(json.dumps(r) + "\n" for r in records))
    blocked = tmp_path / "blocking"
    blocked.mkdir()
    blocking.run(paths["openalex_recent.jsonl"], {"dblp": paths["dblp.jsonl"], "orcid": None}, blocked, B)
    paths["candidates"] = blocked / blocking.files("dblp")["candidates"]
    return paths


def small_config(**kw):
    return {**C, "matchers": ["rule", "logreg"], "feature_sets": ["name", "name_works"], "gold_pairs": 200, **kw}


def test_run_end_to_end(tmp_path):
    paths = world_of_researchers(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    res = ir.run(paths["openalex_recent.jsonl"], {"dblp": (paths["dblp.jsonl"], paths["candidates"]), "orcid": None},
                 out, small_config(), SPLIT)
    dblp = res["dblp"]
    assert res["orcid"] == {"skipped": "no orcid version"}
    assert len(dblp["models"]) == 4
    assert dblp["final"]["features"] == "name_works"  # the name alone cannot tell the namesakes apart
    assert dblp["final"]["test_all_pairs"]["f1"] > 0.9
    rows = [json.loads(line) for line in open(out / "correspondences.jsonl")]
    assert len(rows) == dblp["final"]["correspondences"]
    assert rows[0]["pair_id"] == f"dblp|{rows[0]['source_id']}|{rows[0]['openalex_id']}"
    gold = [json.loads(line) for line in open(out / "gold.jsonl")]
    assert {g["split"] for g in gold} == {"train", "validation", "test"}
    assert json.loads((out / "evaluation.json").read_text())["dblp"]["final"]["matcher"] == dblp["final"]["matcher"]
    checks = [json.loads(line) for line in open(out / "hand_check.jsonl")]
    assert checks and all(c["same_person"] is None for c in checks)


def test_gold_pairs_stay_in_the_split_of_their_people(tmp_path):
    paths = world_of_researchers(tmp_path)
    seed = ir.people(paths["openalex_recent.jsonl"], STOP, C["min_title_tokens"])
    target = ir.people(paths["dblp.jsonl"], STOP, C["min_title_tokens"])
    table = ir.features(seed, target, ir.candidates(seed, target, paths["candidates"]))
    table["label"] = ir.labels(seed, target, table)
    table["split"] = ir.splits(seed, target, table, SPLIT)
    pairs = ir.gold(table, 200, 42)
    for side in "st":
        assert (pairs.groupby(side).split.nunique() == 1).all()
    assert pairs.label.notna().all() and set(pairs.kind) >= {"random_match", "random_non_match"}
    assert pairs.equals(ir.gold(table, 200, 42))  # the same seed gives the same gold standard


def test_candidates_of_other_versions_fail(tmp_path):
    paths = world_of_researchers(tmp_path)
    seed = ir.people(paths["openalex_recent.jsonl"], STOP, C["min_title_tokens"])
    with pytest.raises(ir.NotEnoughData, match="other input versions"):
        ir.candidates(seed, seed, paths["candidates"])


def stage_run(tmp_path, paths, blocking_inputs):
    out = tmp_path / "stage"
    out.mkdir()
    versions = {"blocking": SimpleNamespace(inputs=blocking_inputs, config=B),
                "openalex_recent_unified": SimpleNamespace(asset="prod/openalex_recent_unified", id="oa@1"),
                "dblp_unified": SimpleNamespace(asset="prod/dblp_unified", id="dblp@1"), "orcid_unified": None}
    files = {"openalex_recent.jsonl": paths["openalex_recent.jsonl"], "dblp.jsonl": paths["dblp.jsonl"],
             blocking.files("dblp")["candidates"]: paths["candidates"]}
    return SimpleNamespace(input=lambda asset, name: files[name], version=versions.get, out_dir=out,
                           output=lambda name: out / name, config=small_config(), log=None)


def test_stage_reads_candidates_of_the_same_versions(tmp_path):
    paths = world_of_researchers(tmp_path)
    run = stage_run(tmp_path, paths, {"prod/openalex_recent_unified": "oa@1", "prod/dblp_unified": "dblp@1"})
    metrics = assets.identity_resolution_stage(run)
    assert metrics["dblp.correspondences"] > 0 and metrics["orcid.skipped"]
    stage = next(s for s in assets.STAGES if s.name == "identity_resolution")
    assert sorted(p.name for p in run.out_dir.iterdir()) == sorted(stage.outputs)
    (tmp_path / "x").mkdir()
    other = stage_run(tmp_path / "x", paths, {"prod/openalex_recent_unified": "oa@0", "prod/dblp_unified": "dblp@1"})
    with pytest.raises(dg.Failure, match="another version"):
        assets.identity_resolution_stage(other)
