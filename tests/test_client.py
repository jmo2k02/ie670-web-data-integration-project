import json
from datetime import date

import pytest
import requests

from overlap_analysis import client


def work():
    return {
        "id": "https://openalex.org/W123", "title": "A paper", "doi": "10.1234/paper",
        "type": "article", "publication_date": "2026-10-01", "publication_year": 2026,
    }


class Response:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self.payload = payload if payload is not None else {"meta": {"count": 1}, "results": [work()]}
        self.headers = headers or {}

    def json(self):
        return self.payload


class Transport:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def test_key_loader_supports_quoted_dotenv_but_environment_has_precedence(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text('export OPENALEX_API_KEY="local-key" # comment\n', encoding="utf-8")
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    assert client.load_api_key(path) == "local-key"
    monkeypatch.setenv("OPENALEX_API_KEY", "environment-key")
    assert client.load_api_key(path) == "environment-key"


def test_missing_key_error_is_actionable_without_reading_other_values(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text("OTHER_SECRET=do-not-print\nOPENALEX_API_KEY=\n", encoding="utf-8")
    with pytest.raises(ValueError, match="OPENALEX_API_KEY") as error:
        client.load_api_key(path)
    assert "do-not-print" not in str(error.value)


def test_request_filters_publications_before_limiting_and_never_puts_key_in_url(tmp_path):
    transport = Transport([Response()])
    api = client.OpenAlexClient(
        "private-test-key", tmp_path, date(2026, 10, 25), max_works=20,
        session=transport, interval=0,
    )
    result = api.fetch("A123")
    assert result.works[0]["id"] == "https://openalex.org/W123"
    url, kwargs = transport.calls[0]
    assert url == "https://api.openalex.org/works"
    assert kwargs["headers"]["Authorization"] == "Bearer private-test-key"
    assert "private-test-key" not in json.dumps(kwargs["params"])
    assert kwargs["params"]["per_page"] == 20
    assert kwargs["params"]["sort"] == "publication_date:desc"
    assert kwargs["params"]["corpus"] == "core"
    assert "authorships.author.id:A123" in kwargs["params"]["filter"]
    assert "to_publication_date:2026-10-25" in kwargs["params"]["filter"]
    assert "type:article|conference-paper|review|book-chapter|data-paper|software-paper" in (
        kwargs["params"]["filter"]
    )
    serialized = "".join(p.read_text() for p in tmp_path.rglob("*.json"))
    assert "private-test-key" not in serialized


def test_cached_response_avoids_a_second_call_and_different_cutoff_uses_new_cache(tmp_path):
    transport = Transport([Response(), Response()])
    api = client.OpenAlexClient("key", tmp_path, date(2026, 10, 25), session=transport, interval=0)
    assert not api.fetch("A123").from_cache
    assert api.fetch("A123").from_cache
    later = client.OpenAlexClient("key", tmp_path, date(2026, 10, 26), session=transport, interval=0)
    assert not later.fetch("A123").from_cache
    assert len(transport.calls) == 2


def test_rate_limit_is_retried_and_success_is_cached(tmp_path):
    sleeps = []
    transport = Transport([Response(429, headers={"Retry-After": "2"}), Response()])
    api = client.OpenAlexClient(
        "key", tmp_path, date(2026, 10, 25), session=transport, interval=0, sleeper=sleeps.append,
    )
    assert len(api.fetch("A123").works) == 1
    assert sleeps == [2.0]
    assert api.fetch("A123").from_cache
    assert len(transport.calls) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_authentication_failures_abort_without_retry_or_secret_echo(tmp_path, status):
    transport = Transport([Response(status, {"message": "private-test-key"})])
    api = client.OpenAlexClient(
        "private-test-key", tmp_path, date(2026, 10, 25), session=transport, interval=0,
    )
    with pytest.raises(client.AuthenticationError) as error:
        api.fetch("A123")
    assert "private-test-key" not in str(error.value)
    assert len(transport.calls) == 1
    assert not list(tmp_path.rglob("*.json"))


def test_exhausted_budget_aborts_immediately(tmp_path):
    transport = Transport([Response(429, {"error": "not_enough_credits"})])
    api = client.OpenAlexClient("key", tmp_path, date(2026, 10, 25), session=transport, interval=0)
    with pytest.raises(client.RateLimitError):
        api.fetch("A123")
    assert len(transport.calls) == 1


def test_transport_exception_text_cannot_expose_key(tmp_path):
    transport = Transport([requests.ConnectionError("private-test-key")])
    api = client.OpenAlexClient(
        "private-test-key", tmp_path, date(2026, 10, 25), session=transport, interval=0, retries=0,
    )
    with pytest.raises(client.CollectionError) as error:
        api.fetch("A123")
    assert "private-test-key" not in str(error.value)


def test_dataset_response_is_not_silently_accepted_as_a_publication(tmp_path):
    artifact = {**work(), "type": "dataset"}
    transport = Transport([Response(payload={"meta": {"count": 1}, "results": [artifact]})])
    api = client.OpenAlexClient("key", tmp_path, date(2026, 10, 25), session=transport, interval=0)
    with pytest.raises(client.CollectionError, match="type"):
        api.fetch("A123")
    assert not list(tmp_path.rglob("*.json"))


def test_invalid_cached_json_is_replaced_by_a_valid_response(tmp_path):
    transport = Transport([Response(), Response()])
    api = client.OpenAlexClient("key", tmp_path, date(2026, 10, 25), session=transport, interval=0)
    api.fetch("A123")
    next(tmp_path.rglob("A123.json")).write_text("incomplete", encoding="utf-8")
    assert not api.fetch("A123").from_cache
    assert len(transport.calls) == 2


def test_offline_mode_reads_cache_without_a_key_and_never_makes_requests(tmp_path):
    online = client.OpenAlexClient(
        "key", tmp_path, date(2026, 10, 25), session=Transport([Response()]), interval=0,
    )
    online.fetch("A123")
    transport = Transport([])
    offline = client.OpenAlexClient(
        "", tmp_path, date(2026, 10, 25), session=transport, offline=True,
    )
    assert offline.fetch("A123").from_cache
    with pytest.raises(client.CollectionError, match="cache"):
        offline.fetch("A999")
    assert not transport.calls


def test_default_policy_requests_at_most_fifty_publications_from_the_last_ten_years(tmp_path):
    transport = Transport([Response()])
    api = client.OpenAlexClient("key", tmp_path, date(2026, 10, 25), session=transport, interval=0)
    api.fetch("A123")
    params = transport.calls[0][1]["params"]
    assert params["per_page"] == 50
    assert "from_publication_date:2016-10-25" in params["filter"]
    assert "to_publication_date:2026-10-25" in params["filter"]
    assert params["sort"] == "publication_date:desc"


def test_publications_on_the_lower_boundary_are_allowed_but_older_records_are_rejected(tmp_path):
    boundary = {**work(), "publication_date": "2016-10-25", "publication_year": 2016}
    too_old = {**work(), "publication_date": "2016-10-24", "publication_year": 2016}
    good = client.OpenAlexClient(
        "key", tmp_path / "good", date(2026, 10, 25),
        session=Transport([Response(payload={"results": [boundary]})]), interval=0,
    )
    assert good.fetch("A123").works[0]["publication_date"] == "2016-10-25"
    bad = client.OpenAlexClient(
        "key", tmp_path / "bad", date(2026, 10, 25),
        session=Transport([Response(payload={"results": [too_old]})]), interval=0,
    )
    with pytest.raises(client.CollectionError, match="before"):
        bad.fetch("A123")


def test_year_window_handles_leap_days_and_can_explicitly_disable_the_lower_bound(tmp_path):
    leap = client.OpenAlexClient("key", tmp_path, date(2024, 2, 29))
    assert "from_publication_date:2014-02-28" in leap.parameters("A123")["filter"]
    unrestricted = client.OpenAlexClient("key", tmp_path, date(2024, 2, 29), years=0)
    assert "from_publication_date" not in unrestricted.parameters("A123")["filter"]
    with pytest.raises(ValueError, match="years"):
        client.OpenAlexClient("key", tmp_path, date(2024, 2, 29), years=-1)


def test_unrestricted_sorted_cache_is_reused_and_filtered_without_api_requests(tmp_path):
    older = {**work(), "id": "https://openalex.org/W122", "publication_date": "2010-01-01",
             "publication_year": 2010}
    transport = Transport([Response(payload={"meta": {"count": 2}, "results": [work(), older]})])
    original = client.OpenAlexClient(
        "key", tmp_path, date(2026, 10, 25), session=transport, years=0, interval=0,
    ).fetch("A123")
    bounded = client.OpenAlexClient(
        "", tmp_path, date(2026, 10, 25), session=transport, years=10, offline=True,
    ).fetch("A123")
    assert bounded.from_cache and bounded.derived_from_unbounded
    assert [w["id"] for w in bounded.works] == ["https://openalex.org/W123"]
    assert bounded.total_matching_works == 1
    assert bounded.fetched_at == original.fetched_at
    assert len(transport.calls) == 1


def test_a_capped_unrestricted_cache_does_not_invent_a_date_window_total(tmp_path):
    another = {**work(), "id": "https://openalex.org/W124", "publication_date": "2026-09-01"}
    transport = Transport([Response(payload={"meta": {"count": 100}, "results": [work(), another]})])
    client.OpenAlexClient(
        "key", tmp_path, date(2026, 10, 25), max_works=2, session=transport, years=0, interval=0,
    ).fetch("A123")
    result = client.OpenAlexClient(
        "", tmp_path, date(2026, 10, 25), max_works=2, session=transport, years=10, offline=True,
    ).fetch("A123")
    assert result.total_matching_works is None
    assert len(result.works) == 2
    assert len(transport.calls) == 1
