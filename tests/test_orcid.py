import json

import pytest

from wdi import orcid, sample
from wdi.schema import problems, read

ADA, BOB, EVE, NONAME = "0000-0002-1825-0097", "0000-0001-5109-3700", "0000-0003-1415-9269", "0000-0002-7183-4567"


def researcher(oid, name, variants=(), works=()):
    return {"orcid": oid, "name": name, "name_variants": list(variants), "current_affiliation": "Somewhere",
            "keywords": [], "education": [], "works": list(works)}


def test_convert_skips_duplicates_and_records_without_name(tmp_path):
    ada = researcher(f"https://orcid.org/{ADA}", "Ada Lovelace",
                     works=[{"title": "Notes", "doi": "https://doi.org/10.1000/ABC", "publication_year": 1843}])
    recs = [ada, ada,                                   # identical duplicate row, as in the prod export
            researcher(BOB, "", ["Bob Byron", "B. Byron"]),  # no name: the first variant stands in
            researcher(NONAME, "  ", []),               # neither name nor variant: skipped
            researcher("not an id", "Eve")]             # no valid iD: skipped
    src = tmp_path / "orcid.json"
    src.write_text(json.dumps(recs))

    prof = orcid.convert(src, out_dir=tmp_path)
    assert prof["read"] == 5 and prof["records"] == 2 and prof["schema_problems"] == {}
    assert prof["skipped"] == {"duplicate id": 1, "no name": 1, "no orcid": 1}
    a, b = read(tmp_path / "orcid.jsonl")
    assert all(problems(r) == [] for r in (a, b))
    assert (a["source_id"], a["orcid"], a["works"][0]["doi"]) == (ADA, ADA, "10.1000/abc")
    assert (b["source_id"], b["name"], b["name_variants"]) == (BOB, "Bob Byron", ["B. Byron"])


@pytest.mark.parametrize("content, message", [
    ('{"researchers": [{"orcid": "0000-0002-1825-0097", "name": "Ada"}]}', "is a JSON object"),
    ("", "is empty"),
    ("[]", "none usable"),
    ('["0000-0002-1825-0097"]', "not a researcher object"),
    ('[{"id": "A1", "display_name": "Ada"}]', "has no 'orcid' field"),
    ('[{"orcid": "0000-0002-1825-0097", "name": "Ada"', "invalid JSON"),
])
def test_wrong_structure_fails_with_a_clear_error(tmp_path, content, message):
    src = tmp_path / "orcid.json"
    src.write_text(content)
    with pytest.raises(orcid.ExportError, match=message):
        orcid.convert(src, out_dir=tmp_path)


def test_registration_rejects_a_wrong_file(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps([researcher(ADA, "Ada"), researcher(ADA, "Ada")]))
    bad.write_text(json.dumps({"items": []}))
    assert orcid.registration_validation({"orcid.json": good}, {}) == {
        "metrics": {"researchers": 2, "distinct_orcids": 1}}
    with pytest.raises(orcid.ExportError, match="JSON object"):
        orcid.registration_validation({"orcid.json": bad}, {})


def test_dev_sample_matches_by_orcid_and_takes_at_most_the_others_there_are(tmp_path):
    src, out = tmp_path / "orcid.json", tmp_path / "sample.json"
    ada = researcher(f"https://orcid.org/{ADA}", "Ada")
    src.write_text(json.dumps([ada, ada, researcher(BOB, "Bob"), researcher(EVE, "Eve")]))

    m = sample.orcid_researchers(src, {ADA}, extra=300, seed=42, out=out)
    assert m == {"researchers": 3, "matched_by_orcid": 1, "random_researchers": 2}
    assert [r["name"] for r in json.loads(out.read_text(encoding="utf-8"))] == ["Ada", "Bob", "Eve"]
