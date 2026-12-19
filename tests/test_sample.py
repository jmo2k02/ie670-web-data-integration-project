import gzip
import json

from test_pipeline import DBLP_XML, oa

from wdi.core.schema import read
from wdi.sources import sample
from wdi.translation import dblp


def test_dblp_persons_is_a_seeded_sample(tmp_path):
    f = tmp_path / "dblp.jsonl"
    f.write_text("".join(json.dumps({"source_id": str(i), "name": f"P{i}", "orcid": None}) + "\n" for i in range(50)))
    a, b = sample.dblp_persons(f, 5, 42), sample.dblp_persons(f, 5, 42)
    assert a == b and len(a) == 5 and [p["dblp_id"] for p in a] == sorted((p["dblp_id"] for p in a), key=int)
    assert sample.dblp_persons(f, 5, 7) != a and len(sample.dblp_persons(f, 100, 42)) == 50


def test_cut_dblp_keeps_the_persons_and_all_their_publications(tmp_path):
    dump = tmp_path / "dblp.xml.gz"
    other = '<inproceedings key="conf/x/Z"><author>Zed Zero</author><title>Z</title><year>2020</year></inproceedings>\n'
    dump.write_bytes(gzip.compress(DBLP_XML.replace("</dblp>", other + "</dblp>").encode()))
    (tmp_path / "out").mkdir()
    out = tmp_path / "out/dblp.xml.gz"
    assert sample.cut_dblp(dump, {"12/345"}, out) == {"persons": 1, "records": 4}
    text = gzip.decompress(out.read_bytes()).decode()
    assert text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<dblp>') and "Zed Zero" not in text
    assert 'homepages/99/1' not in text and "conf/icml/A2" in text
    # the sample converts like the full dump
    assert dblp.convert(out, 3, out_dir=tmp_path / "out")["records"] == 1


def test_openalex_sample_takes_the_orcid_matches_and_random_others(tmp_path):
    export = tmp_path / "authors.json"
    authors = [oa(f"A{i}", f"P{i}") for i in range(20)] + [oa("A99", "Ada", orcid="https://orcid.org/0000-0002-1825-0097")]
    export.write_text(json.dumps(authors))
    out = tmp_path / "s.json"
    m = sample.openalex_authors(export, {"0000-0002-1825-0097"}, 3, 42, out)
    got = json.loads(out.read_text())
    assert m == {"authors": 4, "matched_by_orcid": 1, "random_authors": 3}
    assert got[-1]["id"].endswith("A99") and len({a["id"] for a in got}) == 4
    assert sample.author_ids(out) == {a["id"].rsplit("/", 1)[1] for a in got}


def test_works_sample(tmp_path):
    works = tmp_path / "works.jsonl"
    works.write_text("".join(json.dumps({"author_id": a, "works": [{}] * n}) + "\n" for a, n in [("A1", 2), ("A2", 3)]))
    assert sample.works(works, {"A2"}, tmp_path / "w.jsonl") == {"authors": 1, "works": 3}
    assert [r["author_id"] for r in read(tmp_path / "w.jsonl")] == ["A2"]
