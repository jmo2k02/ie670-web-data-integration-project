"""OpenAlex metadata requests with fixed publication scope and safe authentication."""

import os
import re
import shlex
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import requests

WORK_TYPES = (
    "article", "conference-paper", "review", "book-chapter", "data-paper", "software-paper",
)
FIELDS = ("id", "title", "doi", "type", "publication_date", "publication_year", "primary_location")


class CollectionError(Exception):
    """Safe to display; raw HTTP exception details and server messages stay private."""


class AuthenticationError(CollectionError):
    pass


class AllowanceError(CollectionError):
    pass


class RateLimitError(CollectionError):
    pass


class QueryError(CollectionError):
    pass


@dataclass(frozen=True)
class Policy:
    as_of: date
    years: int = 10
    max_works: int = 50

    def __post_init__(self) -> None:
        if not 1 <= self.years < self.as_of.year:
            raise ValueError("years must be positive and less than the cutoff year")
        if not 1 <= self.max_works <= 100:
            raise ValueError("max-works must be between 1 and 100")

    @property
    def from_date(self) -> date:
        try:
            return self.as_of.replace(year=self.as_of.year - self.years)
        except ValueError:
            return self.as_of.replace(year=self.as_of.year - self.years, day=28)

    def to_dict(self) -> dict:
        return {
            "as_of": self.as_of.isoformat(), "from_date": self.from_date.isoformat(),
            "years": self.years, "max_works": self.max_works,
            "types": list(WORK_TYPES), "fields": list(FIELDS), "corpus": "core",
        }


def load_api_keys(path: Path) -> list[str]:
    """Environment overrides the file; a plural setting wins within either source."""
    names = ("OPENALEX_API_KEYS", "OPENALEX_API_KEY")
    values = {name: os.environ.get(name, "").strip() for name in names}
    if not any(values.values()) and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(OPENALEX_API_KEYS?)\s*=\s*(.*)$", line)
            if match:
                name = match.group(1)
                try:
                    parts = shlex.split(match.group(2), comments=True)
                except ValueError:
                    raise ValueError(f"Check {name} quoting in .env") from None
                if len(parts) > 1:
                    raise ValueError(f"Quote the complete {name} value in .env")
                values[name] = parts[0].strip() if parts else ""
    if values["OPENALEX_API_KEYS"]:
        keys = [key.strip() for key in values["OPENALEX_API_KEYS"].split(",")]
    elif values["OPENALEX_API_KEY"]:
        keys = [values["OPENALEX_API_KEY"]]
    else:
        raise ValueError("Set OPENALEX_API_KEYS (or OPENALEX_API_KEY) or supply --env-file PATH")
    if any(not key or any(c.isspace() for c in key) for key in keys):
        raise ValueError("API keys must be nonempty values without internal whitespace")
    return list(dict.fromkeys(keys))


def load_api_key(path: Path) -> str:
    """Compatibility helper for callers that need only the first configured key."""
    return load_api_keys(path)[0]


def validate_works(works: object, policy: Policy) -> list[dict]:
    if not isinstance(works, list) or len(works) > policy.max_works:
        raise CollectionError("Invalid publication list or work cap exceeded")
    dates, seen, clean = [], set(), []
    for work in works:
        if not isinstance(work, dict):
            raise CollectionError("Invalid publication object")
        identifier = work.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(r"https://openalex\.org/W\d+", identifier):
            raise CollectionError("Publication is missing a valid OpenAlex ID")
        if identifier in seen:
            raise CollectionError("Duplicate OpenAlex work IDs in a response")
        seen.add(identifier)
        if work.get("type") not in WORK_TYPES:
            raise CollectionError("Publication type is outside the configured scope")
        try:
            published = date.fromisoformat(work.get("publication_date", ""))
        except (TypeError, ValueError):
            raise CollectionError("Invalid publication date") from None
        if not policy.from_date <= published <= policy.as_of:
            raise CollectionError("Publication date is outside the configured window")
        dates.append(published)
        clean.append({field: work.get(field) for field in FIELDS})
    if dates != sorted(dates, reverse=True):
        raise CollectionError("Publication response is not ordered newest first")
    return clean


def request_parameters(author_id: str, policy: Policy) -> dict:
    if not re.fullmatch(r"A\d+", author_id):
        raise ValueError("Expected an OpenAlex author ID such as A5086198262")
    return {
        "filter": f"authorships.author.id:{author_id},type:{'|'.join(WORK_TYPES)},"
                  f"from_publication_date:{policy.from_date.isoformat()},"
                  f"to_publication_date:{policy.as_of.isoformat()}",
        "sort": "publication_date:desc", "per_page": policy.max_works,
        "select": ",".join(FIELDS), "corpus": "core",
    }


class OpenAlexClient:
    def __init__(
        self, key: str | list[str], policy: Policy, *, session: requests.Session | None = None,
        interval: float = 0.25, retries: int = 3,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.keys = list(dict.fromkeys([key] if isinstance(key, str) else key))
        if not self.keys:
            raise ValueError("Configure at least one OpenAlex API key")
        self.key_index, self.policy = 0, policy
        self.session = session if session is not None else requests.Session()
        self.interval, self.retries, self.sleep = interval, retries, sleeper
        self.last_request: float | None = None

    def parameters(self, author_id: str) -> dict:
        return request_parameters(author_id, self.policy)

    def fetch(self, author_id: str) -> dict:
        while self.key_index < len(self.keys):
            try:
                return self._fetch_with_current_key(author_id)
            except AllowanceError:
                print(f"API key {self.key_index + 1}/{len(self.keys)}: daily allowance exhausted.",
                      flush=True)
                self.key_index += 1
                if self.key_index < len(self.keys):
                    print(f"Switching to API key {self.key_index + 1}/{len(self.keys)} "
                          f"and retrying {author_id}.", flush=True)
        raise AllowanceError("All configured API keys exhausted their daily allowance; "
                             "progress is saved. Add available keys or resume after the reset")

    def _fetch_with_current_key(self, author_id: str) -> dict:
        params = self.parameters(author_id)
        for attempt in range(self.retries + 1):
            if self.last_request is not None:
                wait = self.interval - (time.monotonic() - self.last_request)
                if wait > 0:
                    self.sleep(wait)
            self.last_request = time.monotonic()
            try:
                response = self.session.get(
                    "https://api.openalex.org/works", params=params,
                    headers={"Authorization": f"Bearer {self.keys[self.key_index]}",
                             "User-Agent": "openalex-recent-works-collector/0.1"},
                    timeout=(10, 30),
                )
            except requests.RequestException:
                if attempt == self.retries:
                    raise CollectionError("Network request failed after retries") from None
                self.sleep(float(min(2 ** attempt, 30)))
                continue
            status = response.status_code
            if status in {401, 403}:
                raise AuthenticationError("OpenAlex authentication failed; verify your own API key")
            if status == 429:
                try:
                    code = response.json().get("error")
                except (ValueError, AttributeError):
                    code = None
                try:
                    remaining = float(response.headers.get("X-RateLimit-Remaining", "nan"))
                except (ValueError, TypeError):
                    remaining = float("nan")
                if code == "not_enough_credits" or remaining <= 0:
                    raise AllowanceError("OpenAlex allowance is exhausted; resume later or hand off the collection")
            if status == 429 or status >= 500:
                if attempt == self.retries:
                    if status == 429:
                        raise RateLimitError("OpenAlex rate limit persisted; progress is saved. "
                                             "Wait before resuming")
                    raise CollectionError(f"OpenAlex server error after retries (HTTP {status})")
                try:
                    delay = float(response.headers.get("Retry-After", 2 ** attempt))
                except ValueError:
                    delay = float(2 ** attempt)
                self.sleep(min(max(delay, 0), 30))
                continue
            if status != 200:
                raise QueryError(f"OpenAlex rejected the query (HTTP {status}); check the API configuration")
            try:
                payload = response.json()
                works = validate_works(payload["results"], self.policy)
                total = payload.get("meta", {}).get("count")
            except (KeyError, ValueError, TypeError, AttributeError):
                raise CollectionError("Invalid JSON response from OpenAlex") from None
            if type(total) is not int or total < len(works):
                raise CollectionError("Invalid OpenAlex total count")
            if len(works) < min(total, self.policy.max_works):
                raise CollectionError("OpenAlex returned an incomplete first page; this author remains pending")
            return {"works": works, "total_matching_recent_works": total,
                    "fetched_at": datetime.now(timezone.utc).isoformat(), "source_request": params}
        raise CollectionError("Collection did not complete")
