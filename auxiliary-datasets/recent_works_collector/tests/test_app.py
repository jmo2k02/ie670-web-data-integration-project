import json
import shutil
from datetime import date
from types import SimpleNamespace

import pytest

from openalex_recent_works import app
from openalex_recent_works import api
from openalex_recent_works.api import AllowanceError, CollectionError, Policy, request_parameters


def options(tmp_path, **changes):
    source = tmp_path / "authors.json"
    source.write_text(json.dumps([
        {"id": "https://openalex.org/A3", "display_name": "Third"},
        {"id": "https://openalex.org/A1", "display_name": "First"},
        {"id": "https://openalex.org/A2", "display_name": "Second"},
    ]))
    values = dict(output_dir=tmp_path / "collection", authors_path=source,
                  env_file=tmp_path / ".env", as_of=date(2026, 10, 25))
    values.update(changes)
    return app.Options(**values)


class Client:
    def __init__(self, failures=None):
        self.calls = []
        self.failures = failures or {}

    def fetch(self, identifier):
        self.calls.append(identifier)
        if identifier in self.failures:
            raise self.failures[identifier]
        return {"works": [], "total_matching_recent_works": 0,
                "fetched_at": "2026-10-25T09:00:00+00:00",
                "source_request": request_parameters(identifier, Policy(date(2026, 10, 25)))}


def test_batched_runs_resume_without_refetching_successful_empty_profiles(tmp_path):
    config = options(tmp_path, max_new_authors=1)
    first = Client()
    result = app.collect(config, client=first)
    assert first.calls == ["A3"]
    assert result["status"] == "batch_limit_reached"
    assert result["total_completed"] == 1
    assert result["next_unfinished_author_index"] == 2
    second = Client()
    again = app.collect(config, client=second)
    assert second.calls == ["A1"]
    assert again["total_completed"] == 2
    assert again["next_unfinished_author_index"] == 3


def test_friend_can_resume_a_copied_collection_without_source_or_original_key(tmp_path):
    config = options(tmp_path, max_new_authors=1)
    app.collect(config, client=Client())
    copied = tmp_path / "friend" / "collection"
    shutil.copytree(config.output_dir, copied)
    config.authors_path.unlink()
    friend = Client()
    result = app.collect(app.Options(output_dir=copied, max_new_authors=2), client=friend)
    assert friend.calls == ["A1", "A2"]
    assert result["collection_complete"] is True
    assert result["policy"]["as_of"] == "2026-10-25"
    assert len(json.loads((copied / "authors_with_recent_works.json").read_text())) == 3


def test_explicit_ranges_are_one_based_and_inclusive(tmp_path):
    config = options(tmp_path, start=2, end=3)
    client = Client()
    result = app.collect(config, client=client)
    assert client.calls == ["A1", "A2"]
    assert result["range_complete"] is True
    assert result["collection_complete"] is False
    assert result["next_unfinished_author_index"] == 1


def test_allowance_failure_preserves_success_and_the_failed_author_is_retried(tmp_path):
    config = options(tmp_path)
    result = app.collect(config, client=Client({"A1": AllowanceError("Allowance exhausted")}))
    assert result["status"] == "stopped_api_error"
    assert result["total_completed"] == 1
    assert result["next_unfinished_author_index"] == 2
    assert len(json.loads((config.output_dir / "authors_with_recent_works.json").read_text())) == 1
    retry = Client()
    finished = app.collect(config, client=retry)
    assert retry.calls == ["A1", "A2"]
    assert finished["collection_complete"]


def test_a_failure_hole_is_not_skipped_when_later_authors_complete(tmp_path):
    config = options(tmp_path)
    result = app.collect(config, client=Client({"A3": CollectionError("Temporary error")}))
    assert result["total_completed"] == 2
    assert result["next_unfinished_author_index"] == 1
    assert result["status"] == "completed_with_errors"
    retry = Client()
    app.collect(config, client=retry)
    assert retry.calls == ["A3"]


def test_keyboard_interrupt_exports_valid_json_and_leaves_current_author_pending(tmp_path):
    config = options(tmp_path)
    result = app.collect(config, client=Client({"A1": KeyboardInterrupt()}))
    assert result["status"] == "interrupted"
    assert result["total_completed"] == 1
    assert result["next_unfinished_author_index"] == 2
    assert json.loads((config.output_dir / "checkpoint.json").read_text())["total_completed"] == 1
    assert len(json.loads((config.output_dir / "authors_with_recent_works.json").read_text())) == 1


def test_export_only_requires_no_key_or_client_and_reconstructs_the_array(tmp_path):
    config = options(tmp_path, max_new_authors=1)
    app.collect(config, client=Client())
    (config.output_dir / "authors_with_recent_works.json").unlink()
    exported = app.collect(app.Options(output_dir=config.output_dir, export_only=True))
    assert exported["status"] == "export_only"
    assert len(json.loads((config.output_dir / "authors_with_recent_works.json").read_text())) == 1


def test_invalid_ranges_are_rejected_before_any_request(tmp_path):
    config = options(tmp_path, start=0)
    client = Client()
    with pytest.raises(ValueError, match="range"):
        app.collect(config, client=client)
    assert not client.calls


def test_real_collector_rotates_keys_and_resumes_after_all_are_exhausted(tmp_path, monkeypatch, capsys):
    config = options(tmp_path)
    config.env_file.write_text('OPENALEX_API_KEYS="private-first,private-second"\n')
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    monkeypatch.delenv("OPENALEX_API_KEYS", raising=False)
    calls = []

    def get(session, url, **kwargs):
        assert url == "https://api.openalex.org/works"
        key = kwargs["headers"]["Authorization"].removeprefix("Bearer ")
        author = kwargs["params"]["filter"].split(",")[0].split(":")[-1]
        calls.append((author, key))
        allowed = (author, key) in {
            ("A3", "private-first"), ("A1", "private-second"), ("A2", "private-third"),
        }
        payload = {"results": [], "meta": {"count": 0}} if allowed else {
            "error": "not_enough_credits", "message": key,
        }
        return SimpleNamespace(status_code=200 if allowed else 429, headers={}, json=lambda: payload)

    monkeypatch.setattr(api.requests.Session, "get", get)
    result = app.collect(config)
    assert result["total_completed"] == 2
    assert result["status"] == "stopped_api_error"
    assert result["next_unfinished_author_index"] == 3
    assert calls == [("A3", "private-first"), ("A1", "private-first"),
                     ("A1", "private-second"), ("A2", "private-second")]
    assert len(json.loads((config.output_dir / "authors_with_recent_works.json").read_text())) == 2

    # A new process may use extra/replaced keys, with no original author file.
    config.env_file.write_text('OPENALEX_API_KEYS="private-first,private-second,private-third"\n')
    config.authors_path.unlink()
    calls.clear()
    resumed = app.collect(app.Options(output_dir=config.output_dir, env_file=config.env_file))
    assert resumed["collection_complete"] is True
    assert resumed["newly_completed_this_run"] == 1
    assert calls == [("A2", "private-first"), ("A2", "private-second"), ("A2", "private-third")]
    assert len(json.loads((config.output_dir / "authors_with_recent_works.json").read_text())) == 3

    saved_text = "\n".join(path.read_text() for path in config.output_dir.rglob("*.json"))
    console_text = capsys.readouterr().out
    for key in ("private-first", "private-second", "private-third"):
        assert key not in saved_text and key not in console_text


def test_persistent_rate_limit_stops_the_batch_with_the_author_still_pending(tmp_path):
    config = options(tmp_path)
    client = Client({"A1": api.RateLimitError("Rate limit persisted; wait before resuming")})
    result = app.collect(config, client=client)
    assert result["status"] == "stopped_api_error"
    assert result["total_completed"] == 1
    assert result["next_unfinished_author_index"] == 2
    assert client.calls == ["A3", "A1"]
