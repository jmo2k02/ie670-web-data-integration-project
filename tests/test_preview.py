import csv
import gzip
import json

from wdi.pipeline import preview


def test_records_of_every_kind_of_file(tmp_path):
    lines = tmp_path / "a.jsonl"
    lines.write_text("".join(json.dumps({"id": i}) + "\n" for i in range(5)))
    table = tmp_path / "b.csv"
    with table.open("w", newline="") as f:
        csv.writer(f).writerows([["id1", "id2"], ["A1", "d/1"], ["A2", "d/2"]])
    export = tmp_path / "c.json"
    export.write_text(json.dumps([{"id": i, "score": 0.5} for i in range(5)]))
    report = tmp_path / "d.json"
    report.write_text(json.dumps({"f1": 0.9}))
    dump = tmp_path / "e.xml.gz"
    with gzip.open(dump, "wt") as f:
        f.write('<?xml version="1.0"?>\n<dblp>\n' + "<person/>\n" * 50)
    assert preview.records(lines) == [{"id": 0}, {"id": 1}, {"id": 2}]
    assert preview.records(table) == [{"id1": "A1", "id2": "d/1"}, {"id1": "A2", "id2": "d/2"}]
    assert preview.records(export) == [{"id": i, "score": 0.5} for i in range(3)]
    assert preview.records(report) == [{"f1": 0.9}]
    assert preview.records(dump)[:2] == ['<?xml version="1.0"?>', "<dblp>"] and len(preview.records(dump)) == preview.LINES
    assert preview.records(tmp_path / "f.dtd") is None


def test_preview_prefers_the_records_file_and_cuts_long_values(tmp_path):
    report, people = tmp_path / "profile.json", tmp_path / "people.jsonl"
    report.write_text(json.dumps({"records": 1}))
    people.write_text(json.dumps({"name": "x" * 400, "works": list(range(10))}) + "\n")
    found = preview.preview({"profile.json": report, "people.jsonl": people}, "people.jsonl")
    assert found == [{"name": "x" * preview.CHARS + "...", "works": [0, 1, 2, "... 7 more"]}]
    assert preview.preview({"profile.json": report, "people.jsonl": people}) == [{"records": 1}]
    broken = tmp_path / "broken.json"
    broken.write_text("[{")
    assert preview.preview({"broken.json": broken}) is None
