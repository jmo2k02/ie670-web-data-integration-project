"""The integrated schema of the project abstract (Table 3) and helpers shared by all sources.

One record per researcher and source: the twelve attributes of Table 3 plus `source` and
`source_id`, which identity resolution needs to trace a value back to its record.

    name                    string    display name, DBLP homonym number (" 0001") removed
    name_variants           list      other spellings, without the name itself, no duplicates
    orcid                   string    bare iD, e.g. "0000-0002-1825-0097"
    current_affiliation     string
    country                 string    ISO 3166-1 alpha-2, e.g. "DE"
    homepage                string
    paper_count             integer
    first_publication_year  integer
    last_publication_year   integer
    citation_count          integer
    h_index                 integer
    works                   list      of {"title", "doi", "year", "venue"}

null means the source has no value; for `works` it also means "not fetched" (OpenAlex exports).
Records are written as JSON Lines to data/unified/<name>.jsonl, next to schema.json (JSON Schema)
and <name>_profile.json (record count and fill rate per attribute).
"""

import json
import re
import unicodedata
from pathlib import Path

from wdi import DATA

UNIFIED = DATA / "unified"

ATTRIBUTES = ["name", "name_variants", "orcid", "current_affiliation", "country", "homepage", "paper_count",
              "first_publication_year", "last_publication_year", "citation_count", "h_index", "works"]
FIELDS = ["source", "source_id", *ATTRIBUTES]
INTS = ("paper_count", "first_publication_year", "last_publication_year", "citation_count", "h_index")

_str, _int = {"type": ["string", "null"]}, {"type": ["integer", "null"], "minimum": 0}
_year = {"type": ["integer", "null"]}
JSON_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Researcher (integrated schema)",
    "type": "object",
    "additionalProperties": False,
    "required": FIELDS,
    "properties": {
        "source": {"enum": ["dblp", "openalex", "orcid"]},
        "source_id": {"type": "string"},
        "name": {"type": "string"},
        "name_variants": {"type": "array", "items": {"type": "string"}},
        "orcid": {"type": ["string", "null"], "pattern": r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$"},
        "current_affiliation": _str,
        "country": {"type": ["string", "null"], "pattern": "^[A-Z]{2}$"},
        "homepage": _str,
        "paper_count": _int,
        "first_publication_year": _year,
        "last_publication_year": _year,
        "citation_count": _int,
        "h_index": _int,
        "works": {"type": ["array", "null"], "items": {
            "type": "object", "additionalProperties": False, "required": ["title", "doi", "year", "venue"],
            "properties": {"title": _str, "doi": _str, "year": _year, "venue": _str}}},
    },
}


def clean_name(name: str | None) -> str | None:
    """Collapse whitespace and drop DBLP's homonym number ("Wei Wang 0001" -> "Wei Wang")."""
    if not name:
        return None
    return re.sub(r"\s+\d{4}$", "", " ".join(name.split())) or None


def _fold(name: str) -> str:
    return unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()


def variants(name: str | None, names) -> list[str]:
    """Distinct cleaned names other than `name`, compared case- and accent-insensitively."""
    seen, out = {_fold(name)} if name else set(), []
    for n in map(clean_name, names):
        if n and _fold(n) not in seen:
            seen.add(_fold(n))
            out.append(n)
    return out


def bare_orcid(value: str | None) -> str | None:
    """Extract a bare ORCID iD for schema translation, dropping `0000-0000-0000*` placeholders.

    Example: `'https://orcid.org/0000-0002-1825-0097'` -> `'0000-0002-1825-0097'`.
    Intentionally distinct from `wdi.sources.orcid_records.extract_orcid_id` (case-insensitive API
    seed extraction that retains raw exported IDs) and `wdi.identity_resolution.blocking.checked_orcid`
    (which additionally enforces `orcid.org` URL hosts and the ISO 7064 checksum).
    """
    m = re.search(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", value or "")
    return m.group(1) if m and not m.group(1).startswith("0000-0000-0000") else None


def bare_doi(value: str | None) -> str | None:
    """'https://doi.org/10.1000/ABC' -> '10.1000/abc' (DOIs are case-insensitive)."""
    m = re.search(r"(10\.\d{4,9}/\S+)", value or "")
    return m.group(1).lower() if m else None


def record(source: str, source_id: str, **values) -> dict:
    unknown = set(values) - set(ATTRIBUTES)
    if unknown:
        raise KeyError(f"not in the integrated schema: {sorted(unknown)}")
    rec = {"source": source, "source_id": source_id, **{a: values.get(a) for a in ATTRIBUTES}}
    rec["name_variants"] = rec["name_variants"] or []
    return rec


def problems(rec: dict) -> list[str]:
    """Structural check against JSON_SCHEMA without a jsonschema dependency."""
    out = [f"missing {f}" for f in FIELDS if f not in rec] + [f"extra {k}" for k in rec if k not in FIELDS]
    out += [f"{f} not int" for f in INTS if rec.get(f) is not None and not isinstance(rec[f], int)]
    if not rec.get("name"):
        out.append("no name")
    if rec.get("orcid") and not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", rec["orcid"]):
        out.append("bad orcid")
    if rec.get("country") and not re.fullmatch("[A-Z]{2}", rec["country"]):
        out.append("bad country")
    return out


def read(path: Path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


class Writer:
    """Writes unified records as JSON Lines and the profile (fill rates) next to them."""

    def __init__(self, name: str, out_dir: Path = UNIFIED):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "schema.json").write_text(json.dumps(JSON_SCHEMA, indent=2) + "\n")
        self.name, self.dir, self.n, self.errors = name, out_dir, 0, {}
        self.filled = dict.fromkeys(ATTRIBUTES, 0)
        self.works = self.works_with_doi = 0
        self.path = out_dir / f"{name}.jsonl"
        self.f = open(self.path, "w", encoding="utf-8")

    def write(self, rec: dict) -> None:
        for p in problems(rec):
            self.errors[p] = self.errors.get(p, 0) + 1
        for a in ATTRIBUTES:
            self.filled[a] += rec[a] not in (None, "", [])
        if rec["works"]:
            self.works += len(rec["works"])
            self.works_with_doi += sum(w["doi"] is not None for w in rec["works"])
        self.f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.n += 1

    def close(self, **meta) -> dict:
        self.f.close()
        profile = {"name": self.name, "records": self.n, **meta,
                   "fill_rate_percent": {a: round(100 * c / self.n, 1) if self.n else 0 for a, c in self.filled.items()},
                   "works_total": self.works, "works_with_doi": self.works_with_doi,
                   "schema_problems": self.errors}
        (self.dir / f"{self.name}_profile.json").write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n")
        return profile


def print_profile(profile: dict) -> None:
    print(f"\n{profile['records']:,} records -> data/unified/{profile['name']}.jsonl")
    for a, v in profile["fill_rate_percent"].items():
        print(f"  {a:24s} {v:5.1f} %")
    if profile["works_total"]:
        print(f"  works: {profile['works_total']:,} ({profile['works_with_doi']:,} with DOI)")
    print("  schema problems:", profile["schema_problems"] or "none")
