import json

from wdi.core.schema import FIELDS, problems, read
from wdi.reports import overlap
from wdi.translation import dblp, openalex

DBLP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<dblp>
<inproceedings key="conf/nips/A1"><author orcid="0000-0002-1825-0097">Ada Lovelace 0001</author>
  <author>Bob Byron</author><title>Engines <i>and</i> Numbers.</title><year>2020</year>
  <booktitle>NeurIPS</booktitle><ee>https://doi.org/10.1000/ABC</ee></inproceedings>
<inproceedings key="conf/icml/A2"><author>Ada Lovelace 0001</author><title>Bernoulli</title><year>2021</year>
  <booktitle>ICML</booktitle></inproceedings>
<article key="journals/x/A3"><author>A. Lovelace</author><title>Notes</title><year>2018</year>
  <journal>J. Engines</journal></article>
<inproceedings key="conf/aaai/A4"><author>A. Lovelace</author><title>Loops</title><year>2022</year>
  <booktitle>AAAI</booktitle></inproceedings>
<www key="homepages/12/345"><author>Ada Lovelace 0001</author><author>A. Lovelace</author>
  <note type="affiliation">University of London</note><note type="affiliation" label="former">Cambridge</note>
  <url>https://orcid.org/0000-0002-1825-0097</url><url>https://ada.example.org</url></www>
<www key="homepages/99/1"><author>Bob Byron</author></www>
<www key="homepages/l/Lovelace" publtype="disambiguation"><author>Ada Lovelace</author></www>
</dblp>
"""


def test_dblp(tmp_path):
    dump = tmp_path / "dblp.xml"
    dump.write_text(DBLP_XML)
    prof = dblp.convert(dump, min_ai_papers=3, out_dir=tmp_path)
    recs = list(read(tmp_path / "dblp.jsonl"))
    assert prof["records"] == 1 and prof["schema_problems"] == {}
    r = recs[0]
    assert list(r) == FIELDS and problems(r) == []
    assert r["source_id"] == "12/345" and r["name"] == "Ada Lovelace" and r["name_variants"] == ["A. Lovelace"]
    assert r["orcid"] == "0000-0002-1825-0097"  # from the publication, not a homepage
    assert r["current_affiliation"] == "University of London" and r["homepage"] == "https://ada.example.org"
    assert (r["paper_count"], r["first_publication_year"], r["last_publication_year"]) == (4, 2018, 2022)
    assert r["works"][1] == {"title": "Engines and Numbers", "doi": "10.1000/abc", "year": 2020, "venue": "NeurIPS"}
    assert r["citation_count"] is None and r["country"] is None


def test_dblp_journals(tmp_path):
    # Bob has 1 NeurIPS paper; two TPAMI articles lift him to 3 AI papers, a non-AI journal does not count
    extra = "".join(f'<article key="journals/{j}/B{i}"><author>Bob Byron</author><title>T{i}</title><year>2023</year>'
                    f'<journal>J</journal></article>\n' for i, j in enumerate(["pami", "pami", "jacm"]))
    dump = tmp_path / "dblp.xml"
    dump.write_text(DBLP_XML.replace("</dblp>", extra + "</dblp>"))
    assert dblp.convert(dump, out_dir=tmp_path)["records"] == 2
    bob = next(r for r in read(tmp_path / "dblp.jsonl") if r["name"] == "Bob Byron")
    assert bob["paper_count"] == 4  # NeurIPS paper + all three articles: works are not limited to AI venues


def oa(id_, name, share_ai=True, **kw):
    sub = "Artificial Intelligence" if share_ai else "Geophysics"
    return {"id": f"https://openalex.org/{id_}", "display_name": name, "orcid": kw.get("orcid"),
            "display_name_alternatives": kw.get("alts", []), "works_count": 10, "cited_by_count": 5,
            "summary_stats": {"h_index": 2},
            "last_known_institutions": [{"display_name": "Uni Mannheim", "country_code": "de"}],
            "counts_by_year": [{"year": 2019, "works_count": 0}, {"year": 2020, "works_count": 3}, {"year": 2024, "works_count": 1}],
            "topics": [{"count": 5, "subfield": {"display_name": sub}}]}


def test_openalex_repairs_broken_join_and_dedupes(tmp_path):
    a = oa("A1", "Ada Lovelace", orcid="https://orcid.org/0000-0002-1825-0097",
           alts=["Lovelace, Ada", "Lovelace, A.", "Ada Lovelace; Bob Byron"])
    b, c = oa("A2", "Bob Byron", share_ai=False), oa("A1", "Ada Lovelace")
    src = tmp_path / "export.json"  # array closes, records continue without "[" (as in the team's 2 GB export)
    src.write_text(f"[\n{json.dumps(a)},\n{json.dumps(b)}\n]    {json.dumps(c)}\n]")

    prof = openalex.convert(src, out_dir=tmp_path)
    assert prof["read"] == 3 and prof["records"] == 2 and prof["skipped"] == {"duplicate id": 1}
    r = next(read(tmp_path / "openalex.jsonl"))
    assert problems(r) == [] and r["source_id"] == "A1" and r["orcid"] == "0000-0002-1825-0097"
    assert r["name_variants"] == ["A. Lovelace"]  # flipped, duplicate of the name and author list dropped
    assert (r["country"], r["first_publication_year"], r["last_publication_year"]) == ("DE", 2020, 2024)
    assert (r["paper_count"], r["citation_count"], r["h_index"], r["works"]) == (10, 5, 2, None)

    assert openalex.convert(src, min_ai_share=0.2, name="seed", out_dir=tmp_path)["records"] == 1


def unified(source, sid, name, orcid=None, aff=None, variants=(), dois=()):
    return {"source": source, "source_id": sid, "name": name, "name_variants": list(variants), "orcid": orcid,
            "current_affiliation": aff, "paper_count": 1,
            "works": [{"title": None, "doi": d, "year": None, "venue": None} for d in dois]}


def test_overlap(tmp_path):
    left = [unified("dblp", "1", "Ada Lovelace", "0000-0000-0001-0001"),           # correct name match
            unified("dblp", "2", "Wei Wang", "0000-0000-0002-0002", "Fudan University"),  # picked by affiliation, wrong
            unified("dblp", "3", "Bob Byron"),                                      # unverified
            unified("dblp", "4", "Zed Nobody")]
    right = [unified("openalex", "A", "Ada Lovelace", "0000-0000-0001-0001"),
             unified("openalex", "B", "Wei Wang", "0000-0000-0009-0009", "Fudan University"),
             unified("openalex", "C", "Wei Wang", None, "Peking University"),
             unified("openalex", "D", "B. Byron", variants=["Bob Byron"])]
    for name, rows in (("l.jsonl", left), ("r.jsonl", right)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in rows))

    res = overlap.overlap(tmp_path / "l.jsonl", tmp_path / "r.jsonl")
    assert res["confirmed_by_orcid"] == 1
    assert res["name_matching"]["status"] == {"name_unique": 2, "name_affiliation": 1, "ambiguous": 0, "none": 1}
    assert res["name_matching"]["orcid_check"] == {"correct": 1, "wrong": 1, "unverified": 1}
    assert res["name_matching"]["precision"] == 0.5
    assert res["estimated_overlap"] == 2  # 1 confirmed + 1 unverified x 0.5, rounded


def test_overlap_by_doi(tmp_path):
    joint = [f"10.1/joint{i}" for i in range(8)]  # Alice (student) and Bob (advisor) wrote 8 papers together
    left = [unified("dblp", "alice", "Alice A", "0000-0000-0001-0001", dois=[*joint, "10.1/a1", "10.1/a2"]),
            unified("dblp", "bob", "Bob B", "0000-0000-0002-0002", dois=[*joint, *(f"10.1/b{i}" for i in range(9))]),
            unified("dblp", "carl", "Carl C", "0000-0000-0003-0003", dois=["10.1/c1", "10.1/c2"]),  # below the minimum
            unified("dblp", "dora", "Dora D", dois=[f"10.1/d{i}" for i in range(5)]),  # two records share them all
            unified("dblp", "emil", "Emil E", dois=["10.1/elsewhere"]),
            unified("dblp", "finn", "Finn F"),
            # Gina, a student of Hans, who is in OpenAlex only: Hans's own DBLP record is his partner, not Gina
            unified("dblp", "gina", "Gina G", dois=[f"10.1/h{i}" for i in range(6)]),
            unified("dblp", "hans", "Hans H", dois=[f"10.1/h{i}" for i in range(20)])]
    right = [unified("openalex", "A1", "A. Alice", "0000-0000-0001-0001", dois=[*joint, "10.1/a1", "10.1/a2"]),
             unified("openalex", "B1", "B. Bob", "0000-0000-0009-0009", dois=[*joint, *(f"10.1/b{i}" for i in range(9))]),
             unified("openalex", "C1", "C. Carl", dois=["10.1/c1", "10.1/c2"]),
             unified("openalex", "D1", "D. Dora", dois=[f"10.1/d{i}" for i in range(5)]),
             unified("openalex", "D2", "D. Dora", dois=[f"10.1/d{i}" for i in range(5)]),
             unified("openalex", "H1", "H. Hans", dois=[f"10.1/h{i}" for i in range(20)])]
    for name, rows in (("l.jsonl", left), ("r.jsonl", right)):
        (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in rows))

    res = overlap.overlap(tmp_path / "l.jsonl", tmp_path / "r.jsonl", min_shared_dois=5)
    dm = res["doi_matching"]
    # Alice shares 10 DOIs with her own record and 8 with Bob's: her own record is the DOI partner
    assert res["confirmed_by_doi"] == 3
    assert dm["status"] == {"doi_partner": 3, "below_min": 1, "tied": 1, "not_mutual": 1, "none": 1, "no_dois": 1}
    assert dm["orcid_check"] == {"correct": 1, "wrong": 1, "unverified": 1} and dm["precision"] == 0.5
    assert [(p["left"]["source_id"], p["right"]["source_id"], p["shared_dois"]) for p in res["sample_doi_correct"]] \
        == [("alice", "A1", 10)]
    assert res["sample_doi_wrong"][0]["right"]["source_id"] == "B1"  # Bob's iDs differ on purpose

    # the minimum is configurable: at 2, Carl is confirmed too
    assert overlap.overlap(tmp_path / "l.jsonl", tmp_path / "r.jsonl", min_shared_dois=2)["confirmed_by_doi"] == 4
