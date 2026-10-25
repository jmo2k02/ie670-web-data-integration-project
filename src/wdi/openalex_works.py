"""Works of the seed authors from the OpenAlex API (the export contains no works).

One JSON line per seed author: {"author_id", "works": [{"id", "title", "doi", "year", "venue", "coauthors"}]}.
The seed = the authors of an OpenAlex export with at least seed_min_ai_share of their topics in AI or CV.

The request for one author is built by works_request(); change the query there. Everything else
(seed selection, paging, rate limit, retries, output format) stays the same.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ijson

from wdi.openalex import AI_SUBFIELDS, RepairedJson, ai_share, short
from wdi.schema import bare_doi

API = "https://api.openalex.org"
# fields of a work we keep (OpenAlex `select`); parse_work() reads exactly these
SELECT = "id,doi,title,publication_year,primary_location,authorships"


# --- the query ---------------------------------------------------------------------------------------

def works_request(author_id: str, cfg: dict) -> tuple[str, dict]:
    """URL and parameters of the request for the works of one author (first page; paging adds `cursor`)."""
    return f"{API}/works", {
        "filter": f"author.id:{author_id}",
        "sort": cfg["sort"],
        "per_page": min(200, cfg["max_works_per_author"]),
        "select": SELECT,
    }


# --- the rest ----------------------------------------------------------------------------------------

def seed(export: Path, min_ai_share: float = 0.0, subfields=AI_SUBFIELDS, max_authors: int = 0) -> list[str]:
    """Author ids (A…) of the export with at least min_ai_share of their topics in the subfields, in file order."""
    ids, seen = [], set()
    with open(export, "rb") as raw:
        for r in ijson.items(RepairedJson(raw), "item", use_float=True):
            aid = short(r.get("id"))
            if aid and aid not in seen and (not min_ai_share or ai_share(r, set(subfields)) >= min_ai_share):
                seen.add(aid)
                ids.append(aid)
                if max_authors and len(ids) >= max_authors:
                    break
    return ids


def parse_work(w: dict) -> dict:
    source = ((w.get("primary_location") or {}).get("source") or {})
    return {
        "id": short(w.get("id")),
        "title": w.get("title"),
        "doi": bare_doi(w.get("doi")),
        "year": w.get("publication_year"),
        "venue": source.get("display_name"),
        "coauthors": [{"id": short((a.get("author") or {}).get("id")), "name": (a.get("author") or {}).get("display_name")}
                      for a in w.get("authorships") or []],
    }


class Client:
    """GET JSON from the OpenAlex API: at most `rate` requests per second over all threads, with retries."""

    def __init__(self, rate: float = 8.0, retries: int = 6, mailto: str | None = None, api_key: str | None = None):
        self.interval, self.retries = 1 / rate, retries
        self.extra = {k: v for k, v in (("mailto", mailto), ("api_key", api_key)) if v}
        self.lock, self.next = threading.Lock(), 0.0
        self.requests = 0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next - now
            self.next = max(now, self.next) + self.interval
            self.requests += 1
        if delay > 0:
            time.sleep(delay)

    def get(self, url: str, params: dict) -> dict:
        full = f"{url}?{urllib.parse.urlencode({**params, **self.extra})}"
        for attempt in range(self.retries + 1):
            self.wait()
            try:
                with urllib.request.urlopen(urllib.request.Request(full, headers={"User-Agent": "ie670-wdi"}),
                                            timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == self.retries:
                    raise
            time.sleep(min(60, 2 ** attempt))
        raise AssertionError("unreachable")


def author_works(client: Client, author_id: str, cfg: dict) -> list[dict]:
    """Up to max_works_per_author works of the author, following the cursor across pages."""
    url, params = works_request(author_id, cfg)
    works, cursor = [], "*"
    while cursor and len(works) < cfg["max_works_per_author"]:
        page = client.get(url, {**params, "cursor": cursor})
        works += [parse_work(w) for w in page.get("results", [])]
        cursor = (page.get("meta") or {}).get("next_cursor") if page.get("results") else None
    return works[: cfg["max_works_per_author"]]


def fetch_chunk(client: Client, author_ids: list[str], cfg: dict) -> Iterator[str]:
    """JSON lines of the authors, in order, fetched with cfg["parallel_requests"] threads."""
    with ThreadPoolExecutor(max_workers=cfg["parallel_requests"]) as pool:
        for aid, works in zip(author_ids, pool.map(lambda a: author_works(client, a, cfg), author_ids)):
            yield json.dumps({"author_id": aid, "works": works}, ensure_ascii=False) + "\n"


def client_from_env(cfg: dict) -> Client:
    """OPENALEX_MAILTO (polite pool) and OPENALEX_API_KEY come from .env, never from config.yaml."""
    return Client(rate=cfg["requests_per_second"], mailto=os.environ.get("OPENALEX_MAILTO"),
                  api_key=os.environ.get("OPENALEX_API_KEY"))
