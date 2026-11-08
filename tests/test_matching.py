import json

import numpy as np

from wdi import matching
from wdi.schema import record

PARAMS = dict(test_share=0.0, threshold=0.5, one_to_one=True, n_estimators=50, min_samples_leaf=1,
              max_name_variants=30, sample_size=5, seed=1)
FIRST = ["ada", "bob", "cleo", "dan", "eva", "finn", "gus", "hana", "ivo", "jana", "kai", "lena"]


def orcid(n: int) -> str:
    return f"0000-0001-0000-{n:04d}"


def person(source: str, sid: str, name: str, iid: int | None, dois: list[str], affiliation: str | None = None):
    works = [{"title": f"A long enough title about topic {d}", "doi": d, "year": 2020, "venue": None} for d in dois]
    return record(source, sid, name=name, name_variants=[], orcid=orcid(iid) if iid is not None else None,
                  current_affiliation=affiliation, first_publication_year=2015, last_publication_year=2024,
                  works=works)


def write(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def data(tmp_path):
    seed, dblp = [], []
    for n, first in enumerate(FIRST):
        name = f"{first.title()} Example"
        seed.append(person("openalex", f"A{n}", name, n, [f"10.1/{n}a", f"10.1/{n}b"], "Uni Mannheim"))
        dblp.append(person("dblp", f"d/{n}", name, n, [f"10.1/{n}a", f"10.1/{n}b"], "Uni Mannheim"))
    # two different people named Wei Wang in the seed; only their papers tell them apart
    seed.append(person("openalex", "A100", "Wei Wang", 100, ["10.1/w1", "10.1/w2"]))
    seed.append(person("openalex", "A101", "Wei Wang", 101, ["10.1/w3", "10.1/w4"]))
    dblp.append(person("dblp", "w/100", "Wei Wang", 100, ["10.1/w1", "10.1/w2"]))
    dblp.append(person("dblp", "w/101", "Wei Wang", 101, ["10.1/w3", "10.1/w4"]))
    # without an ORCID iD: not labelled, but still matched by its papers
    dblp.append(person("dblp", "x/1", "Ada Example", None, ["10.1/0a", "10.1/0b"]))
    return write(tmp_path / "openalex.jsonl", seed), write(tmp_path / "dblp.jsonl", dblp)


def test_block_keys_both_orders():
    assert matching.block_keys("wei wang") == {"w wang", "w wei"}
    assert matching.block_keys("madonna") == set()


def test_features_unknown_values_are_flagged():
    a = matching.profile(record("dblp", "1", name="Ada Lovelace", name_variants=[], orcid=None), 30)
    s = matching.profile(record("openalex", "A1", name="Ada Lovelace", name_variants=[], orcid=None), 30)
    f = dict(zip(matching.FEATURES, matching.features(a, s, 1)))
    assert f["name"] == 1 and f["affiliation"] == -1 and f["affiliation_missing"] == 1
    assert f["shared_dois"] == 0 and f["works_missing"] == 1 and f["years_missing"] == 1


def test_pick_one_to_one():
    li, sj, p = np.array([0, 0, 1]), np.array([5, 6, 5]), np.array([0.9, 0.6, 0.8])
    assert matching.pick(li, sj, p, 0.5, one_to_one=False) == {0: (5, 0.9), 1: (5, 0.8)}
    assert matching.pick(li, sj, p, 0.5, one_to_one=True) == {0: (5, 0.9)}


def test_match(tmp_path):
    seed, dblp = data(tmp_path)
    report = matching.match(seed, {"dblp": dblp}, tmp_path / "out", **PARAMS)
    rows = {r["source_id"]: r for r in map(json.loads, (tmp_path / "out" / "matches.jsonl").read_text().splitlines())}
    assert rows["w/100"]["openalex_id"] == "A100" and rows["w/101"]["openalex_id"] == "A101"
    assert rows["d/3"]["openalex_id"] == "A3" and rows["d/3"]["orcid_check"] == "correct"
    assert all(r["orcid_check"] != "wrong" for r in rows.values())
    r = report["sources"]["dblp"]
    assert r["records"] == 15 and r["with_orcid"] == 14 and r["blocking_recall"] == 1.0
    assert set(r["feature_importance"]) == set(matching.FEATURES)
    # x/1 has the papers of Ada but no iD; one_to_one gives A0 to the more probable record of the two
    assert rows.get("x/1", {}).get("split", "unlabelled") == "unlabelled"
    assert json.loads((tmp_path / "out" / "matching.json").read_text())["seed"]["records"] == 14
