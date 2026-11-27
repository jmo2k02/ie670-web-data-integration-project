from datetime import date

import pytest
import requests

from openalex_recent_works import api


@pytest.fixture(autouse=True)
def clear_key_environment(monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    monkeypatch.delenv("OPENALEX_API_KEYS", raising=False)


def work():
    return {
        "id": "https://openalex.org/W1", "title": "A paper", "doi": "10.1234/paper",
        "type": "article", "publication_date": "2026-10-01", "publication_year": 2026,
        "primary_location": {"source": {"id": "https://openalex.org/S1", "display_name": "Journal"}},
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


def test_filtered_newest_fifty_request_keeps_the_key_out_of_the_url():
    transport = Transport([Response()])
    client = api.OpenAlexClient("fake-private-key", api.Policy(date(2026, 10, 25)),
                               session=transport, interval=0)
    result = client.fetch("A1")
    url, request = transport.calls[0]
    assert url == "https://api.openalex.org/works"
    assert request["headers"]["Authorization"] == "Bearer fake-private-key"
    assert "fake-private-key" not in str(request["params"])
    assert request["params"]["per_page"] == 50
    assert request["params"]["sort"] == "publication_date:desc"
    assert request["params"]["corpus"] == "core"
    assert "from_publication_date:2016-10-25" in request["params"]["filter"]
    assert "to_publication_date:2026-10-25" in request["params"]["filter"]
    assert "primary_location" in request["params"]["select"]
    assert result["works"][0]["primary_location"]["source"]["display_name"] == "Journal"
    assert result["total_matching_recent_works"] == 1


def test_policy_bounds_and_leap_year_are_validated():
    assert api.Policy(date(2024, 2, 29)).from_date == date(2014, 2, 28)
    with pytest.raises(ValueError):
        api.Policy(date(2026, 10, 25), years=0)
    with pytest.raises(ValueError):
        api.Policy(date(2026, 10, 25), max_works=101)


def test_a_valid_empty_response_is_a_success():
    client = api.OpenAlexClient("key", api.Policy(date(2026, 10, 25)),
                               session=Transport([Response(payload={"results": [], "meta": {"count": 0}})]))
    assert client.fetch("A1")["works"] == []


@pytest.mark.parametrize("payload", [
    {"results": []}, {"results": [], "meta": {"count": None}},
    {"results": [], "meta": {"count": True}},
    {"results": [work()], "meta": {"count": 2}},
])
def test_missing_invalid_counts_and_incomplete_pages_remain_pending(payload):
    client = api.OpenAlexClient("key", api.Policy(date(2026, 10, 25)),
                               session=Transport([Response(payload=payload)]))
    with pytest.raises(api.CollectionError):
        client.fetch("A1")


def test_date_and_type_filter_violations_are_rejected():
    for changed in [{"type": "dataset"}, {"publication_date": "2010-01-01"},
                    {"publication_date": "2027-01-01"}]:
        client = api.OpenAlexClient("key", api.Policy(date(2026, 10, 25)),
                                   session=Transport([Response(payload={"results": [{**work(), **changed}]})]))
        with pytest.raises(api.CollectionError):
            client.fetch("A1")


def test_auth_and_allowance_errors_stop_without_echoing_server_content():
    for status, payload, kind in [
        (403, {"message": "fake-private-key"}, api.AuthenticationError),
        (429, {"error": "not_enough_credits"}, api.AllowanceError),
    ]:
        transport = Transport([Response(status, payload)])
        client = api.OpenAlexClient("fake-private-key", api.Policy(date(2026, 10, 25)),
                                   session=transport, interval=0)
        with pytest.raises(kind) as caught:
            client.fetch("A1")
        assert "fake-private-key" not in str(caught.value)
        assert len(transport.calls) == 1


def test_transient_errors_are_retried_but_network_exception_details_are_not_logged():
    sleeps = []
    transport = Transport([Response(503), Response()])
    client = api.OpenAlexClient("key", api.Policy(date(2026, 10, 25)), session=transport,
                               interval=0, sleeper=sleeps.append)
    assert len(client.fetch("A1")["works"]) == 1
    assert sleeps == [1.0]
    bad = api.OpenAlexClient("fake-private-key", api.Policy(date(2026, 10, 25)),
                            session=Transport([requests.ConnectionError("fake-private-key")]), retries=0)
    with pytest.raises(api.CollectionError) as caught:
        bad.fetch("A1")
    assert "fake-private-key" not in str(caught.value)


def test_key_loader_reads_only_the_named_value_and_environment_wins(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text('OTHER=unrelated\nexport OPENALEX_API_KEY="local-key" # comment\n')
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    assert api.load_api_key(path) == "local-key"
    monkeypatch.setenv("OPENALEX_API_KEY", "environment-key")
    assert api.load_api_key(path) == "environment-key"


def test_multi_key_loader_preserves_order_deduplicates_and_prefers_plural(tmp_path):
    path = tmp_path / ".env"
    path.write_text('OPENALEX_API_KEY=legacy-key\n'
                    'export OPENALEX_API_KEYS="first-key, second-key,first-key" # comment\n')
    assert api.load_api_keys(path) == ["first-key", "second-key"]


def test_environment_credentials_override_the_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text('OPENALEX_API_KEYS="file-first,file-second"\n')
    monkeypatch.setenv("OPENALEX_API_KEY", "env-single")
    assert api.load_api_keys(path) == ["env-single"]
    monkeypatch.setenv("OPENALEX_API_KEYS", "env-first,env-second")
    assert api.load_api_keys(path) == ["env-first", "env-second"]


@pytest.mark.parametrize("value", ["first,,second", "first,", "first,secret with spaces"])
def test_malformed_key_lists_fail_without_disclosing_the_values(tmp_path, monkeypatch, value):
    monkeypatch.setenv("OPENALEX_API_KEYS", value)
    with pytest.raises(ValueError) as caught:
        api.load_api_keys(tmp_path / ".env")
    assert value not in str(caught.value)


def test_exhausted_key_switches_for_the_same_author_and_stays_on_the_next_key(capsys):
    transport = Transport([
        Response(429, {"error": "not_enough_credits"}), Response(), Response(),
    ])
    client = api.OpenAlexClient(["private-first", "private-second"],
                               api.Policy(date(2026, 10, 25)), session=transport, interval=0)
    assert client.fetch("A1")["total_matching_recent_works"] == 1
    assert client.fetch("A2")["total_matching_recent_works"] == 1
    requests_made = [call[1] for call in transport.calls]
    assert [r["headers"]["Authorization"] for r in requests_made] == [
        "Bearer private-first", "Bearer private-second", "Bearer private-second",
    ]
    assert "authorships.author.id:A1," in requests_made[0]["params"]["filter"]
    assert requests_made[0]["params"] == requests_made[1]["params"]
    output = capsys.readouterr().out
    assert "private-first" not in output and "private-second" not in output


def test_all_exhausted_keys_stop_without_cycling_forever():
    transport = Transport([Response(429, {}, {"X-RateLimit-Remaining": "0"}) for _ in range(2)])
    client = api.OpenAlexClient(["first", "second"], api.Policy(date(2026, 10, 25)),
                               session=transport, interval=0)
    for _ in range(2):
        with pytest.raises(api.AllowanceError, match="All configured API keys"):
            client.fetch("A1")
    assert len(transport.calls) == 2


def test_temporary_rate_limits_retry_the_same_key():
    sleeps = []
    transport = Transport([Response(429, {"error": "Rate limit exceeded"}), Response()])
    client = api.OpenAlexClient(["first", "second"], api.Policy(date(2026, 10, 25)),
                               session=transport, interval=0, sleeper=sleeps.append)
    assert client.fetch("A1")["total_matching_recent_works"] == 1
    assert sleeps == [1.0]
    assert all(call[1]["headers"]["Authorization"] == "Bearer first" for call in transport.calls)


def test_persistent_rate_limits_do_not_consume_other_keys():
    transport = Transport([Response(429, {"error": "Rate limit exceeded"})])
    client = api.OpenAlexClient(["first", "second"], api.Policy(date(2026, 10, 25)),
                               session=transport, interval=0, retries=0)
    with pytest.raises(api.RateLimitError):
        client.fetch("A1")
    assert len(transport.calls) == 1


@pytest.mark.parametrize("status,kind", [(403, api.AuthenticationError), (400, api.QueryError)])
def test_authentication_and_query_errors_are_not_treated_as_exhausted_keys(status, kind):
    transport = Transport([Response(status, {"message": "private-first"})])
    client = api.OpenAlexClient(["private-first", "private-second"],
                               api.Policy(date(2026, 10, 25)), session=transport, interval=0)
    with pytest.raises(kind) as caught:
        client.fetch("A1")
    assert "private-first" not in str(caught.value)
    assert len(transport.calls) == 1
