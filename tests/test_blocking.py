import csv
import json
import sqlite3
from types import SimpleNamespace

from wdi.core.settings import load_pipeline_config
from wdi.identity_resolution import blocking as b
from wdi.identity_resolution.blocking import Record
from wdi.pipeline import assets

CONFIG = load_pipeline_config().model_dump()

C = CONFIG["blocking"]


def test_pair_run_exports_plain_csv(tmp_path):
    titles = frozenset({"a distinctive shared publication"})
    left = {"a": Record(None, ("Wei Wang", "Will Li"), titles)}
    right = {"b": Record(None, ("W. Wang", "W. Li"), titles)}
    for source in ("dblp", "orcid"):
        out = tmp_path / source
        out.mkdir()
        b.run_pair(out, left, right, source, C)
        with (out / f"openalex_{source}_candidate_pairs.csv").open(encoding="utf-8", newline="") as stream:
            header, row = list(csv.reader(stream))
        assert header == ["id1", "id2", "blocking_routes", "blocking_keys"]
        assert row[:3] == ["a", "b", "surname_initial"]
        assert json.loads(row[3]) == ["li|w", "wang|w"]
        assert sorted(p.name for p in out.iterdir()) == sorted(b.files(source).values())  # no scratch left


def test_export_excludes_capped_keys(tmp_path):
    common = "a very common publication"
    distinctive = "a distinctive shared publication"
    titles = frozenset({common, distinctive})
    left = {"a": Record(None, ("Wei Wang",), titles)}
    right = {"b": Record(None, ("W. Wang",), titles)}
    right.update({f"extra-{i}": Record(None, (), frozenset({common})) for i in range(C["title_cap"])})
    with sqlite3.connect(":memory:") as db:
        b.init_db(db)
        _, retained = b.build_candidates(db, left, right, tmp_path, C)
        output = tmp_path / "candidate_pairs.csv"
        b.write_candidates(db, 3, output, left, right, retained, C)
    with output.open(encoding="utf-8", newline="") as stream:
        row, = csv.DictReader(stream)
    assert row["blocking_routes"] == "surname_initial|shared_title"
    assert json.loads(row["blocking_keys"]) == [distinctive, "wang|w"]


def test_independent_routes_are_unioned_and_identifier_never_blocks(tmp_path):
    left = {"a": Record("o1", ("Wei Wang",), frozenset({"model compression for speech recognition"})),
            "b": Record("same-id", ("Completely Different",), frozenset())}
    right = {"x": Record("o2", ("W. Wang",), frozenset({"model compression for speech recognition"})),
             "y": Record("o3", ("Wang Wei",), frozenset()),
             "z": Record("same-id", ("Unrelated Example",), frozenset()),
             "t": Record("o4", (), frozenset({"model compression for speech recognition"}))}
    with sqlite3.connect(":memory:") as db:
        b.init_db(db)
        b.build_candidates(db, left, right, tmp_path, C)
        rows = {(a, c): routes for a, c, routes in db.execute("SELECT * FROM candidates")}
    assert rows["a", "x"] & 1 and rows["a", "x"] & 2
    assert ("a", "y") in rows
    assert rows["a", "t"] == 2
    assert ("b", "z") not in rows


def test_duplicate_rows_and_ambiguous_reference_ids_are_handled(tmp_path):
    path = tmp_path / "fixture.jsonl"
    rows = [{"source_id": "a", "name": "First", "orcid": "0000-0002-1825-0097"},
            {"source_id": "a", "name": "First", "orcid": "0000-0002-1825-0097"},
            {"source_id": "b", "name": "Second"},
            {"source_id": "b", "name": "Conflicting"}]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    data, audit = b.read_records(path, C["min_title_tokens"])
    assert set(data) == {"a"}
    assert audit["exact_duplicate_rows"] == 1 and audit["conflicting_source_ids"] == 1
    orcid = "0000-0002-1825-0097"
    left = {"a": Record(orcid, ("First",), frozenset())}
    right = {k: Record(orcid, (k,), frozenset()) for k in ("b", "c")}
    assert b.reference_pairs(left, right, C["split_seed"])[0] == []


def test_pair_completeness_includes_pairs_missed_by_all_routes():
    with sqlite3.connect(":memory:") as db:
        b.init_db(db)
        db.execute("INSERT INTO candidates VALUES ('a', 'x', 1)")
        db.executemany("INSERT INTO reference VALUES (?, ?, ?)", [("a", "x", "test"), ("b", "y", "test")])
        result = b.blocking_metrics(db, 1, "test", 4)
    assert result["pair_completeness"] == 0.5 and result["reduction_ratio"] == 0.75


def test_orcid_checksum_and_split():
    assert b.checked_orcid("https://orcid.org/0000-0002-1825-0097") == "0000-0002-1825-0097"
    assert b.checked_orcid("0000-0002-1825-0098") is None
    splits = [b.split_for(f"0000-0000-0000-{i:04d}", C["split_seed"]) for i in range(1000)]
    assert 550 < splits.count("train") < 650 and splits == [b.split_for(f"0000-0000-0000-{i:04d}", C["split_seed"])
                                                              for i in range(1000)]


def unified(source, id_, name, orcid=None, titles=()):
    return {"source": source, "source_id": id_, "name": name, "name_variants": [], "orcid": orcid,
            "works": [{"title": t, "doi": None, "year": 2020, "venue": None} for t in titles]}


def test_stage_blocks_dblp_and_skips_orcid_without_version(tmp_path):
    openalex, dblp = tmp_path / "openalex_recent.jsonl", tmp_path / "dblp.jsonl"
    openalex.write_text(json.dumps(unified("openalex", "A1", "Ada Lovelace", "0000-0002-1825-0097")) + "\n")
    dblp.write_text(json.dumps(unified("dblp", "d/1", "Ada Lovelace", "0000-0002-1825-0097")) + "\n"
                    + json.dumps(unified("dblp", "d/2", "Bob Byron")) + "\n")
    out = tmp_path / "out"
    out.mkdir()
    paths = {"openalex_recent.jsonl": openalex, "dblp.jsonl": dblp}
    run = SimpleNamespace(input=lambda asset, name: paths[name], version=lambda asset: None, out_dir=out,
                          output=lambda name: out / name, config=C, log=None)
    metrics = assets.blocking_stage(run)
    assert metrics["dblp.candidate_pairs"] == 1 and metrics["orcid.skipped"]
    with (out / "openalex_dblp_candidate_pairs.csv").open(encoding="utf-8") as stream:
        assert [r[:2] for r in csv.reader(stream)][1:] == [["A1", "d/1"]]
    stage = next(s for s in assets.STAGES if s.name == "blocking")
    assert sorted(p.name for p in out.iterdir()) == sorted(stage.outputs)
