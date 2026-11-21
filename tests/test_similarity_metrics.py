import dataclasses

import pandas as pd
import pytest

from researchers import config, rec, world_of_researchers
from wdi.identity_resolution import blocking, records
from wdi.identity_resolution import similarity_metrics as sm
from wdi.identity_resolution.evaluation import title_partners

C = config()["similarity_metrics"]
STOP = set(C["affiliation_stopwords"])


def person(*args, **kw):
    return records.person(rec("dblp", *args, **kw), STOP, C["min_title_tokens"])


def test_year_and_pair_features():
    assert sm.year_sim(2010, 2015) == 0.5 and sm.year_sim(2000, 2020) == 0
    a = person("1", "Ada Lovelace", works=["a", "b", "c"], affiliation="University of London")
    b = person("x", "Ada Lovelace", works=["a", "b"], affiliation="London School of Economics")
    f = dict(zip(["jw", "lev", "tok", "titles", "title_overlap", *sm.OTHER], sm.pair_features(a, b)))
    assert f["jw"] == f["lev"] == f["tok"] == 1 and f["titles"] == 2 and f["title_overlap"] == 1
    assert f["affiliation_overlap"] == 1  # 'london' of one token against the shorter side


def test_namesakes_are_not_mutual_best():
    # two DBLP records with the seed author's name; only the one with the shared works is the person
    seed = [person("a", "Ann Smith", works=list("abcdefgh"))]
    target = [person("ann1", "Ann Smith", works=list("abcdefg")), person("ann2", "Ann Smith", works=list("xyz"))]
    table = sm.features(seed, target, pd.DataFrame({"s": [0, 0], "t": [0, 1]}))
    assert list(table.mutual_best) == [True, False]
    assert list(title_partners(table, 5)) == [True, False]


def test_title_partners_have_no_tie():
    seed = [person("1", "A B", works=list("abcde"))]
    target = [person("x", "A B", works=list("abcde")), person("y", "A B", works=list("abcde"))]
    table = sm.features(seed, target, pd.DataFrame({"s": [0, 0], "t": [0, 1]}))
    assert not title_partners(table, 5).any()


def test_orcid_is_no_metric():
    assert not [c for c in sm.METRICS + sm.PAIR if "orcid" in c]
    assert "orcid" not in {f.name for f in dataclasses.fields(records.Person)}
    a, b = person("1", "Ada Lovelace", works=["a"], orcid="0000-0002-1825-0097"), person("x", "Ada Lovelace", works=["a"])
    without = [person(i, "Ada Lovelace", works=["a"]) for i in "1x"]
    assert repr(sm.pair_features(a, b)) == repr(sm.pair_features(*without))  # NaN != NaN


def test_dois_are_no_matching_attribute():
    def with_dois(id_, dois, topic):
        r = rec("dblp", id_, "Ada Lovelace")
        r["works"] = [{"title": f"A long paper {k} about {topic}", "doi": d, "year": 2015, "venue": None}
                      for k, d in zip(("one", "two"), dois)]
        return records.person(r, STOP, C["min_title_tokens"])

    assert not [c for c in sm.METRICS if "doi" in c]
    same_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "looms")
    assert sm.pair_features(*same_dois)[3] == 0
    same_titles = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "engines")
    other_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.2/y", "10.2/z"], "engines")
    assert repr(sm.pair_features(*same_titles)) == repr(sm.pair_features(*other_dois))


def test_candidates_of_other_versions_fail(tmp_path):
    paths = world_of_researchers(tmp_path, with_orcid=False)
    seed = records.people(paths["openalex_recent.jsonl"], STOP, C["min_title_tokens"])
    with pytest.raises(records.NotEnoughData, match="other input versions"):
        records.candidates(seed, seed, paths["dblp_candidates"])


def test_similarity_table_keeps_the_order_of_blocking(tmp_path):
    paths = world_of_researchers(tmp_path, with_orcid=False)
    out = tmp_path / "out"
    out.mkdir()
    res = sm.run(paths["openalex_recent.jsonl"], {"dblp": (paths["dblp.jsonl"], paths["dblp_candidates"]),
                                                   "orcid": None}, out, C)
    assert res["orcid"] == {"skipped": "no orcid version"} and res["dblp"]["seed_records"] == 150
    table = pd.read_parquet(out / sm.file("dblp"))
    assert list(table.columns) == sm.PAIR + sm.METRICS and len(table) == res["dblp"]["candidates"]
    blocked = blocking.candidate_pairs(paths["dblp_candidates"])
    assert table.openalex_id.tolist() == blocked.id1.tolist() and table.source_id.tolist() == blocked.id2.tolist()
    assert pd.read_parquet(out / sm.file("orcid")).empty
    assert sorted(p.name for p in out.iterdir()) == sorted(sm.OUTPUTS)


def test_context_metrics():
    seed = [person("a", "Wei Wang", works=list("abcde"))]
    target = [person("w1", "Wang Wei", works=list("abcde")), person("w2", "Wei Wang", works=list("xyz"))]
    table = sm.features(seed, target, pd.DataFrame({"s": [0, 0], "t": [0, 1]}))
    assert list(table.name_token_sort) == [1, 1]
    assert list(table.candidates_seed) == [2, 2] and list(table.candidates_target) == [1, 1]
    assert set(sm.CONTEXT) <= set(sm.FEATURE_SETS["all_context"]) and set(sm.CONTEXT) <= set(table.columns)
