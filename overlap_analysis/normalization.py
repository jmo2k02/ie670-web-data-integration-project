"""Normalize comparison values without consulting person identifiers."""

import html
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import unquote, urlsplit


def normalize_doi(value: object) -> str | None:
    """Return a comparable DOI; preserve potentially meaningful suffix punctuation."""
    if not isinstance(value, str):
        return None
    text = html.unescape(value).strip()
    if text.lower().startswith(("https://", "http://")):
        parsed = urlsplit(text)
        if parsed.hostname not in {"doi.org", "dx.doi.org", "www.doi.org"}:
            return None
        text = parsed.path.lstrip("/")
    text = unquote(re.sub(r"^doi:\s*", "", text, flags=re.IGNORECASE)).strip().casefold()
    return text if re.fullmatch(r"10\.\d{4,9}/\S+", text) else None


def normalize_orcid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.lower().startswith(("https://", "http://")):
        parsed = urlsplit(text)
        if parsed.hostname not in {"orcid.org", "www.orcid.org"}:
            return None
        text = parsed.path.strip("/")
    text = text.upper()
    return text if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", text) else None


def normalize_title(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", html.unescape(value)).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def name_similarity(left: tuple[str, ...], right: tuple[str, ...]) -> float:
    """Best token-order-insensitive name similarity; only a candidate review aid."""
    def signature(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", value)
        text = "".join(c for c in decomposed if not unicodedata.combining(c))
        return " ".join(sorted(normalize_title(text).split()))

    a = {signature(name) for name in left} - {""}
    b = {signature(name) for name in right} - {""}
    return max((SequenceMatcher(None, x, y).ratio() for x in a for y in b), default=0.0)
