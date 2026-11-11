"""ORCID researcher export -> integrated schema.

The export is a JSON array with one object per researcher (name, name_variants, orcid, works, ...).
convert() checks that structure and fails with a clear error instead of writing an empty result. It skips
what cannot become a valid record and counts it in the profile ("skipped"):

    duplicate id   a second record with an ORCID iD already written (the export has identical duplicates)
    no orcid       no valid ORCID iD, so no stable source_id
    no name        neither a name nor a name variant
"""

import html
from collections import Counter
from decimal import Decimal
from pathlib import Path

import ijson

from wdi.schema import Writer, bare_doi, bare_orcid, record


class ExportError(ValueError):
    """The file is not an ORCID researcher export (wrong JSON structure, or no usable record)."""


def text(value):
    """Value -> clean text; None/empty -> None. HTML entities are decoded (some are encoded twice)."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        value = int(value) if value == int(value) else float(value)
    s = " ".join(html.unescape(html.unescape(str(value))).split())
    return s or None


def as_int(value):
    try:
        return int(Decimal(str(value))) if value is not None else None
    except Exception:
        return None


def to_unified(r: dict) -> dict:
    orcid = bare_orcid(r.get("orcid"))
    name = text(r.get("name"))
    variants = [v for v in (text(v) for v in r.get("name_variants") or [] if isinstance(v, str)) if v]
    if not name and variants:  # no name: the first variant stands in for it
        name, variants = variants[0], variants[1:]
    works = [{"title": text(w.get("title")), "doi": bare_doi(w.get("doi")),
              "year": as_int(w.get("publication_year") or w.get("year")),
              "venue": text(w.get("venue") or w.get("journal"))}
             for w in r.get("works") or [] if isinstance(w, dict)]
    return record("orcid", orcid, name=name, name_variants=variants,
                  orcid=orcid, current_affiliation=text(r.get("current_affiliation")),
                  country=text(r.get("country")), homepage=text(r.get("homepage")),
                  paper_count=as_int(r.get("paper_count")),
                  first_publication_year=as_int(r.get("first_publication_year")),
                  last_publication_year=as_int(r.get("last_publication_year")),
                  citation_count=as_int(r.get("citation_count")), h_index=as_int(r.get("h_index")),
                  works=works)


def researchers(path: Path):
    """The objects of the export, in order. Raises ExportError if the file is not a JSON array of objects
    with an "orcid" field."""
    with open(path, "rb") as f:
        head = f.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n")
        if not head.startswith(b"["):
            what = "a JSON object" if head.startswith(b"{") else "empty" if not head else "not a JSON array"
            raise ExportError(f"{path.name}: expected a JSON array of researcher objects, but the file is {what}.")
        f.seek(0)
        try:
            for i, r in enumerate(ijson.items(f, "item", use_float=True)):
                if not isinstance(r, dict):
                    raise ExportError(f"{path.name}: item {i} is a {type(r).__name__}, not a researcher object.")
                if "orcid" not in r:
                    raise ExportError(f"{path.name}: item {i} has no 'orcid' field (keys: {sorted(r)[:8]}); "
                                      f"is this an ORCID researcher export?")
                yield r
        except ijson.JSONError as e:
            raise ExportError(f"{path.name}: invalid JSON ({e}).") from e


def check_export(path: Path) -> dict:
    """Structure check of a whole export (for registration): its record counts; ExportError if unusable."""
    n, ids = 0, set()
    for r in researchers(path):
        n += 1
        if orcid := bare_orcid(r.get("orcid")):
            ids.add(orcid)
    if not ids:
        raise ExportError(f"{path.name}: {n} researcher objects but none with a valid ORCID iD.")
    return {"researchers": n, "distinct_orcids": len(ids)}


def registration_validation(paths: dict[str, Path], inputs: dict) -> dict:
    """register_dataset hook: reject a file that is not an ORCID researcher export before it becomes a version."""
    if "orcid.json" not in paths:
        raise ExportError("the ORCID export must be registered as the file 'orcid.json'.")
    return {"metrics": check_export(paths["orcid.json"])}


def convert(path: Path, name: str = "orcid", out_dir: Path | None = None) -> dict:
    out = Writer(name, **({"out_dir": out_dir} if out_dir else {}))
    read, seen, skipped = 0, set(), Counter()
    try:
        for r in researchers(path):
            read += 1
            rec = to_unified(r)
            if not rec["orcid"]:
                skipped["no orcid"] += 1
            elif rec["orcid"] in seen:
                skipped["duplicate id"] += 1
            elif not rec["name"]:
                skipped["no name"] += 1
            else:
                out.write(rec)
            if rec["orcid"]:
                seen.add(rec["orcid"])
    finally:
        profile = out.close(input=path.name, read=read, skipped=dict(skipped))
    if not profile["records"]:
        raise ExportError(f"{path.name}: {read} researcher objects read, none usable "
                          f"(skipped: {dict(skipped) or 'none'}).")
    return profile
