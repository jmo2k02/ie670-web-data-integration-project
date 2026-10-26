import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import requests

from openalex_recent_works.api import request_parameters
from openalex_recent_works.storage import Collection


def inputs(tmp_path, *, original_field=None):
    authors = [
        {"id": "https://openalex.org/A2", "display_name": "Same Name", "orcid": None,
         "works_count": 230, "summary_stats": {"h_index": 23, "2yr_mean_citedness": 2.75},
         "affiliations": [{"institution": {"display_name": "Université Example"}, "years": [2025]}]},
        {"id": "https://openalex.org/A1", "display_name": "Same Name", "orcid": None,
         "works_count": 80, "summary_stats": {"h_index": 12}, "custom_attribute": [None, True, 1.125]},
    ]
    if original_field is not None:
        authors[1][original_field] = "Original value must not be overwritten"
    source = tmp_path / "original.json"
    source.write_text(json.dumps(authors, ensure_ascii=False), encoding="utf-8")
    state = Collection.open(tmp_path / "collection", source, as_of=date(2026, 10, 25))
    work = {"id": "https://openalex.org/W22", "title": "A real-looking example",
            "doi": "https://doi.org/10.1234/example", "type": "article",
            "publication_date": "2026-10-01", "publication_year": 2026, "primary_location": None}
    for i, author in enumerate(state.authors):
        works = [work] if i == 0 else []
        state.save(author, {"works": works, "total_matching_recent_works": len(works),
                            "fetched_at": "2026-10-25T15:00:00+00:00",
                            "source_request": request_parameters(author["id"].split("/")[-1], state.policy)})
    return source, state.root, authors


def test_merge_preserves_every_original_attribute_and_joins_by_id(tmp_path, monkeypatch):
    from openalex_recent_works.merge import merge_authors
    source, collection, originals = inputs(tmp_path)
    output = tmp_path / "enriched.json"
    def no_requests(*args, **kwargs):
        raise AssertionError("The merge must not make API requests")
    monkeypatch.setattr(requests.Session, "get", no_requests)
    original_bytes = source.read_bytes()
    saved_bytes = {p.name: p.read_bytes() for p in (collection / "authors").glob("*.json")}
    result = merge_authors(source, collection, output)
    merged = json.loads(output.read_text())
    assert [a["id"] for a in merged] == ["https://openalex.org/A2", "https://openalex.org/A1"]
    for original, enriched in zip(originals, merged, strict=True):
        assert {key: enriched[key] for key in original} == original
        assert set(enriched) == set(original) | {"works"}
    assert merged[0]["works_count"] == 230
    assert len(merged[0]["works"]) == 1
    assert merged[0]["works"][0]["id"] == "https://openalex.org/W22"
    assert merged[1]["works"] == []
    assert result["authors"] == 2 and result["author_work_records"] == 1
    assert result["authors_without_recent_works"] == 1
    assert source.read_bytes() == original_bytes
    assert {p.name: p.read_bytes() for p in (collection / "authors").glob("*.json")} == saved_bytes
    assert not list(tmp_path.glob(".partial-*"))


@pytest.mark.parametrize("damage", ["missing", "invalid_json", "wrong_id", "foreign_collection",
                                    "count", "request", "date"])
def test_damaged_or_incomplete_result_aborts_without_publishing_partial_output(tmp_path, damage):
    from openalex_recent_works.merge import merge_authors
    source, collection, _ = inputs(tmp_path)
    path = collection / "authors/A1.json"
    if damage == "missing":
        path.unlink()
    elif damage == "invalid_json":
        path.write_text("truncated")
    else:
        record = json.loads(path.read_text())
        if damage == "wrong_id": record["id"] = "https://openalex.org/A999"
        if damage == "foreign_collection": record["collection_id"] = "different"
        if damage == "count": record["total_matching_recent_works"] = 10
        if damage == "request": record["source_request"]["per_page"] = 20
        if damage == "date": record["collection_as_of"] = "2000-01-01"
        path.write_text(json.dumps(record))
    output = tmp_path / "enriched.json"
    with pytest.raises(ValueError):
        merge_authors(source, collection, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".partial-*"))


def test_merge_does_not_overwrite_an_existing_works_attribute(tmp_path):
    from openalex_recent_works.merge import merge_authors
    source, collection, _ = inputs(tmp_path, original_field="works")
    output = tmp_path / "enriched.json"
    with pytest.raises(ValueError, match="already contains"):
        merge_authors(source, collection, output)
    assert not output.exists()


@pytest.mark.parametrize("field", ["recent_works_count", "recent_works_collection"])
def test_unrelated_existing_attributes_are_preserved(tmp_path, field):
    from openalex_recent_works.merge import merge_authors
    source, collection, originals = inputs(tmp_path, original_field=field)
    output = tmp_path / "enriched.json"
    merge_authors(source, collection, output)
    enriched = json.loads(output.read_text())
    assert enriched[1][field] == originals[1][field]
    assert set(enriched[1]) == set(originals[1]) | {"works"}


def test_existing_output_and_source_files_are_protected(tmp_path):
    from openalex_recent_works.merge import merge_authors
    source, collection, _ = inputs(tmp_path)
    existing = tmp_path / "existing.json"
    existing.write_text("Previous result")
    with pytest.raises(ValueError, match="already exists"):
        merge_authors(source, collection, existing)
    assert existing.read_text() == "Previous result"
    for target in (source, collection / "manifest.json", collection / "new.json"):
        with pytest.raises(ValueError):
            merge_authors(source, collection, target)
    assert not (collection / "new.json").exists()


def test_changed_original_source_is_rejected_without_modifying_collection(tmp_path):
    from openalex_recent_works.merge import merge_authors
    source, collection, _ = inputs(tmp_path)
    source.write_text(source.read_text() + " ")
    with pytest.raises(ValueError, match="input"):
        merge_authors(source, collection, tmp_path / "enriched.json")
    assert not (tmp_path / "enriched.json").exists()


def test_launcher_can_merge_from_another_directory(tmp_path):
    source, collection, _ = inputs(tmp_path)
    output = tmp_path / "enriched.json"
    launcher = Path(__file__).resolve().parents[1] / "merge_authors.py"
    result = subprocess.run([
        sys.executable, str(launcher), "--authors", str(source),
        "--collection", str(collection), "--output", str(output),
    ], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert len(json.loads(output.read_text())) == 2
