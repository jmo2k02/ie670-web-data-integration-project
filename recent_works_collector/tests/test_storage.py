import json
from datetime import date
from pathlib import Path

import pytest

from openalex_recent_works import storage
from openalex_recent_works.api import OpenAlexClient


def source(tmp_path):
    path = tmp_path / "authors.json"
    path.write_text(json.dumps([
        {"id": "https://openalex.org/A3", "display_name": "Third", "orcid": None},
        {"id": "https://openalex.org/A1", "display_name": "First", "orcid": "shared-id"},
        {"id": "https://openalex.org/A2", "display_name": "Second", "orcid": "shared-id"},
    ]))
    return path


def payload(state, author, works=None):
    return {"works": works or [], "total_matching_recent_works": len(works or []),
            "fetched_at": "2026-10-25T09:00:00+00:00",
            "source_request": OpenAlexClient("", state.policy).parameters(author["id"].split('/')[-1])}


def test_index_preserves_file_order_and_all_authors_independently_of_orcid(tmp_path):
    state = storage.Collection.open(tmp_path / "collection", source(tmp_path), as_of=date(2026, 10, 25))
    assert [(a['index'], a['id']) for a in state.authors] == [
        (1, "https://openalex.org/A3"), (2, "https://openalex.org/A1"),
        (3, "https://openalex.org/A2"),
    ]
    assert state.policy.from_date == date(2016, 10, 25)
    assert state.policy.max_works == 50


def test_results_are_authoritative_even_when_checkpoint_is_missing(tmp_path):
    output = tmp_path / "collection"
    state = storage.Collection.open(output, source(tmp_path), as_of=date(2026, 10, 25))
    author = state.authors[0]
    state.save(author, payload(state, author))
    assert not (output / "checkpoint.json").exists()
    resumed = storage.Collection.open(output)
    assert resumed.completed() == {"A3"}
    assert json.loads((output / "authors/A3.json").read_text())["recent_works_count"] == 0
    assert not list((output / "authors").glob("*.tmp"))


def test_resume_freezes_policy_and_rejects_incompatible_input_or_settings(tmp_path):
    output, path = tmp_path / "collection", source(tmp_path)
    storage.Collection.open(output, path, as_of=date(2026, 10, 25))
    assert storage.Collection.open(output).policy.as_of == date(2026, 10, 25)
    with pytest.raises(ValueError, match="settings"):
        storage.Collection.open(output, years=5)
    with pytest.raises(ValueError, match="settings"):
        storage.Collection.open(output, as_of=date(2026, 10, 26))
    path.write_text("[]")
    with pytest.raises(ValueError, match="input"):
        storage.Collection.open(output, path)


def test_duplicate_author_ids_are_rejected_before_collection(tmp_path):
    path = tmp_path / "authors.json"
    path.write_text('[{"id":"A1"},{"id":"https://openalex.org/A1"}]')
    with pytest.raises(ValueError, match="Duplicate"):
        storage.Collection.open(tmp_path / "collection", path)


def test_export_is_valid_json_in_original_author_order(tmp_path):
    state = storage.Collection.open(tmp_path / "collection", source(tmp_path), as_of=date(2026, 10, 25))
    for author in reversed(state.authors):
        state.save(author, payload(state, author))
    state.export(state.completed())
    exported = json.loads((state.root / "authors_with_recent_works.json").read_text())
    assert [r["id"] for r in exported] == [
        "https://openalex.org/A3", "https://openalex.org/A1", "https://openalex.org/A2",
    ]
    assert all(r["collection_from_date"] == "2016-10-25" for r in exported)


def test_truncated_result_remains_pending_but_foreign_results_are_not_overwritten(tmp_path):
    state = storage.Collection.open(tmp_path / "collection", source(tmp_path), as_of=date(2026, 10, 25))
    author = state.authors[0]
    state.save(author, payload(state, author))
    path = state.root / "authors/A3.json"
    valid = json.loads(path.read_text())
    path.write_text("incomplete")
    assert state.completed() == set()
    path.write_text(json.dumps({**valid, "collection_id": "some-other-collection"}))
    with pytest.raises(ValueError, match="different collection"):
        state.completed()


def test_local_writer_lock_is_released_after_interruption(tmp_path):
    root = tmp_path / "collection"
    with pytest.raises(KeyboardInterrupt):
        with storage.writer_lock(root):
            with pytest.raises(ValueError, match="already"):
                with storage.writer_lock(root):
                    pass
            raise KeyboardInterrupt
    with storage.writer_lock(root):
        assert root.exists()


def test_author_index_tampering_is_detected_before_continuation(tmp_path):
    root = tmp_path / "collection"
    storage.Collection.open(root, source(tmp_path))
    (root / "author_index.json").write_text("[]")
    with pytest.raises(ValueError, match="index"):
        storage.Collection.open(root)


@pytest.mark.parametrize("damaged", ["truncated", "[]"])
def test_damaged_error_history_cannot_prevent_saving_a_successful_retry(tmp_path, damaged):
    state = storage.Collection.open(tmp_path / "collection", source(tmp_path))
    author = state.authors[0]
    state.save_error(author, "Previous failed attempt")
    error_path = state.root / "errors/A3.json"
    error_path.write_text(damaged)
    state.save(author, payload(state, author))
    assert state.completed() == {"A3"}
    assert json.loads(error_path.read_text())["resolved"] is True
