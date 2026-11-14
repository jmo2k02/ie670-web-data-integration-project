import json
import re

import pandas as pd
import pytest

from researchers import CONFIG, SPLIT, rec, world_of_researchers
from wdi.identity_resolution import blocking, probing

C = CONFIG["probing"]
ORCID_ID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")


def pool_of(tmp_path, c=C, with_orcid=True, n=150):
    paths = world_of_researchers(tmp_path, n=n, with_orcid=with_orcid)
    out = tmp_path / "out"
    out.mkdir()
    targets = {s: (paths[f"{s}.jsonl"], paths[f"{s}_candidates"]) if f"{s}.jsonl" in paths else None
               for s in ("dblp", "orcid")}
    res = probing.run(paths["openalex_recent.jsonl"], targets, out, c, SPLIT)
    pools = {s: [json.loads(line) for line in open(out / probing.file(s), encoding="utf-8")] for s in targets}
    return res, pools, paths, out


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return pool_of(tmp_path_factory.mktemp("probing"))


def test_eligible_pairs_have_an_id_on_both_records_in_one_split(world):
    res, pools, paths, _ = world
    seed, target = probing.identities(paths["openalex_recent.jsonl"]), probing.identities(paths["dblp.jsonl"])
    table = probing.eligible(seed, target, paths["dblp_candidates"], "dblp", SPLIT)
    assert len(table) == res["dblp"]["eligible_pairs"] < len(blocking.candidate_pairs(paths["dblp_candidates"]))
    a, b = seed.orcid[table.s].to_numpy(), target.orcid[table.t].to_numpy()
    assert pd.notna(a).all() and pd.notna(b).all()
    assert (table.split == [blocking.split_for(o, SPLIT) for o in a]).all()
    assert (table.split == [blocking.split_for(o, SPLIT) for o in b]).all()
    assert (table.id_label == (a == b)).all() and set(table.id_label) == {0, 1}
    assert (table.pair_id == "dblp|" + table.source_id + "|" + table.openalex_id).all()


def test_random_part_per_group_of_splits(world):
    res, pools, _, _ = world
    for source in ("dblp", "orcid"):
        rows = pd.DataFrame(pools[source])
        assert len(rows) == res[source]["pool"] > 0 and rows.pair_id.is_unique
        assert (rows.part == "random").all() and rows.strategy.isna().all() and (rows.probes.map(len) == 0).all()
        test = rows[rows.split == "test"]
        for group, frame in (("test", test), ("train_validation", rows[rows.split != "test"])):
            matches, non_matches = C[f"random_{group}"]
            assert (frame.id_label == 1).sum() <= matches and (frame.id_label == 0).sum() <= non_matches
        assert set(rows.reason) == {"random match", "random non-match"}
        assert (rows.reason == "random match").eq(rows.id_label == 1).all()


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
    out = tmp_path / "out"
    out.mkdir()
    res = probing.run(files["openalex"], {"dblp": (files["dblp"], candidates), "orcid": None}, out, C, SPLIT)
    assert res["dblp"]["skipped"].startswith("No candidate pair") and res["orcid"] == {"skipped": "no orcid version"}
    assert sorted(p.name for p in out.iterdir()) == sorted(probing.OUTPUTS)
    assert (out / probing.file("dblp")).read_text() == ""
