"""Filtered, resumable OpenAlex requests with credentials confined to headers."""

import hashlib
import json
import os
import re
import shlex
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import requests

PUBLICATION_TYPES = (
    "article", "conference-paper", "review", "book-chapter", "data-paper", "software-paper",
)
SELECTED_FIELDS = ("id", "title", "doi", "type", "publication_date", "publication_year")


class CollectionError(Exception):
    """A safe-to-display collection failure; never includes raw request exceptions."""


class AuthenticationError(CollectionError):
    pass


class RateLimitError(CollectionError):
    pass


class QueryError(CollectionError):
    pass


def publication_start_date(as_of: date, years: int) -> date | None:
    """Inclusive rolling-year boundary; zero preserves the original unrestricted mode."""
    if years < 0 or years >= as_of.year:
        raise ValueError("years must be nonnegative and less than the cutoff year")
    if years == 0:
        return None
    try:
        return as_of.replace(year=as_of.year - years)
    except ValueError:  # February 29 when the destination year is not a leap year.
        return as_of.replace(year=as_of.year - years, day=28)


def load_api_key(path: Path) -> str:
    """Read just OPENALEX_API_KEY, supporting simple quoted .env assignments."""
    value = os.environ.get("OPENALEX_API_KEY", "").strip()
    if not value and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"^\s*(?:export\s+)?OPENALEX_API_KEY\s*=\s*(.*)$", line)
            if match:
                try:
                    parts = shlex.split(match.group(1), comments=True)
                except ValueError:
                    raise ValueError("Check the quotes around OPENALEX_API_KEY in .env") from None
                if len(parts) > 1:
                    raise ValueError("OPENALEX_API_KEY must be a single value")
                value = parts[0] if parts else ""
    if not value or any(c.isspace() for c in value):
        raise ValueError("Set OPENALEX_API_KEY in the environment or the project's .env file")
    return value


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@dataclass(frozen=True)
class FetchResult:
    works: list[dict]
    from_cache: bool
    total_matching_works: int | None
    fetched_at: str
    derived_from_unbounded: bool = False


class OpenAlexClient:
    def __init__(
        self,
        api_key: str,
        cache_dir: Path,
        as_of: date,
        max_works: int = 50,
        publication_types: tuple[str, ...] = PUBLICATION_TYPES,
        session: requests.Session | None = None,
        interval: float = 0.25,
        retries: int = 3,
        sleeper: Callable[[float], None] = time.sleep,
        offline: bool = False,
        years: int = 10,
    ) -> None:
        self.api_key = api_key
        self.cache_dir = cache_dir
        self.as_of = as_of
        self.from_date = publication_start_date(as_of, years)
        self.max_works = max_works
        self.publication_types = publication_types
        self.session = session if session is not None else requests.Session()
        self.interval = interval
        self.retries = retries
        self.sleep = sleeper
        self.last_request: float | None = None
        self.offline = offline

    def parameters(self, author_id: str) -> dict:
        lower_bound = f",from_publication_date:{self.from_date.isoformat()}" if self.from_date else ""
        return {
            "filter": (
                f"authorships.author.id:{author_id},type:{'|'.join(self.publication_types)},"
                f"to_publication_date:{self.as_of.isoformat()}{lower_bound}"
            ),
            "corpus": "core",
            "sort": "publication_date:desc",
            "per_page": self.max_works,
            "select": ",".join(SELECTED_FIELDS),
        }

    def _validate(self, works: object, *, apply_window: bool = True) -> list[dict]:
        if not isinstance(works, list) or len(works) > self.max_works:
            raise CollectionError("Unexpected OpenAlex publication list")
        clean, seen = [], set()
        for work in works:
            if not isinstance(work, dict):
                raise CollectionError("Unexpected OpenAlex work record")
            identifier = work.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(
                r"https://openalex\.org/W\d+", identifier,
            ):
                raise CollectionError("OpenAlex work is missing a valid ID")
            if work.get("type") not in self.publication_types:
                raise CollectionError("OpenAlex returned a work type outside the publication filter")
            try:
                published = date.fromisoformat(work.get("publication_date", ""))
            except (TypeError, ValueError):
                raise CollectionError("OpenAlex returned an invalid publication date") from None
            if published > self.as_of:
                raise CollectionError("OpenAlex returned a publication after the requested cutoff")
            if apply_window and self.from_date and published < self.from_date:
                raise CollectionError("OpenAlex returned a publication before the requested window")
            if identifier not in seen:
                seen.add(identifier)
                clean.append({field: work.get(field) for field in SELECTED_FIELDS})
        return clean

    def _cache_path(self, author_id: str, params: dict) -> Path:
        digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:20]
        return self.cache_dir / digest / f"{author_id}.json"

    def _read_cache(self, path: Path, params: dict, *, apply_window: bool = True) -> dict | None:
        if not path.is_file():
            return None
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["request"] == params and saved["schema_version"] == 1:
                saved["works"] = self._validate(saved["works"], apply_window=apply_window)
                # These fields are required before a response can be reused.
                saved["fetched_at"], saved["total_matching_works"]
                return saved
        except (ValueError, KeyError, TypeError, CollectionError):
            pass
        return None

    def fetch(self, author_id: str) -> FetchResult:
        if not re.fullmatch(r"A\d+", author_id):
            raise ValueError("Expected an OpenAlex author ID such as A5086198262")
        params = self.parameters(author_id)
        path = self._cache_path(author_id, params)
        saved = self._read_cache(path, params)
        if saved:
            return FetchResult(saved["works"], True, saved["total_matching_works"],
                               saved["fetched_at"], bool(saved.get("derived_from_request")))

        if self.from_date:
            # Filtering a newest-first top-N list by a lower date boundary gives
            # the same top-N list as applying that boundary before the limit.
            original_params = {**params, "filter": ",".join(
                part for part in params["filter"].split(",")
                if not part.startswith("from_publication_date:")
            )}
            original = self._read_cache(
                self._cache_path(author_id, original_params), original_params, apply_window=False,
            )
            if original:
                raw = original["works"]
                dates = [work["publication_date"] for work in raw]
                if dates == sorted(dates, reverse=True):
                    works = [work for work in raw if work["publication_date"] >= self.from_date.isoformat()]
                    total = original["total_matching_works"]
                    complete_source = isinstance(total, int) and total <= len(raw)
                    crossed_boundary = len(works) < len(raw)
                    # A capped response cannot reveal the total within the window
                    # unless it reaches the boundary or includes the entire source.
                    window_total = len(works) if complete_source or crossed_boundary else None
                    write_json(path, {
                        "schema_version": 1, "request": params, "works": works,
                        "fetched_at": original["fetched_at"], "total_matching_works": window_total,
                        "derived_from_request": original_params,
                    })
                    return FetchResult(works, True, window_total, original["fetched_at"], True)

        if self.offline:
            raise CollectionError(f"No valid cache entry for {author_id}; run online with the same cutoff")

        for attempt in range(self.retries + 1):
            if self.last_request is not None:
                remaining = self.interval - (time.monotonic() - self.last_request)
                if remaining > 0:
                    self.sleep(remaining)
            self.last_request = time.monotonic()
            try:
                response = self.session.get(
                    "https://api.openalex.org/works", params=params,
                    headers={"Authorization": f"Bearer {self.api_key}",
                             "User-Agent": "ie670-openalex-orcid-overlap/0.1"},
                    timeout=(10, 30),
                )
            except requests.RequestException:
                if attempt == self.retries:
                    raise CollectionError(
                        f"Network request failed after {attempt + 1} attempt(s)"
                    ) from None
                self.sleep(min(2 ** attempt, 30))
                continue
            status = response.status_code
            if status in {401, 403}:
                raise AuthenticationError(
                    f"OpenAlex authentication failed (HTTP {status}); check the key and email verification"
                )
            if status == 429:
                try:
                    payload = response.json()
                    code = payload.get("error", payload.get("code"))
                except (ValueError, AttributeError):
                    code = None
                remaining = response.headers.get("X-RateLimit-Remaining")
                if remaining in {"0", "0.0"} or code == "not_enough_credits":
                    raise RateLimitError("OpenAlex daily allowance is exhausted; rerun after it resets")
            if status == 429 or status >= 500:
                if attempt == self.retries:
                    if status == 429:
                        raise RateLimitError("OpenAlex rate limit persisted; cached progress is retained")
                    raise CollectionError(f"OpenAlex server failed after retries (HTTP {status})")
                try:
                    delay = float(response.headers.get("Retry-After", 2 ** attempt))
                except ValueError:
                    delay = float(2 ** attempt)
                self.sleep(min(max(delay, 0), 30))
                continue
            if status != 200:
                raise QueryError(
                    f"OpenAlex rejected the request (HTTP {status}); check supported filters and types"
                )
            try:
                payload = response.json()
                works = self._validate(payload["results"])
                total = payload.get("meta", {}).get("count")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise CollectionError("OpenAlex returned an invalid JSON response") from None
            fetched_at = datetime.now(timezone.utc).isoformat()
            write_json(path, {
                "schema_version": 1, "request": params, "fetched_at": fetched_at,
                "total_matching_works": total, "works": works,
            })
            return FetchResult(works, False, total, fetched_at)
        raise CollectionError("OpenAlex collection did not complete")
