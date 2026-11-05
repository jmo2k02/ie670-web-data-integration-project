import json
import random
from types import SimpleNamespace

import pandas as pd
import pytest

from wdi import matching as m
from wdi.config import CONFIG
from wdi.pipeline import assets
from wdi.schema import FIELDS

C = CONFIG["correspondences"]
STOP = set(C["affiliation_stopwords"])
LETTERS = str.maketrans("0123456789./", "abcdefghijkl")  # normalize() drops digits: titles must differ by letters


def rec(source, id_, name, works=(), titles=(), orcid=None, variants=(), affiliation=None, first=2010, last=2020):
    """works: ids of works with a DOI and a title derived from the id; titles: works with a title only."""
    works = [{"title": f"Paper about {w.translate(LETTERS)} and other things", "doi": f"10.9/{w}", "year": 2015,
              "venue": None} for w in works] + [{"title": t, "doi": None, "year": 2015, "venue": None} for t in titles]
    values = {"source": source, "source_id": id_, "name": name, "name_variants": list(variants), "orcid": orcid,
              "current_affiliation": affiliation, "country": None, "homepage": None, "paper_count": len(works),
              "first_publication_year": first, "last_publication_year": last, "citation_count": None, "h_index": None,
              "works": works}
    assert set(values) == set(FIELDS)
    return values


def person(*args, **kw):
    return m.person(rec("dblp", *args, **kw), STOP)


def test_blocking_keys():
    p = person("1", "Wei-Ling Wang", variants=["W. Wang"])
    assert m.name_key(p) == {"wang w"}
    assert m.name_key(person("2", "Madonna")) == set()
    swapped = [m.name_tokens(person(i, n)) for i, n in (("1", "Wei Wang"), ("2", "Wang Wei"))]
    assert swapped[0] == swapped[1] == {"wang wei"}


def test_blocked_gives_each_pair_once():
    left = [person("1", "Wei Wang", works=["a", "b"]), person("2", "Ada Lovelace", works=["c"])]
    right = [person("x", "W. Wang", works=["a", "b"]), person("y", "Bob Byron", works=["z"])]
    assert list(m.blocked(left, right, m.shared_title)) == [0]  # two shared titles, one pair
    table = m.candidates(left, right, ["name_key", "shared_title"])
    assert table.to_dict("records") == [{"l": 0, "r": 0, "name_key": True, "shared_title": True}]


def test_year_and_pair_features():
    assert m.year_sim(2010, 2015) == 0.5 and m.year_sim(2000, 2020) == 0
    a = person("1", "Ada Lovelace", works=["a", "b", "c"], affiliation="University of London")
    b = person("x", "Ada Lovelace", works=["a", "b"], affiliation="London School of Economics")
    f = dict(zip(["jw", "lev", "tok", "titles", "title_overlap", *m.OTHER], m.pair_features(a, b)))
    assert f["jw"] == f["lev"] == f["tok"] == 1 and f["titles"] == 2 and f["title_overlap"] == 1
    assert f["affiliation_overlap"] == 1  # 'london' of one token against the shorter side


def test_co_authors_are_not_mutual_best():
    # the student's works are all also the advisor's; only the advisor's DBLP record is the true partner
    left = [person("advisor", "Ann Smith", works=list("abcdefgh")), person("student", "Bob Jones", works=list("abc"))]
    right = [person("a", "Ann Smith", works=list("abcdefgh"))]
    table = m.features(left, right, m.candidates(left, right, ["shared_title"]))
    assert list(table.mutual_best) == [True, False] and list(table.best_left) == [True, True]
    assert list(m.title_partners(table, 5)) == [True, False]


def test_title_partners_same_as_overlap_rule(tmp_path):
    # a tie has no partner
    left = [person("1", "A B", works=list("abcde"))]
    right = [person("x", "A B", works=list("abcde")), person("y", "C D", works=list("abcde"))]
    table = m.features(left, right, m.candidates(left, right, ["shared_title"]))
    assert not m.title_partners(table, 5).any()


def test_orcid_is_no_feature():
    assert not [c for c in m.FEATURE_SETS["all"] if "orcid" in c]
    a, b = person("1", "Ada Lovelace", works=["a"], orcid="1"), person("x", "Ada Lovelace", works=["a"], orcid="2")
    without = [m.person(rec("dblp", i, "Ada Lovelace", works=["a"]), STOP) for i in "1x"]
    assert repr(m.pair_features(a, b)) == repr(m.pair_features(*without))  # NaN != NaN


def test_dois_are_no_matching_attribute():
    def with_dois(id_, dois, topic):
        r = rec("dblp", id_, "Ada Lovelace")
        r["works"] = [{"title": f"A long paper {k} about {topic}", "doi": d, "year": 2015, "venue": None}
                      for k, d in zip(("one", "two"), dois)]
        return m.person(r, STOP)

    assert not [c for c in m.FEATURE_SETS["all"] if "doi" in c]
    same_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "looms")
    assert m.pair_features(*same_dois)[3] == 0 and not len(m.blocked(*([p] for p in same_dois), m.shared_title))
    same_titles = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "engines")
    other_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.2/y", "10.2/z"], "engines")
    assert repr(m.pair_features(*same_titles)) == repr(m.pair_features(*other_dois))


def test_labels():
    left = [person("1", "A B", orcid="1"), person("2", "A B", orcid="2"), person("3", "A B")]
    right = [person("x", "A B", orcid="1")]
    table = pd.DataFrame({"l": [0, 1, 2], "r": [0, 0, 0]})
    assert m.labels(left, right, table).fillna(-1).tolist() == [1, 0, -1]


def test_select_one_to_one():
    pairs = pd.DataFrame({"l": [0, 0, 1], "r": [0, 1, 0], "score": [0.9, 0.8, 0.7]})
    assert len(m.select(pairs, "all_above")) == 3
    for how in ("greedy", "stable"):
        assert list(m.select(pairs, how).index) == [0]
    assert sorted(zip(*(m.select(pairs, "bipartite")[c] for c in "lr"))) == [(0, 1), (1, 0)]  # sum 1.5 beats 0.9


def test_closed_world_counts_only_allowed_records():
    left = [person(str(i), "A B", orcid=str(i)) for i in range(40)] + [person("none", "A B")]
    right = [person(f"x{i}", "A B", orcid=str(i)) for i in range(40)]
    world = m.ClosedWorld(left, right, excluded={0})
    assert len(world.truth) == 40 and len(world.halves["dev"]) + len(world.halves["held_out"]) == 40
    pairs = pd.DataFrame({"l": [0, 1, 2, 40], "r": [0, 1, 3, 0]})
    s = world.score(pairs)
    assert (s["true_positives"], s["false_positives"], s["unverified"], s["known_pairs"]) == (1, 1, 1, 39)


def world_of_researchers(tmp_path, n=150):
    """Researchers with an iD in both sets, some with a namesake or a co-author present on one side only."""
    rng = random.Random(1)
    left, right = [], []
    for i in range(n):
        family = f"family{chr(97 + i % 26)}{chr(97 + i // 26)}"
        name = f"Anna {family}"
        works = [f"10.1/{i}.{k}" for k in range(rng.randint(4, 30))]
        left.append(rec("dblp", f"d{i}", name, works=works, orcid=str(i) if i % 5 else None))
        right.append(rec("openalex", f"a{i}", name, works=works[:-1], orcid=str(i)))
        if i % 3 == 0:  # another person with the same name in DBLP
            left.append(rec("dblp", f"n{i}", name, works=[f"10.2/{i}.{k}" for k in range(6)], orcid=f"n{i}"))
        if i % 3 == 1:  # a co-author in DBLP only
            left.append(rec("dblp", f"c{i}", f"Carl {family}x", works=works[:3], orcid=f"c{i}"))
    paths = []
    for name, records in (("dblp.jsonl", left), ("openalex.jsonl", right)):
        path = tmp_path / name
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        paths.append(path)
    return paths


def small_config(**kw):
    return {**C, "matchers": ["rule", "logreg"], "feature_sets": ["name", "name_works"], "gold_pairs": 200, **kw}


def test_run_end_to_end(tmp_path):
    left, right = world_of_researchers(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    res = m.run(left, right, out, small_config())
    assert len(res["models"]) == 4
    assert res["final"]["features"] == "name_works"  # the name alone cannot tell the namesakes apart
    assert res["final"]["held_out"]["f1"] > 0.9
    rows = [json.loads(line) for line in open(out / "correspondences.jsonl")]
    assert len(rows) == res["final"]["correspondences"] and rows[0]["pair_id"] == f"{rows[0]['dblp_id']}|{rows[0]['openalex_id']}"
    assert {g["split"] for g in map(json.loads, open(out / "gold.jsonl"))} == {"train", "validation", "test"}
    assert json.loads((out / "evaluation.json").read_text())["final"]["matcher"] == res["final"]["matcher"]
    for line in open(out / "hand_check.jsonl"):
        assert json.loads(line)["same_person"] is None


def test_gold_splits_share_no_record(tmp_path):
    paths = world_of_researchers(tmp_path)
    left, right = m.people(paths[0], STOP), m.people(paths[1], STOP)
    table = m.features(left, right, m.candidates(left, right, C["blockers"]))
    table["label"] = m.labels(left, right, table)
    pairs = m.gold(table, 200, 42)
    for side in "lr":
        assert (pairs.groupby(side).split.nunique() == 1).all()
    assert pairs.label.notna().all() and set(pairs.kind) >= {"random_match", "random_non_match"}
    assert pairs.equals(m.gold(table, 200, 42))  # the same seed gives the same gold standard


def test_run_needs_works(tmp_path):
    left, right = world_of_researchers(tmp_path)
    right.write_text(json.dumps(rec("openalex", "a", "Anna B")) + "\n")
    with pytest.raises(ValueError, match="has no works"):
        m.run(left, right, tmp_path, small_config())


def test_stage_without_works_writes_no_correspondences(tmp_path):
    left, right = world_of_researchers(tmp_path)
    right.write_text(json.dumps(rec("openalex", "a", "Anna B")) + "\n")
    out = tmp_path / "out"
    out.mkdir()
    run = SimpleNamespace(input=lambda asset, name: {"dblp.jsonl": left, "openalex.jsonl": right}[name], out_dir=out,
                          output=lambda name: out / name, config=small_config(), log=None)
    metrics = assets.correspondences(run)
    assert metrics["correspondences"] == 0 and "has no works" in metrics["skipped"]
    assert "skipped" in json.loads((out / "evaluation.json").read_text())
    assert (out / "correspondences.jsonl").read_text() == ""
