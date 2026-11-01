import hashlib
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import requests

from overlap_analysis import cli
from overlap_analysis.client import PUBLICATION_TYPES, FetchResult


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(tmp_path):
    ids = [f"0000-0000-0000-000{i}" for i in range(1, 5)]
    oa, oc = tmp_path / "oa.json", tmp_path / "oc.json"
    authors = [{"id": f"https://openalex.org/A{i}", "display_name": name,
                "orcid": ids[i - 1] if i < 5 else None,
                "observed_orcids": ids[:2] if i == 1 else []}
               for i, name in enumerate(["Alex Smith", "No ORCID Works", "No Recent Works",
                                         "Title Evidence", "Unlabelled"], 1)]
    dump(oa, authors)
    dump(oc, [
        {"orcid": ids[0], "name": "Alex Smith", "works": [{"doi": "10.1234/shared", "title": "Shared"}]},
        {"orcid": ids[1], "name": "No ORCID Works", "works": []},
        {"orcid": ids[2], "name": "No Recent Works", "works": [{"doi": "10.1234/old", "title": "Old"}]},
        {"orcid": ids[3], "name": "Title Evidence", "works": [{"doi": None, "title": "Only a title!"}]},
        {"orcid": "0000-0000-0000-0009", "name": "Alex J Smith",
         "works": [{"doi": "https://doi.org/10.1234/SHARED", "title": "Shared"}]},
    ])
    root = tmp_path / "collection"
    fields = ["id", "title", "doi", "type", "publication_date", "publication_year", "primary_location"]
    policy = {"as_of": "2026-10-25", "from_date": "2016-10-25", "years": 10,
              "max_works": 50, "types": list(PUBLICATION_TYPES), "fields": fields, "corpus": "core"}
    index = [{"index": i, "id": a["id"], "display_name": a["display_name"], "orcid": a["orcid"]}
             for i, a in enumerate(authors, 1)]
    dump(root / "author_index.json", index)
    identity = {"schema_version": 1, "source_sha256": digest(oa),
                "index_sha256": digest(root / "author_index.json"), "policy": policy}
    collection_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    dump(root / "manifest.json", {**identity, "collection_id": collection_id, "author_count": 5})
    for a in index:
        i = a["index"]
        works = [] if i in (3, 5) else [{
            "id": f"https://openalex.org/W{i}", "title": "Only a title" if i == 4 else "Shared",
            "doi": None if i == 4 else ("https://doi.org/10.1234/SHARED" if i == 1 else "10.1234/other"),
            "type": "article", "publication_date": "2026-10-01", "publication_year": 2026,
            "primary_location": None,
        }]
        request = {"filter": f"authorships.author.id:A{i},type:{'|'.join(PUBLICATION_TYPES)},"
                             "from_publication_date:2016-10-25,to_publication_date:2026-10-25",
                   "sort": "publication_date:desc", "per_page": 50, "select": ",".join(fields), "corpus": "core"}
        dump(root / "authors" / f"A{i}.json", {
            **a, "author_index": i, "schema_version": 1, "collection_id": collection_id,
            "collection_from_date": policy["from_date"], "collection_as_of": policy["as_of"],
            "recent_works_count": len(works), "total_matching_recent_works": len(works),
            "fetched_at": "2026-10-25T15:00:00+00:00", "source_request": request, "works": works,
        })
    return root, oa, oc


def run_local(tmp_path, monkeypatch, extra=()):
    root, oa, oc = fixture(tmp_path)
    def no_network(*args, **kwargs):
        raise AssertionError("Local collection reports must not call the API or load credentials")
    monkeypatch.setattr(requests.Session, "get", no_network)
    monkeypatch.setattr(cli, "load_api_key", no_network)
    out = tmp_path / "report"
    args = ["--works-collection", str(root), "--openalex", str(oa), "--orcid", str(oc),
            "--output-dir", str(out), *extra]
    return root, oa, oc, out, args


def test_cli_all_pairs_writes_only_markdown_without_api_or_combined_dataset(tmp_path, monkeypatch):
    root, oa, oc, out, args = run_local(tmp_path, monkeypatch)
    assert not (root / "authors_with_recent_works.json").exists()
    assert cli.main(args) == 0
    assert [p.name for p in out.iterdir()] == ["report.md"]
    report = (out / "report.md").read_text()
    assert "full collection" in report.lower()
    assert "2016-10-25" in report and "2026-10-25" in report
    assert "100.00%" in report and "25.00%" in report
    assert "Title Evidence" in report
    assert "Alex J Smith" in report
    assert "manifest.json" not in {p.name for p in out.iterdir()}
    assert "Title availability" in report
    assert "Title agreement for DOI-matched publications" in report
    assert "Both DOI and title overlap" in report
    assert "Name and title evidence" in report
    assert "Missing/unusable title entries" in report


def test_local_metrics_match_the_existing_pilot_including_competitors(tmp_path):
    from overlap_analysis.collection_report import run_collection_report
    root, oa, oc = fixture(tmp_path)
    result = run_collection_report(root, oa, oc, tmp_path / "local", limits=(5, 10, 20, 50))
    class SavedClient:
        def fetch(self, aid):
            record = json.loads((root / "authors" / f"{aid}.json").read_text())
            return FetchResult(record["works"], True, len(record["works"]), record["fetched_at"])
    baseline = cli.run_experiment(cli.Options(
        openalex_path=oa, orcid_path=oc, output_dir=tmp_path / "pilot", cache_dir=tmp_path / "cache",
        env_file=tmp_path / "absent.env", sample_size=4, as_of=date(2026, 10, 25),
    ), api=SavedClient())
    for k, expected in baseline["metrics"].items():
        for name, value in expected.items():
            assert result["metrics"][k][name] == value, (k, name)
    assert result["collection_authors"] == 5
    assert result["metrics"]["50"]["pairs_with_similar_name_competitors"] == 1
    assert result["metrics"]["50"]["pairs_with_doi_or_title_overlap"] == 2
    assert result["metrics"]["50"]["title_usable_pairs"] == 2
    assert result["metrics"]["50"]["doi_title_agree_count"] == 1
    assert result["metrics"]["50"]["pairs_with_name_and_title_overlap"] == 2


def test_name_and_title_evidence_requires_the_reference_names_to_pass(tmp_path):
    from overlap_analysis.collection_report import run_collection_report
    root, oa, oc = fixture(tmp_path)
    records = json.loads(oc.read_text())
    records[0]["name"] = "Completely Different Person"
    dump(oc, records)
    result = run_collection_report(root, oa, oc, tmp_path / "local", limits=(50,))
    assert result["metrics"]["50"]["pairs_with_exact_title_overlap"] == 2
    assert result["metrics"]["50"]["pairs_with_name_and_title_overlap"] == 1


@pytest.mark.parametrize("extra", [["--limits", "100"], ["--years", "5"],
                                    ["--as-of", "2026-10-26"], ["--sample-size", "2"]])
def test_cli_rejects_policy_changes_or_sampling_in_whole_collection_mode(tmp_path, monkeypatch, extra):
    root, oa, oc, out, args = run_local(tmp_path, monkeypatch, extra)
    assert cli.main(args) == 2
    assert not (out / "report.md").exists()


@pytest.mark.parametrize("damage", ["missing", "count", "date", "collection", "request"])
def test_incomplete_or_damaged_collection_cannot_produce_a_complete_report(tmp_path, monkeypatch, damage):
    root, oa, oc, out, args = run_local(tmp_path, monkeypatch)
    path = root / "authors/A1.json"
    if damage == "missing":
        path.unlink()
    else:
        record = json.loads(path.read_text())
        if damage == "count": record["total_matching_recent_works"] = 2
        if damage == "date": record["works"][0]["publication_date"] = "2000-01-01"
        if damage == "collection": record["collection_id"] = "wrong"
        if damage == "request": record["source_request"]["per_page"] = 20
        dump(path, record)
    assert cli.main(args) == 2
    assert not (out / "report.md").exists()


def test_changed_original_input_is_rejected(tmp_path, monkeypatch):
    root, oa, oc, out, args = run_local(tmp_path, monkeypatch)
    oa.write_text(oa.read_text() + " ")
    assert cli.main(args) == 2
    assert not (out / "report.md").exists()


def test_saved_data_validation_still_runs_with_python_optimization(tmp_path):
    root, oa, oc = fixture(tmp_path)
    path = root / "authors/A1.json"
    record = json.loads(path.read_text())
    record["total_matching_recent_works"] = 2
    dump(path, record)
    result = subprocess.run([
        sys.executable, "-O", str(Path(__file__).resolve().parents[1] / "run.py"),
        "--works-collection", str(root), "--openalex", str(oa), "--orcid", str(oc),
        "--output-dir", str(tmp_path / "report"),
    ], capture_output=True, text=True)
    assert result.returncode == 2
    assert not (tmp_path / "report/report.md").exists()


def test_incomplete_collection_preserves_an_existing_report(tmp_path, monkeypatch):
    root, oa, oc, out, args = run_local(tmp_path, monkeypatch)
    out.mkdir()
    (out / "report.md").write_text("Previous verified report")
    (root / "authors/A1.json").unlink()
    assert cli.main(args) == 2
    assert (out / "report.md").read_text() == "Previous verified report"


def test_interruption_in_local_mode_reports_that_saved_data_are_retained(monkeypatch, capsys):
    from overlap_analysis import collection_report
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(collection_report, "run_collection_report", interrupted)
    assert cli.main(["--works-collection", "saved/collection"]) == 130
    assert "retained" in capsys.readouterr().err
