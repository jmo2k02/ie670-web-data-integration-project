import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path


class BlockingTests(unittest.TestCase):
    def test_pair_run_exports_plain_csv(self):
        from blocking.records import Record
        from blocking.run import run_pair

        titles = frozenset({"a distinctive shared publication"})
        left = {"a": Record(None, ("Wei Wang", "Will Li"), titles)}
        right = {"b": Record(None, ("W. Wang", "W. Li"), titles)}
        for source in ("dblp", "orcid"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "comparison"
                run_pair(output, left, right, target_source=source)
                filename = f"openalex_{source}_candidate_pairs.csv"
                with (output / filename).open(encoding="utf-8", newline="") as stream:
                    header, row = list(csv.reader(stream))
                    self.assertEqual(header, ["id1", "id2", "blocking_routes", "blocking_keys"])
                    self.assertEqual(row[:3], ["a", "b", "surname_initial"])
                    self.assertEqual(json.loads(row[3]), ["li|w", "wang|w"])
                self.assertEqual([path.name for path in output.glob("*candidate_pairs*")], [filename])

    def test_export_excludes_capped_keys(self):
        from blocking.candidates import TITLE_CAP, build_candidates, init_db, write_candidates
        from blocking.records import Record

        common = "a very common publication"
        distinctive = "a distinctive shared publication"
        titles = frozenset({common, distinctive})
        left = {"a": Record(None, ("Wei Wang",), titles)}
        right = {"b": Record(None, ("W. Wang",), titles)}
        right.update({
            f"extra-{i}": Record(None, (), frozenset({common}))
            for i in range(TITLE_CAP)
        })
        with tempfile.TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
            folder = Path(tmp)
            init_db(db)
            _, retained = build_candidates(db, left, right, folder)
            output = folder / "candidate_pairs.csv"
            write_candidates(db, 3, output, left, right, retained)
            with output.open(encoding="utf-8", newline="") as stream:
                row, = csv.DictReader(stream)
        self.assertEqual(row["blocking_routes"], "surname_initial|shared_title")
        self.assertEqual(json.loads(row["blocking_keys"]), [distinctive, "wang|w"])

    def test_independent_routes_are_unioned_and_identifier_never_blocks(self):
        from blocking.candidates import build_candidates, init_db
        from blocking.records import Record

        left = {
            "a": Record("o1", ("Wei Wang",), frozenset({"model compression for speech recognition"})),
            "b": Record("same-id", ("Completely Different",), frozenset()),
        }
        right = {
            "x": Record("o2", ("W. Wang",), frozenset({"model compression for speech recognition"})),
            "y": Record("o3", ("Wang Wei",), frozenset()),
            "z": Record("same-id", ("Unrelated Example",), frozenset()),
            "t": Record("o4", (), frozenset({"model compression for speech recognition"})),
        }
        with tempfile.TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
            init_db(db)
            build_candidates(db, left, right, Path(tmp))
            rows = {(a, b): routes for a, b, routes in db.execute("SELECT * FROM candidates")}
        self.assertTrue(rows["a", "x"] & 1)
        self.assertTrue(rows["a", "x"] & 2)
        self.assertIn(("a", "y"), rows)
        self.assertEqual(rows["a", "t"], 2)
        self.assertNotIn(("b", "z"), rows)

    def test_duplicate_rows_and_ambiguous_reference_ids_are_handled(self):
        from blocking.records import Record, read_records, reference_pairs

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "fixture.jsonl")
            rows = [
                {"source_id": "a", "name": "First", "orcid": "0000-0002-1825-0097"},
                {"source_id": "a", "name": "First", "orcid": "0000-0002-1825-0097"},
                {"source_id": "b", "name": "Second"},
                {"source_id": "b", "name": "Conflicting"},
            ]
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            data, audit = read_records(path)
        self.assertEqual(set(data), {"a"})
        self.assertEqual(audit["exact_duplicate_rows"], 1)
        self.assertEqual(audit["conflicting_source_ids"], 1)
        orcid = "0000-0002-1825-0097"
        left = {"a": Record(orcid, ("First",), frozenset())}
        right = {k: Record(orcid, (k,), frozenset()) for k in ("b", "c")}
        self.assertEqual(reference_pairs(left, right)[0], [])

    def test_pair_completeness_includes_pairs_missed_by_all_routes(self):
        from blocking.candidates import blocking_metrics, init_db

        with sqlite3.connect(":memory:") as db:
            init_db(db)
            db.execute("INSERT INTO candidates VALUES ('a', 'x', 1)")
            db.executemany("INSERT INTO reference VALUES (?, ?, ?)", [
                ("a", "x", "test"), ("b", "y", "test"),
            ])
            result = blocking_metrics(db, 1, "test", 4)
        self.assertEqual(result["pair_completeness"], 0.5)
        self.assertEqual(result["reduction_ratio"], 0.75)
