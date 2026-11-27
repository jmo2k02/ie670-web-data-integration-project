import io
import json
import urllib.error

import pytest

from wdi.sources import orcid_records as orc


def raw(orcid, given="Ada", family="Lovelace", works=(), employments=(), **person):
    """A record as the ORCID API returns it (only the parts the export reads)."""
    return {
        "orcid-identifier": {"path": orcid},
        "person": {"name": {"given-names": {"value": given} if given else None,
                            "family-name": {"value": family} if family else None,
                            "credit-name": {"value": "A. Lovelace"}}, **person},
        "activities-summary": {
            "employments": {"affiliation-group": [{"summaries": [{"employment-summary": e}]} for e in employments]},
            "works": {"group": [{"work-summary": [w]} for w in works]},
        },
    }


def work(title, kind="journal-article", year="2020", doi=None):
    return {"type": kind, "title": {"title": {"value": title}},
            "publication-date": {"year": {"value": year}} if year else None,
            "external-ids": {"external-id": [{"external-id-type": "DOI", "external-id-value": doi}] if doi else []}}


def test_seed_ids_once_each_in_export_order(tmp_path):
    authors = [{"orcid": "https://orcid.org/0000-0002-9322-3515"}, {"orcid": None}, {"orcid": "0000-0001-7225-544x"},
               {"orcid": "0000-0002-9322-3515"}, {"name": "no iD"}, {"orcid": "not an iD"}]
    (tmp_path / "authors.json").write_text(json.dumps(authors))
    assert orc.seed_ids(tmp_path / "authors.json") == ["0000-0002-9322-3515", "0000-0001-7225-544X"]


def test_export_keeps_works_of_the_types_each_title_once():
    rec = raw("0000-0001-0000-0001", works=[
        work("A", "JOURNAL_ARTICLE", "2019", doi="10.1/a"), work("B", "Conference Paper", "2023"),
        work("A", "conference-paper", "2021"), work("C", "dataset", "2010"), work("D", "review", None),
        {"type": "book-chapter", "title": None}])
    r = orc.to_export(rec)
    assert r["works"] == [{"title": "A", "doi": "10.1/a", "publication_year": 2019},
                          {"title": "B", "doi": "", "publication_year": 2023},
                          {"title": "D", "doi": "", "publication_year": None}]
    assert (r["paper_count"], r["first_publication_year"], r["last_publication_year"]) == (3, 2019, 2023)
    assert orc.to_export(rec, ["dataset"])["works"] == [{"title": "C", "doi": "", "publication_year": 2010}]


def test_export_person_attributes():
    rec = raw("0000-0001-0000-0001", employments=[
        {"organization": {"name": "Old Uni"}, "end-date": {"year": {"value": "2010"}}},
        {"organization": {"name": "New Lab"}, "end-date": None}, {"organization": {"name": "New Lab"}}],
        **{"other-names": {"other-name": [{"content": "Augusta Ada King"}, {"content": None}]},
           "keywords": {"keyword": [{"content": "analytical engines"}]},
           "addresses": {"address": [{"country": {"value": "GB"}}]},
           "emails": {"email": [{"email": "ada@example.org"}]},
           "external-identifiers": {"external-identifier": [{"external-id-type": "Scopus Author ID",
                                                             "external-id-value": "123"}]}})
    rec["activities-summary"]["educations"] = {"affiliation-group": [{"summaries": [
        {"education-summary": {"role-title": "PhD", "organization": {"name": "Cambridge"}}},
        {"education-summary": {"role-title": None, "organization": {"name": "Home schooling"}}}]}]}
    rec["activities-summary"]["qualifications"] = {"affiliation-group": [{"summaries": [
        {"qualification-summary": {"role-title": "Fellow", "organization": None}},
        {"qualification-summary": {"role-title": "PhD", "organization": {"name": "Cambridge"}}}]}]}
    assert orc.to_export(rec) == {
        "name": "Ada Lovelace", "name_variants": ["Augusta Ada King"], "orcid": "0000-0001-0000-0001",
        "current_affiliation": "New Lab", "keywords": ["analytical engines"],
        "education": ["PhD at Cambridge", "Home schooling", "Fellow"], "works": [], "paper_count": 0,
        "country": "GB", "email": "ada@example.org", "external_ids": ["Scopus Author ID:123"],
        "first_publication_year": None, "last_publication_year": None}


def test_export_falls_back_to_credit_name_and_first_employer():
    rec = raw("0000-0001-0000-0002", given=None, family=None,
              employments=[{"organization": {"name": "Old Uni"}, "end-date": {"year": {"value": "2010"}}}])
    rec["person"]["addresses"] = {"address": []}
    r = orc.to_export(rec)
    assert (r["name"], r["current_affiliation"], r["country"], r["email"]) == ("A. Lovelace", "Old Uni", "", "")
    empty = orc.to_export({"orcid-identifier": {"path": "0000-0001-0000-0003"}, "person": None})
    assert empty["name"] == "" and empty["works"] == [] and empty["orcid"] == "0000-0001-0000-0003"


def test_write_export_is_a_json_array(tmp_path):
    lines = [json.dumps(raw(f"0000-0001-0000-000{i}", works=[work(f"T{i}")])) + "\n" for i in range(3)]
    counts = orc.write_export(lines + ["\n"], tmp_path / "orcid.json")
    out = json.loads((tmp_path / "orcid.json").read_text())
    assert [r["orcid"] for r in out] == ["0000-0001-0000-0000", "0000-0001-0000-0001", "0000-0001-0000-0002"]
    assert counts == {"researchers": 3, "works": 3, "works_per_researcher": 1.0}
    orc.write_export([], tmp_path / "empty.json")
    assert json.loads((tmp_path / "empty.json").read_text()) == []


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_api(monkeypatch, answers):
    """urlopen that answers from {iD: [status, ...]} in turn; 200 returns a record."""
    calls = []

    def urlopen(req, timeout):
        orcid = req.full_url.split("/")[-2]
        calls.append((orcid, req.headers.get("Authorization")))
        status = answers[orcid].pop(0)
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(b""))
        return Response(json.dumps(raw(orcid)).encode())

    monkeypatch.setattr(orc.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(orc.time, "sleep", lambda s: None)
    return calls


def test_fetch_keeps_the_order_retries_and_lists_missing(monkeypatch):
    ids = ["0000-0001-0000-0001", "0000-0001-0000-0002", "0000-0001-0000-0003", "0000-0001-0000-0004"]
    calls = fake_api(monkeypatch, {ids[0]: [200], ids[1]: [404], ids[2]: [429, 503, 200], ids[3]: [409]})
    missing = {}
    lines = list(orc.fetch(orc.Client(rate=1000, token="t"), ids, 3, missing))
    assert [json.loads(line)["orcid-identifier"]["path"] for line in lines] == [ids[0], ids[2]]
    assert missing == {ids[1]: 404, ids[3]: 409}
    assert len(calls) == 6 and {auth for _, auth in calls} == {"Bearer t"}


def test_fetch_fails_when_retries_run_out(monkeypatch):
    fake_api(monkeypatch, {"0000-0001-0000-0001": [500, 500, 500]})
    with pytest.raises(RuntimeError, match="HTTP 500 for 0000-0001-0000-0001 after 2 retries"):
        list(orc.fetch(orc.Client(rate=1000, retries=2), ["0000-0001-0000-0001"], 1, {}))


def test_client_reads_anonymously_without_credentials(monkeypatch):
    monkeypatch.delenv("ORCID_CLIENT_ID", raising=False)
    monkeypatch.delenv("ORCID_CLIENT_SECRET", raising=False)
    assert orc.client_from_env({"requests_per_second": 5.0}).token is None
