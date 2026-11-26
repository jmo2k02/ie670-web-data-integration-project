import json

import pandas as pd
import pytest

from researchers import CONFIG, SPLIT, llm_labels, orcid, world_of_researchers
from wdi.identity_resolution import blocking, labels, probing
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm

SMALL = {**CONFIG["probing"], "random_test": [5, 5], "random_train_validation": [10, 10], "corner_test": 6,
         "corner_train_validation": 12}  # corner cases of every strategy in a world of 150 researchers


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


def test_a_person_wins_over_the_llm_and_unsure_pairs_drop_out():
    pair = {"pair_id": "p", "id_label": 0, "label_by": "llm"}
    assert gs.label_of(pair, {"p": "same"}, {}, False) == ("same", "llm")
    assert gs.label_of(pair, {"p": "same"}, {"p": ["different"]}, False) == ("different", "person")
    assert gs.label_of(pair, {"p": "same"}, {"p": ["different", "unsure"]}, False) == ("different", "person")
    assert gs.label_of(pair, {"p": "same"}, {"p": ["different", "same"]}, False) == ("unsure", "person")
    assert gs.label_of(pair, {}, {}, False) == ("unsure", "none")
    assert gs.label_of(pair, {"p": "same"}, {"p": ["same"]}, True) == ("different", "id")  # id_rule: the iD label
    assert gs.label_of({**pair, "label_by": "id"}, {}, {}, False) == ("different", "id")  # picked by the iD rule only


@pytest.fixture(scope="module")
def pooled(tmp_path_factory):
    """The labelling pool of a world of 150 researchers in DBLP and ORCID."""
    tmp = tmp_path_factory.mktemp("pool")
    paths = world_of_researchers(tmp)
    targets = {s: (paths[f"{s}.jsonl"], paths[f"{s}_candidates"]) for s in ("dblp", "orcid")}
    for name in ("sim", "pool"):
        (tmp / name).mkdir()
    sm.run(paths["openalex_recent.jsonl"], targets, tmp / "sim", CONFIG["similarity_metrics"])
    probing.run(paths["openalex_recent.jsonl"], {s: (t[0], tmp / "sim" / sm.file(s)) for s, t in targets.items()},
                tmp / "pool", SMALL, SPLIT)
    pool = {n: tmp / "pool" / n for n in probing.OUTPUTS}
    return paths, targets, pool, labels.pool_of(pool), tmp / "sim"


def gold_of(out, pooled, strategy, llm, checks=None):
    paths, targets, pool, _, _ = pooled
    out.mkdir(parents=True)
    res = gs.run(paths["openalex_recent.jsonl"], targets, pool, llm, checks, out, {"strategy": strategy}, SPLIT)
    return res, {n: out / n for n in gs.OUTPUTS}


def rows(path) -> list[dict]:
    return [json.loads(line) for line in open(path, encoding="utf-8")]


def test_every_strategy_shares_the_random_part_and_the_test_set(tmp_path, pooled):
    paths, targets, pool, pairs, sim = pooled
    by_llm = [p for p in pairs.values() if p["label_by"] == "llm" and p["source"] == "dblp"]
    test = [p["pair_id"] for p in by_llm if p["split"] == "test"]
    corner = [p["pair_id"] for p in by_llm if p["split"] != "test" and "metric" in p["strategies"]]
    random = [p["pair_id"] for p in by_llm if p["split"] != "test" and p["part"] == "random"]
    # the LLM gets two pairs wrong and is unsure of one; a person corrects one test pair, two people disagree on one
    said = llm_labels([pool[probing.file(s)] for s in ("dblp", "orcid")], tmp_path / labels.LLM_FILE,
                      flip={test[0], corner[0]}, unsure={random[0]})
    checks = tmp_path / labels.CHECKS_FILE
    right = "same" if pairs[test[0]]["id_label"] else "different"
    checks.write_text("".join(json.dumps(r) + "\n" for r in [
        {"pair_id": test[0], "label": right, "labeller": "Leart"},
        {"pair_id": test[1], "label": "same", "labeller": "Leart"},
        {"pair_id": test[1], "label": "different", "labeller": "Simon"}]))
    made = {s: gold_of(tmp_path / s, pooled, s, tmp_path / labels.LLM_FILE, checks) for s in gs.STRATEGIES}

    tests = {s: files[gs.TEST].read_text() for s, (_, files) in made.items()}
    assert len(set(tests.values())) == 1  # the same test set for every strategy
    test_rows = {r["pair_id"]: r for r in rows(made["metric"][1][gs.TEST])}
    assert test_rows[test[0]]["label_by"] == "person" and test_rows[test[0]]["label"] == pairs[test[0]]["id_label"]
    assert test[1] not in test_rows  # people disagree: unsure
    assert {r["split"] for r in test_rows.values()} == {"test"}

    gold = {s: {r["pair_id"]: r for r in rows(files[gs.GOLD])} for s, (_, files) in made.items()}
    for strategy, chosen in gold.items():
        assert {r["split"] for r in chosen.values()} == {"train", "validation"}
        assert all(r["kind"] == "random" or strategy in r["strategies"] for r in chosen.values())
        assert {p for p in random if p != random[0]} <= set(chosen)  # the same random part
        assert sum(r["kind"] == "corner" for r in chosen.values()) > 0
    assert random[0] not in gold["metric"] and random[0] in gold["id_rule"]  # unsure for the LLM, not for the iD
    assert gold["metric"][corner[0]]["label"] != gold["metric"][corner[0]]["id_label"]  # the LLM's label counts
    assert all(r["label_by"] == "id" and r["label"] == r["id_label"] for r in gold["id_rule"].values())
    res = made["metric"][0]
    assert res["dblp"]["gold_left_out"] == {"unsure_llm": 1} and res["dblp"]["test_left_out"] == {"unsure_person": 1}
    assert res["dblp"]["label_not_id"] == 1 and res["dblp"]["test_set"]["pairs"] == len(
        [r for r in rows(made["metric"][1][gs.TEST]) if r["source"] == "dblp"])

    files = made["metric"][1]
    labelled = pd.read_parquet(files[gs.files("dblp")["pair_labels"]])
    table = pd.read_parquet(sim / sm.file("dblp"))
    assert (labelled[["openalex_id", "source_id"]].to_numpy() == table[["openalex_id", "source_id"]].to_numpy()).all()
    known = gs.read_known(files[gs.files("dblp")["known_matches"]])
    assert labelled.known.sum() == known.compared.sum() < len(known)  # some people blocking cannot find
    again = gold_of(tmp_path / "again", pooled, "metric", tmp_path / labels.LLM_FILE, checks)[1]
    assert again[gs.GOLD].read_text() == files[gs.GOLD].read_text()


def test_without_labels_a_target_is_skipped(tmp_path, pooled):
    _, _, pool, pairs, _ = pooled
    llm = tmp_path / labels.LLM_FILE
    llm_labels([pool[probing.file(s)] for s in ("dblp", "orcid")], llm, unsure=set(pairs))
    res, files = gold_of(tmp_path / "out", pooled, "boundary", llm)
    assert res["dblp"]["skipped"].startswith("Too few labelled pairs") and files[gs.GOLD].read_text() == ""
    assert pd.read_parquet(files[gs.files("dblp")["pair_labels"]]).empty
    res, _ = gold_of(tmp_path / "id_rule", pooled, "id_rule", llm)  # the iD labels the gold standard, not the test set
    assert res["dblp"]["skipped"].startswith("Too few labelled test pairs")
    with pytest.raises(ValueError, match="strategy"):
        gold_of(tmp_path / "other", pooled, "random", llm)
