import json

from wdi import openalex_works as ow

from test_pipeline import oa

CFG = {"max_works_per_author": 3, "sort": "publication_year:desc", "parallel_requests": 2, "requests_per_second": 1000}


def work(i, author="A1"):
    return {"id": f"https://openalex.org/W{i}", "doi": f"https://doi.org/10.1000/X{i}", "title": f"T{i}",
            "publication_year": 2000 + i, "primary_location": {"source": {"display_name": "NeurIPS"}},
            "authorships": [{"author": {"id": f"https://openalex.org/{author}", "display_name": "Ada"}}]}


class FakeAPI:
    """Pages of 2 works per author; records every request."""

    def __init__(self, works_per_author=5, fail_on=None):
        self.n, self.fail_on, self.calls = works_per_author, fail_on, []
        self.requests = 0

    def get(self, url, params):
        self.calls.append(params)
        author = params["filter"].split(":")[1]
        if author == self.fail_on:
            raise RuntimeError(f"API down at {author}")
        start = 0 if params["cursor"] == "*" else int(params["cursor"])
        ids = range(start, min(start + 2, self.n))
        nxt = str(start + 2) if start + 2 < self.n else None
        return {"results": [work(i, author) for i in ids], "meta": {"next_cursor": nxt}}


def test_request_and_paging_respect_the_work_limit():
    url, params = ow.works_request("A1", CFG)
    assert url == "https://api.openalex.org/works" and params["filter"] == "author.id:A1"
    api = FakeAPI(works_per_author=5)
    works = ow.author_works(api, "A1", CFG)
    assert [w["id"] for w in works] == ["W0", "W1", "W2"]  # limit 3 of 5, over two pages
    assert works[0] == {"id": "W0", "title": "T0", "doi": "10.1000/x0", "year": 2000, "venue": "NeurIPS",
                        "coauthors": [{"id": "A1", "name": "Ada"}]}
    assert len(api.calls) == 2


def test_seed_filters_by_ai_share_and_limits(tmp_path):
    export = tmp_path / "authors.json"
    export.write_text(json.dumps([oa("A1", "Ada"), oa("A2", "Geo", share_ai=False), oa("A3", "Bob")]))
    subfields = ["Artificial Intelligence"]
    assert ow.seed(export, 0.0, subfields) == ["A1", "A2", "A3"]
    assert ow.seed(export, 0.2, subfields) == ["A1", "A3"]
    assert ow.seed(export, 0.2, subfields, max_authors=1) == ["A1"]


def test_fetch_chunk_keeps_author_order():
    lines = list(ow.fetch_chunk(FakeAPI(works_per_author=1), ["A3", "A1", "A2"], CFG))
    assert [json.loads(line)["author_id"] for line in lines] == ["A3", "A1", "A2"]
