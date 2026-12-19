"""ORCID records of the seed authors from the ORCID public API, and the ORCID export made from them.

ORCID itself cannot be searched for AI researchers, so the iDs come from the seed, the OpenAlex export:
  1. seed_ids():  the ORCID iDs of the export's authors (once each, in export order)
  2. fetch():     the full public record of each iD (GET /v3.0/<iD>/record), as the API returns it
  3. to_export(): the attributes of the ORCID export (orcid.json) from one record; works only of WORK_TYPES

These were the scripts extract_orcid_ids.py, raw_records_orcid.py and filtered_records_orcid.py of the first
ORCID export (prod/orcid_export@20261031-232034-70958a21); seed_ids() gives the same 32,611 iDs as they did.
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ijson

from wdi.translation.openalex import RepairedJson

API = "https://pub.orcid.org/v3.0"
TOKEN_URL = "https://orcid.org/oauth/token"
ORCID_ID = re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b", re.IGNORECASE)
# the work types the export keeps (ORCID writes them as journal-article, JOURNAL_ARTICLE or Journal Article)
WORK_TYPES = ["journal-article", "conference-paper", "book-chapter", "review"]


# --- 1. the iDs of the seed --------------------------------------------------------------------------------


def extract_orcid_id(value) -> str | None:
    """Extract an uppercase ORCID iD from a URL or string for ORCID API fetching.

    Example: `'https://orcid.org/0000-0002-9322-3515'` -> `'0000-0002-9322-3515'`.
    Intentionally distinct from `wdi.core.schema.bare_orcid` (case-sensitive regex that filters
    `0000-0000-0000*` placeholders) and `wdi.identity_resolution.blocking.checked_orcid` (strict host
    and ISO 7064 checksum check): API seed collection normalizes lowercase `x` and lets the API answer.
    """
    m = ORCID_ID.search(value) if isinstance(value, str) else None
    return m.group(0).upper() if m else None


def seed_ids(authors: Path) -> list[str]:
    """The ORCID iDs of the authors of an OpenAlex export (a JSON array), each once, in the export's order."""
    seen, ids = set(), []
    with open(authors, "rb") as raw:
        for author in ijson.items(RepairedJson(raw), "item"):
            if (i := extract_orcid_id(author.get("orcid"))) and i not in seen:
                seen.add(i)
                ids.append(i)
    return ids


# --- 2. the records from the API ---------------------------------------------------------------------------


class Client:
    """GET records from the ORCID public API: at most `rate` requests per second over all threads, with retries.

    With ORCID_CLIENT_ID and ORCID_CLIENT_SECRET in .env (public API credentials of an ORCID account, free at
    https://orcid.org/developer-tools) it reads with a /read-public token; without them anonymously, which ORCID
    allows at lower rates.
    """

    def __init__(self, rate: float = 12.0, retries: int = 6, token: str | None = None):
        self.interval, self.retries, self.token = 1 / rate, retries, token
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

    def record(self, orcid: str) -> tuple[int, dict | None]:
        """(HTTP status, record) of one iD; the record is None unless the status is 200. 404 (no such iD) and
        the other client errors are answers, not failures; rate limits, server and network errors are retried,
        then raised (the refresh stops and continues from its saved parts when started again)."""
        headers = {"Accept": "application/json", "User-Agent": "ie670-wdi"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in range(self.retries + 1):
            self.wait()
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{API}/{orcid}/record", headers=headers),
                                            timeout=60) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500:
                    return e.code, None
                error = f"HTTP {e.code}"
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                error = repr(e)
            if attempt < self.retries:
                time.sleep(min(60, 2 ** attempt))
        raise RuntimeError(f"ORCID API: {error} for {orcid} after {self.retries} retries")


def token(client_id: str, client_secret: str) -> str:
    """A /read-public access token for the public API (valid for about 20 years)."""
    data = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret,
                                   "grant_type": "client_credentials", "scope": "/read-public"}).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["access_token"]


def client_from_env(cfg: dict) -> Client:
    """ORCID_CLIENT_ID and ORCID_CLIENT_SECRET come from .env, never from config.yaml (they are personal)."""
    cid, secret = os.environ.get("ORCID_CLIENT_ID", "").strip(), os.environ.get("ORCID_CLIENT_SECRET", "").strip()
    return Client(rate=cfg["requests_per_second"], token=token(cid, secret) if cid and secret else None)


def fetch(client: Client, ids: list[str], parallel: int, missing: dict[str, int]) -> Iterator[str]:
    """One JSON line per record of the iDs, in their order, as the API returned it. iDs without a record
    (deleted, deactivated or never public) go into missing as {iD: HTTP status}."""
    with ThreadPoolExecutor(parallel) as pool:
        for orcid, (status, rec) in zip(ids, pool.map(client.record, ids)):
            if rec is None:
                missing[orcid] = status
            else:
                yield json.dumps(rec, ensure_ascii=False) + "\n"


# --- 3. the export ----------------------------------------------------------------------------------------


def work_type(raw) -> str:
    """'JOURNAL_ARTICLE', 'Journal Article', 'journal-article' -> 'journal-article'."""
    return (raw or "").strip().lower().replace("_", "-").replace(" ", "-")


def _value(obj, *path):
    """obj[path[0]][path[1]]..., None where a level is missing or null."""
    for key in path:
        obj = (obj or {}).get(key)
    return obj


def to_export(rec: dict, work_types=WORK_TYPES) -> dict:
    """The 13 attributes of the ORCID export from one record of the API."""
    person, activities = rec.get("person") or {}, rec.get("activities-summary") or {}

    name = person.get("name") or {}
    full_name = f"{_value(name, 'given-names', 'value') or ''} {_value(name, 'family-name', 'value') or ''}".strip()
    if not full_name:
        full_name = (_value(name, "credit-name", "value") or "").strip()
    variants = [o["content"] for o in _value(person, "other-names", "other-name") or [] if o.get("content")]

    # current affiliation: the first employment without an end date, else the first employment
    current, employers = "", []
    for group in _value(activities, "employments", "affiliation-group") or []:
        for summary in group.get("summaries") or []:
            emp = summary.get("employment-summary") or {}
            if org := _value(emp, "organization", "name"):
                if org not in employers:
                    employers.append(org)
                if not emp.get("end-date") and not current:
                    current = org
    current = current or (employers[0] if employers else "")

    keywords = [k["content"] for k in _value(person, "keywords", "keyword") or [] if k.get("content")]

    education = []
    for group in [*(_value(activities, "educations", "affiliation-group") or []),
                  *(_value(activities, "qualifications", "affiliation-group") or [])]:
        for summary in group.get("summaries") or []:
            edu = summary.get("education-summary") or summary.get("qualification-summary") or {}
            org, role = _value(edu, "organization", "name") or "", edu.get("role-title") or ""
            entry = f"{role} at {org}" if role and org else role or org
            if entry and entry not in education:
                education.append(entry)

    # works of the allowed types, each title once
    allowed, works, titles, years = set(work_types), [], set(), []
    for group in _value(activities, "works", "group") or []:
        for summary in group.get("work-summary") or []:
            if work_type(summary.get("type")) not in allowed:
                continue
            title = _value(summary, "title", "title", "value")
            if not title or title in titles:
                continue
            doi = next((e.get("external-id-value") or "" for e in _value(summary, "external-ids", "external-id") or []
                        if (e.get("external-id-type") or "").lower() == "doi"), "")
            year = _value(summary, "publication-date", "year", "value")
            year = int(year) if year and str(year).isdigit() else None
            if year is not None:
                years.append(year)
            titles.add(title)
            works.append({"title": title, "doi": doi, "publication_year": year})

    addresses = _value(person, "addresses", "address") or []
    emails = _value(person, "emails", "email") or []
    return {
        "name": full_name,
        "name_variants": variants,
        "orcid": _value(rec, "orcid-identifier", "path") or "",
        "current_affiliation": current,
        "keywords": keywords,
        "education": education,
        "works": works,
        "paper_count": len(works),
        "country": _value(addresses[0], "country", "value") or "" if addresses else "",
        "email": emails[0].get("email") or "" if emails else "",
        "external_ids": [f"{e.get('external-id-type')}:{e.get('external-id-value')}"
                         for e in _value(person, "external-identifiers", "external-identifier") or []
                         if e.get("external-id-value")],
        "first_publication_year": min(years) if years else None,
        "last_publication_year": max(years) if years else None,
    }


def write_export(records, out: Path, work_types=WORK_TYPES) -> dict:
    """The export of the records (an iterable of JSON lines of the API) as a JSON array; returns counts."""
    n = works = 0
    with open(out, "w", encoding="utf-8") as f:
        f.write("[")
        for line in records:
            if not line.strip():
                continue
            r = to_export(json.loads(line), work_types)
            f.write(("," if n else "") + "\n" + json.dumps(r, ensure_ascii=False))
            n += 1
            works += r["paper_count"]
        f.write("\n]\n")
    return {"researchers": n, "works": works, "works_per_researcher": round(works / n, 1) if n else 0}
