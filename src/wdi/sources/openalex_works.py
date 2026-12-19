"""Works of the seed authors from the OpenAlex API (the export contains no works).

One JSON line per seed author: {"author_id", "works": [{"id", "title", "doi", "year", "date", "venue",
"coauthors"}]}. Next to it, the detail file: every work object as the API returned it with the fields of
SELECT, one per line (gzip).
The seed = the authors of an OpenAlex export with at least seed_min_ai_share of their topics in AI or CV.

The requests are built by works_request(); change the query there. Everything else (seed selection,
batching, paging, rate limit, retries, output format) stays the same.

Requests: a page holds at most 200 works, so the number of requests follows the number of works. Authors
with at most max_works_per_author works are fetched authors_per_request at a time (all their works are
needed anyway); authors with more are fetched alone, so the API can stop at the limit.
"""

import http.client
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

from wdi.core.schema import bare_doi
from wdi.translation.openalex import AI_SUBFIELDS, RepairedJson, ai_share, short

API = "https://api.openalex.org"
# fields of a work we fetch (OpenAlex `select`): parse_work() reads some, the detail file keeps all of them
SELECT = ("id,doi,title,publication_year,publication_date,primary_location,authorships,type,language,"
          "cited_by_count,primary_topic,topics,keywords")

MAX_OR = 100  # OpenAlex accepts up to 100 values in one filter (a|b|c)


# --- the query ---------------------------------------------------------------------------------------

def works_request(author_ids: list[str], cfg: dict) -> tuple[str, dict]:
    """URL and parameters of the request for the works of one or more authors (first page; paging adds
    `cursor`). With several authors, the works of all of them come mixed in one result list."""
    return f"{API}/works", {
        "filter": "author.id:" + "|".join(author_ids),
        "sort": cfg["sort"],
        "per_page": 200 if len(author_ids) > 1 else min(200, cfg["max_works_per_author"]),
        "select": SELECT,
    }


# --- the rest ----------------------------------------------------------------------------------------

def seed(export: Path, min_ai_share: float = 0.0, subfields=AI_SUBFIELDS, max_authors: int = 0) -> dict[str, int]:
    """{author id (A…): works_count} of the export's authors with at least min_ai_share of their topics in the
    subfields, in file order."""
    authors = {}
    with open(export, "rb") as raw:
        for r in ijson.items(RepairedJson(raw), "item", use_float=True):
            aid = short(r.get("id"))
            if aid and aid not in authors and (not min_ai_share or ai_share(r, set(subfields)) >= min_ai_share):
                authors[aid] = int(r.get("works_count") or 0)
                if max_authors and len(authors) >= max_authors:
                    break
    return authors


def parse_work(w: dict) -> dict:
    source = ((w.get("primary_location") or {}).get("source") or {})
    return {
        "id": short(w.get("id")),
        "title": w.get("title"),
        "doi": bare_doi(w.get("doi")),
        "year": w.get("publication_year"),
        "date": w.get("publication_date"),
        "venue": source.get("display_name"),
        "coauthors": [{"id": short((a.get("author") or {}).get("id")), "name": (a.get("author") or {}).get("display_name")}
                      for a in w.get("authorships") or []],
    }


class OpenAlexError(RuntimeError):
    """The API refused: no or invalid key, or the daily budget is used up. Retrying does not help."""


class Client:
    """GET JSON from the OpenAlex API: at most `rate` requests per second over all threads, with retries.

    OpenAlex bills every request against a daily budget (free key: $1/day = 10,000 requests; without a key
    1,000 per IP and day, and no paging past the first page). `budget_left` is the last remaining count seen.
    With several keys, the next one takes over when the budget of the current one is used up.
    """

    def __init__(self, rate: float = 8.0, retries: int = 6, api_key: str | list[str] | None = None):
        self.interval, self.retries = 1 / rate, retries
        self.keys = [api_key] if isinstance(api_key, str) else list(api_key or [])
        self.key = 0  # index of the key in use
        self.lock, self.next = threading.Lock(), 0.0
        self.requests = 0
        self.budget_left: int | None = None

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next - now
            self.next = max(now, self.next) + self.interval
            self.requests += 1
        if delay > 0:
            time.sleep(delay)

    @property
    def extra(self) -> dict:
        return {"api_key": self.keys[self.key]} if self.keys else {}

    def next_key(self, used: int) -> bool:
        """The budget of key `used` is used up: switch to the next key (once, also when threads race)."""
        with self.lock:
            if self.key == used and self.key + 1 < len(self.keys):
                self.key += 1
                self.budget_left = None
            return self.key != used

    def get(self, url: str, params: dict) -> dict:
        attempt = 0
        while True:
            used = self.key
            full = f"{url}?{urllib.parse.urlencode({**params, **self.extra})}"
            self.wait()
            try:
                with urllib.request.urlopen(urllib.request.Request(full, headers={"User-Agent": "ie670-wdi"}),
                                            timeout=60) as r:
                    if (left := r.headers.get("X-RateLimit-Remaining")) is not None:
                        self.budget_left = int(left)
                    return json.load(r)
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")[:500]
                try:
                    text = json.loads(text).get("message") or text
                except ValueError:
                    pass
                wait = int(e.headers.get("Retry-After") or 0)
                if e.code in (401, 402, 403):
                    raise OpenAlexError(f"OpenAlex refused ({e.code}): {text}"
                                        + ("" if self.extra else " Set OPENALEX_API_KEY in .env.")) from None
                if e.code == 429 and wait > 120:
                    if self.next_key(used):
                        continue
                    raise OpenAlexError(f"OpenAlex daily budget used up: {text} Finished parts are saved; start the "
                                        f"refresh again in {wait / 3600:.1f} h and it continues.") from None
                if e.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise OpenAlexError(f"OpenAlex error {e.code}: {text}") from None
                time.sleep(max(wait, min(60, 2 ** attempt)))
                attempt += 1
                continue
            except (OSError, http.client.HTTPException):  # network: reset, TLS error, timeout, cut-off response
                if attempt == self.retries:
                    raise
            time.sleep(min(60, 2 ** attempt))
            attempt += 1


def batch_works(client: Client, author_ids: list[str], cfg: dict, raw=None) -> dict[str, list[dict]]:
    """{author id: up to max_works_per_author works} of the authors, following the cursor across pages.
    One author: the request stops at the limit. Several: all their works are read and each work goes to every
    author of the batch on it (a joint paper of two batch authors comes once but counts for both).
    raw(results): gets the work objects of each page as the API returned them."""
    url, params = works_request(author_ids, cfg)
    limit, wanted = cfg["max_works_per_author"], set(author_ids)
    works = {a: [] for a in author_ids}
    cursor = "*"
    while cursor and (len(author_ids) > 1 or len(works[author_ids[0]]) < limit):
        page = client.get(url, {**params, "cursor": cursor})
        if raw:
            raw(page.get("results", []))
        for w in page.get("results", []):
            parsed = parse_work(w)
            for a in {c["id"] for c in parsed["coauthors"]} & wanted:
                if len(works[a]) < limit:
                    works[a].append(parsed)
        cursor = (page.get("meta") or {}).get("next_cursor") if page.get("results") else None
    return works


def batches(authors: dict[str, int], cfg: dict) -> list[list[str]]:
    """Authors with at most max_works_per_author works in groups of authors_per_request; the others alone."""
    size = max(1, min(MAX_OR, cfg["authors_per_request"]))
    small = [a for a, n in authors.items() if n <= cfg["max_works_per_author"]]
    big = [[a] for a, n in authors.items() if n > cfg["max_works_per_author"]]
    return [small[i:i + size] for i in range(0, len(small), size)] + big


def fetch_chunk(client: Client, authors: dict[str, int], cfg: dict, raw=None) -> Iterator[str]:
    """JSON lines of the authors (in the order of `authors`), fetched with cfg["parallel_requests"] threads.
    raw: a text file that gets every work object as the API returned it, one per line, as the pages come in
    (a work of authors in two batches comes twice)."""
    works, lock = {}, threading.Lock()

    def write(results: list[dict]) -> None:
        lines = "".join(json.dumps(w, ensure_ascii=False) + "\n" for w in results)
        with lock:
            raw.write(lines)

    with ThreadPoolExecutor(max_workers=cfg["parallel_requests"]) as pool:
        for result in pool.map(lambda b: batch_works(client, b, cfg, write if raw else None), batches(authors, cfg)):
            works.update(result)
    for aid in authors:
        yield json.dumps({"author_id": aid, "works": works[aid]}, ensure_ascii=False) + "\n"


def client_from_env(cfg: dict) -> Client:
    """OPENALEX_API_KEY comes from .env, never from config.yaml (the key is personal); several keys separated by
    commas are used one after the other."""
    keys = [k.strip() for k in os.environ.get("OPENALEX_API_KEY", "").split(",") if k.strip()]
    return Client(rate=cfg["requests_per_second"], api_key=keys)
