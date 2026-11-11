import json

import pandas as pd

from researchers import SPLIT, config, orcid, world_of_researchers
from wdi.identity_resolution import blocking
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm

C = config()


def ids(orcids: list, prefix: str) -> pd.DataFrame:
    """orcids() of records with these iDs."""
    return pd.DataFrame([(f"{prefix}{i}", "A B", o) for i, o in enumerate(orcids)], columns=["id", "name", "orcid"],
                        dtype=object)


def test_labels_and_splits_follow_the_people():
    seed = [orcid(i) for i in range(200)]
    target = seed + [None]
    table = pd.DataFrame({"s": [0, 0, 0, *range(200)], "t": [0, 1, 200, *range(200)]})
    assert gs.labels(seed, target, table).fillna(-1).tolist()[:3] == [1, 0, -1]
    split = gs.splits(seed, target, table, SPLIT)
    assert split[2] is None  # no iD
    assert split[3:].tolist() == [blocking.split_for(o, SPLIT) for o in seed]  # the split of blocking
    assert split[1] in (None, blocking.split_for(seed[0], SPLIT))


def test_all_pairs_scores_per_split():
    seed, target = ids([orcid(i) for i in range(60)], "s"), ids([orcid(i) for i in range(60)] + [None], "t")
    table = pd.DataFrame({"s": range(60), "t": range(60)})
    known = gs.known_matches(seed, target, table, SPLIT)
    assert len(known) == 60 and known.compared.all()
    test = known[known.target_split == "test"].t.tolist()
    pairs = pd.DataFrame({"s": [test[0], test[0], 0], "t": [test[0], test[1], 60]})
    world = gs.AllPairs(gs.pair_labels(seed, target, pairs, SPLIT), known)
    s = world.score(pairs, "test")
    assert (s["true_positives"], s["false_positives"], s["unverified"], s["known_pairs"]) == (1, 1, 0, len(test))
    assert world.score(pairs)["unverified"] == 1
    twin = pd.concat([target, ids([seed.orcid[test[0]]], "twin")], ignore_index=True)  # the iD on two records
    pairs = pd.DataFrame({"s": [test[0], test[0]], "t": [test[0], 61]})
    world = gs.AllPairs(gs.pair_labels(seed, twin, pairs, SPLIT), gs.known_matches(seed, twin, pairs, SPLIT))
    s = world.score(pairs, "test")
    assert (s["true_positives"], s["false_positives"], s["known_pairs"]) == (0, 0, len(test) - 1)
    assert s["recall"] <= 1


def gold_standard_of(tmp_path, **changes):
    paths = world_of_researchers(tmp_path, with_orcid=False)
    c = config(**changes)
    for name in ("sim", "gold"):
        (tmp_path / name).mkdir()
    sm.run(paths["openalex_recent.jsonl"], {"dblp": (paths["dblp.jsonl"], paths["dblp_candidates"]), "orcid": None},
           tmp_path / "sim", c["similarity_metrics"])
    res = gs.run(paths["openalex_recent.jsonl"], {"dblp": paths["dblp.jsonl"], "orcid": None},
                 {n: tmp_path / "sim" / n for n in sm.OUTPUTS}, tmp_path / "gold", c["gold_standard"], SPLIT)
    return res, {n: tmp_path / "gold" / n for n in gs.OUTPUTS}


def test_gold_pairs_stay_in_the_split_of_their_people(tmp_path):
    res, files = gold_standard_of(tmp_path, gold_pairs=200)
    assert res["orcid"] == {"skipped": "no orcid version"} and res["dblp"]["pairs"] > 100
    pairs = [json.loads(line) for line in open(files[gs.GOLD])]
    assert len(pairs) == res["dblp"]["pairs"] and {p["split"] for p in pairs} == set(gs.SPLITS)
    for side in ("openalex_id", "source_id"):
        assert all(len(s) == 1 for s in pd.DataFrame(pairs).groupby(side).split.unique())
    assert {p["kind"] for p in pairs} >= {"random_match", "random_non_match", "corner_match", "corner_same_name"}
    assert all(p["pair_id"] == f"dblp|{p['source_id']}|{p['openalex_id']}" for p in pairs)
    labelled = pd.read_parquet(files[gs.files("dblp")["pair_labels"]])
    assert len(labelled) == len(pd.read_parquet(tmp_path / "sim" / sm.file("dblp")))
    known = gs.read_known(files[gs.files("dblp")["known_matches"]])
    assert labelled.known.sum() == known.compared.sum() < len(known)  # some people blocking cannot find
    again = tmp_path / "again"
    again.mkdir()
    gold_standard_of(again, gold_pairs=200)
    assert (again / "gold" / gs.GOLD).read_text() == files[gs.GOLD].read_text()  # the same seed, the same pairs


def test_too_few_labelled_pairs_skip_the_target(tmp_path):
    res, files = gold_standard_of(tmp_path, gold_pairs=4)
    assert res["dblp"]["skipped"].startswith("Too few labelled pairs") and files[gs.GOLD].read_text() == ""
    assert pd.read_parquet(files[gs.files("dblp")["pair_labels"]]).empty
