import json

from wdi.sources import openalex_works as ow

from test_pipeline import oa

CFG = {"max_works_per_author": 3, "sort": "publication_year:desc", "parallel_requests": 2,
       "requests_per_second": 1000, "authors_per_request": 100}


def work(wid, year, *authors):
    return {"id": f"https://openalex.org/{wid}", "doi": f"https://doi.org/10.1000/{wid}", "title": f"T{wid}",
            "publication_year": year, "publication_date": f"{year}-03-01", "primary_location": {"source": {"display_name": "NeurIPS"}},
            "authorships": [{"author": {"id": f"https://openalex.org/{a}", "display_name": a}} for a in authors]}


class FakeAPI:
    """Each author has `n` works; `joint` works have several authors. Pages of 2 results; records requests."""

    def __init__(self, n=5, joint=(), fail_on=None):
        self.n, self.joint, self.fail_on, self.calls = n, list(joint), fail_on, []
        self.requests = 0

    def get(self, url, params):
        self.calls.append(params)
        authors = params["filter"].split(":", 1)[1].split("|")
        if self.fail_on in authors:
            raise RuntimeError(f"API down at {self.fail_on}")
        results = [work(f"W{a}x{i}", 2000 + i, a) for a in authors for i in range(self.n)]
        results += [work(wid, 2020, *names) for wid, names in self.joint if set(names) & set(authors)]
        start = 0 if params["cursor"] == "*" else int(params["cursor"])
        nxt = str(start + 2) if start + 2 < len(results) else None
        return {"results": results[start:start + 2], "meta": {"next_cursor": nxt}}


def test_one_author_stops_at_the_limit():
    url, params = ow.works_request(["A1"], CFG)
    assert url == "https://api.openalex.org/works" and params["filter"] == "author.id:A1" and params["per_page"] == 3
    api = FakeAPI(n=5)
    works = ow.batch_works(api, ["A1"], CFG)["A1"]
    assert [w["id"] for w in works] == ["WA1x0", "WA1x1", "WA1x2"]  # limit 3 of 5, over two pages
    assert works[0] == {"id": "WA1x0", "title": "TWA1x0", "doi": "10.1000/wa1x0", "year": 2000, "date": "2000-03-01",
                        "venue": "NeurIPS", "coauthors": [{"id": "A1", "name": "A1"}]}
    assert params["select"] == ow.SELECT and "publication_date" in ow.SELECT
    assert len(api.calls) == 2  # the third page is never requested


def test_batch_reads_all_works_and_a_joint_paper_counts_for_both():
    assert ow.works_request(["A1", "A2"], CFG)[1]["filter"] == "author.id:A1|A2"
    api = FakeAPI(n=1, joint=[("WJ", ("A1", "A2"))])
    works = ow.batch_works(api, ["A1", "A2"], CFG)
    assert [w["id"] for w in works["A1"]] == ["WA1x0", "WJ"] and [w["id"] for w in works["A2"]] == ["WA2x0", "WJ"]


def test_small_authors_are_batched_prolific_ones_go_alone():
    authors = {"A1": 2, "A2": 500, "A3": 3, "A4": 1}
    assert ow.batches(authors, CFG) == [["A1", "A3", "A4"], ["A2"]]
    assert ow.batches(authors, {**CFG, "authors_per_request": 2}) == [["A1", "A3"], ["A4"], ["A2"]]
    assert ow.batches(authors, {**CFG, "authors_per_request": 1}) == [["A1"], ["A3"], ["A4"], ["A2"]]


def test_seed_filters_by_ai_share_and_limits(tmp_path):
    export = tmp_path / "authors.json"
    export.write_text(json.dumps([oa("A1", "Ada"), oa("A2", "Geo", share_ai=False), oa("A3", "Bob")]))
    subfields = ["Artificial Intelligence"]
    assert ow.seed(export, 0.0, subfields) == {"A1": 10, "A2": 10, "A3": 10}
    assert list(ow.seed(export, 0.2, subfields)) == ["A1", "A3"]
    assert list(ow.seed(export, 0.2, subfields, max_authors=1)) == ["A1"]


def test_fetch_chunk_keeps_author_order():
    lines = list(ow.fetch_chunk(FakeAPI(n=1), {"A3": 1, "A1": 9, "A2": 1}, CFG))
    assert [json.loads(line)["author_id"] for line in lines] == ["A3", "A1", "A2"]


def test_fetch_chunk_writes_the_work_objects_to_the_detail_file():
    import io
    raw = io.StringIO()
    list(ow.fetch_chunk(FakeAPI(n=2), {"A1": 2, "A2": 9}, CFG, raw))
    works = [json.loads(line) for line in raw.getvalue().splitlines()]
    assert sorted(w["id"] for w in works) == ["https://openalex.org/WA1x0", "https://openalex.org/WA1x1",
                                              "https://openalex.org/WA2x0", "https://openalex.org/WA2x1"]
    assert works[0]["primary_location"] == {"source": {"display_name": "NeurIPS"}}  # as the API returned it


def test_refusals_explain_themselves_and_are_not_retried(monkeypatch):
    import io
    import urllib.error

    import pytest

    calls = []

    def refuse(code, body, retry_after=None):
        def urlopen(req, timeout=None):
            calls.append(req.full_url)
            headers = {"Retry-After": str(retry_after)} if retry_after else {}
            raise urllib.error.HTTPError(req.full_url, code, "refused", headers, io.BytesIO(body.encode()))
        return urlopen

    monkeypatch.setattr(ow.urllib.request, "urlopen",
                        refuse(401, '{"error": "x", "message": "API key required for cursor paging"}'))
    with pytest.raises(ow.OpenAlexError, match="cursor paging.*Set OPENALEX_API_KEY"):
        ow.Client(rate=1000).get(ow.API + "/works", {})
    assert len(calls) == 1

    monkeypatch.setattr(ow.urllib.request, "urlopen", refuse(429, '{"message": "Daily budget exceeded."}', 7200))
    with pytest.raises(ow.OpenAlexError, match="budget used up.*again in 2.0 h"):
        ow.Client(rate=1000, api_key="k").get(ow.API + "/works", {})


def test_next_key_takes_over_when_the_budget_is_used_up(monkeypatch):
    import io
    import urllib.error

    import pytest

    calls = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

    def ok_or_refuse(req, timeout=None):
        calls.append(req.full_url)
        if "api_key=b" not in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 429, "refused", {"Retry-After": "7200"},
                                         io.BytesIO(b'{"message": "Insufficient budget."}'))
        r = Response(b'{"results": []}')
        r.headers = {"X-RateLimit-Remaining": "9999"}
        return r

    monkeypatch.setattr(ow.urllib.request, "urlopen", ok_or_refuse)
    client = ow.Client(rate=1000, api_key=["a", "b"])
    assert client.get(ow.API + "/works", {}) == {"results": []}
    assert [u.rsplit("api_key=", 1)[1] for u in calls] == ["a", "b"] and client.budget_left == 9999

    calls.clear()
    with pytest.raises(ow.OpenAlexError, match="budget used up"):
        ow.Client(rate=1000, api_key=["a", "c"]).get(ow.API + "/works", {})
    assert [u.rsplit("api_key=", 1)[1] for u in calls] == ["a", "c"]


def test_keys_from_env_are_separated_by_commas(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", " a, b ,,c")
    assert ow.client_from_env({"requests_per_second": 8.0}).keys == ["a", "b", "c"]


def test_network_errors_are_retried(monkeypatch):
    import io
    import ssl

    class Response(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

    errors = [ssl.SSLError("bad record mac"), ConnectionResetError()]

    def flaky(req, timeout=None):
        if errors:
            raise errors.pop(0)
        return Response(b'{"results": []}')

    monkeypatch.setattr(ow.urllib.request, "urlopen", flaky)
    monkeypatch.setattr(ow.time, "sleep", lambda s: None)
    assert ow.Client(rate=1000, api_key="k").get(ow.API + "/works", {}) == {"results": []} and not errors
