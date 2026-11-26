import dataclasses
import time

import pandas as pd
import pytest

from researchers import config, rec, world_of_researchers
from wdi.identity_resolution import blocking, phonetic, records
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
    f = dict(zip(sm.PAIR_FEATURES, sm.pair_features(a, b)))
    assert f["name_jaro_winkler"] == f["name_levenshtein"] == f["name_token_jaccard"] == 1
    assert f["shared_titles"] == 2 and f["title_overlap"] == 1
    assert f["affiliation_overlap"] == 1  # 'london' of one token against the shorter side


def test_name_metrics_compare_main_names():
    """OpenAlex lists co-authors among the name variants (docs/adr/0001): only the variant metric sees them."""
    seed = person("1", "Zhenbing Liu", variants=["Cheng Lu", "Weixing Li", "Z. Liu"])
    f = dict(zip(sm.PAIR_FEATURES, sm.pair_features(seed, person("x", "Cheng Lu"))))
    assert f["name_jaro_winkler"] < 0.9 and f["name_levenshtein"] < 0.6 and f["name_token_jaccard"] == 0
    assert f["name_variant_jaro_winkler"] == 1
    nameless = dict(zip(sm.PAIR_FEATURES, sm.pair_features(person("2", ""), person("y", ""))))
    assert nameless["name_jaro_winkler"] == nameless["name_levenshtein"] == nameless["name_variant_jaro_winkler"] == 0


def test_years_after_next_year_are_missing():
    """OpenAlex has records whose last publication year is 10000; next year is real (volumes dated ahead)."""
    a, b = person("1", "Ada Lovelace", first=2010, last=10000), person("x", "Ada Lovelace", first=2010, last=2020)
    now = time.gmtime().tm_year
    assert (a.first, a.last) == (2010, None) and records.year(now + 1) == now + 1 and records.year(now + 2) is None
    f = dict(zip(sm.PAIR_FEATURES, sm.pair_features(a, b)))
    assert f["first_year_sim"] == 1 and pd.isna(f["last_year_sim"])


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
    assert not [c for c in sm.FEATURE_SETS["all"] + sm.PAIR if "orcid" in c]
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

    assert not [c for c in sm.FEATURE_SETS["all"] if "doi" in c]
    same_dois = with_dois("1", ["10.1/a", "10.1/b"], "engines"), with_dois("x", ["10.1/a", "10.1/b"], "looms")
    assert sm.pair_features(*same_dois)[sm.PAIR_FEATURES.index("shared_titles")] == 0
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
    assert list(table.columns) == sm.PAIR + sm.FEATURE_SETS["all"] and len(table) == res["dblp"]["candidates"]
    blocked = blocking.candidate_pairs(paths["dblp_candidates"])
    assert table.openalex_id.tolist() == blocked.id1.tolist() and table.source_id.tolist() == blocked.id2.tolist()
    assert pd.read_parquet(out / sm.file("orcid")).empty
    assert sorted(p.name for p in out.iterdir()) == sorted(sm.OUTPUTS)


def test_phonetic_codes_of_the_slides():
    """Slides 63 and 64; Schmidt and Schmitt sound alike."""
    assert [phonetic.soundex(w) for w in ("paul", "pual", "jones", "johnson")] == ["P400", "P400", "J520", "J525"]
    assert [phonetic.koelner(w) for w in ("paul", "pual", "jones", "johnson")] == ["15", "15", "68", "686"]
    for code in (phonetic.soundex, phonetic.koelner):
        assert code("schmidt") == code("schmitt") != code("muller")
    assert phonetic.koelner("aeiou") == "" and phonetic.codes(["aeiou", "paul"], phonetic.koelner) == {"15"}


def lecture(pairs, seed_titles=None, target_titles=None):
    """The metrics of lecture_metrics() of pairs of names (seed name, target name), one record each."""
    seed = [person(f"s{i}", a, titles=(seed_titles or {}).get(i, ())) for i, (a, _) in enumerate(pairs)]
    target = [person(f"t{i}", b, titles=(target_titles or {}).get(i, ())) for i, (_, b) in enumerate(pairs)]
    table = pd.DataFrame({"s": range(len(pairs)), "t": range(len(pairs))})
    seconds = {}
    out = pd.DataFrame(sm.lecture_metrics(seed, target, table, seconds))
    assert set(seconds) >= {"jaro", "phonetic", "title_tfidf"}
    return out


def test_name_metrics_of_the_slides():
    m = lecture([("Paul", "Pual"), ("Jones", "Johnson"), ("Peter Christen", "Christian Pedro"),
                 ("Chris Bizer", "Bizer, Chris"), ("Chris Bizer", "Chris Bizr"), ("", "Ada Lovelace")])
    assert m.name_jaro[0] == pytest.approx(0.9167, abs=1e-4) and m.name_jaro[1] == pytest.approx(0.7905, abs=1e-4)
    assert m.name_monge_elkan[2] == pytest.approx(0.8088, abs=1e-4)  # slide 60
    assert m.name_extended_jaccard[2] == pytest.approx(1 / 3)  # christen ~ christian (0.88), peter !~ pedro (0.73)
    assert m.name_ngram_jaccard[3] == m.name_monge_elkan[3] == m.name_extended_jaccard[3] == 1  # word order
    assert 0.5 < m.name_ngram_jaccard[4] < 1 and m.name_soundex[0] == m.name_koelner_phonetik[0] == 1
    assert (m.iloc[5][[c for c in m.columns if c.startswith("name_")]] == 0).all()  # no name: similar to nothing


def test_tfidf_cosine_counts_rare_words_more():
    common = [(f"Wei Wang{chr(97 + i)}", f"Wei Wang{chr(97 + i)}x") for i in range(8)]  # "wei" in every name
    m = lecture([("Wei Kuhlmann", "Wei Abc"), ("Ada Kuhlmann", "Bob Kuhlmann"), *common])
    assert m.name_tfidf_cosine[1] > m.name_tfidf_cosine[0] > 0  # a shared rare word counts more than a common one
    titles = ["Deep learning for graphs", "Graph neural networks at scale"]
    m = lecture([("A B", "A B"), ("C D", "C D"), ("E F", "E F")], {0: titles, 1: titles, 2: titles},
                {0: titles, 1: ["Protein folding with physics"], 2: []})
    assert m.title_tfidf_cosine[0] == pytest.approx(1, abs=1e-6) and m.title_tfidf_cosine[1] == 0
    assert m.title_tfidf_cosine[2] == 0
