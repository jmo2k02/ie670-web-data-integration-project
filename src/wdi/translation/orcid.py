"""ORCID researcher export -> integrated schema."""

import html
from decimal import Decimal

import ijson

from wdi.core.schema import Writer, bare_doi, bare_orcid, record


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
    variants = [v for v in (text(v) for v in r.get("name_variants") or [] if isinstance(v, str)) if v]
    works = [{"title": text(w.get("title")), "doi": bare_doi(w.get("doi")),
              "year": as_int(w.get("publication_year") or w.get("year")),
              "venue": text(w.get("venue") or w.get("journal"))}
             for w in r.get("works") or [] if isinstance(w, dict)]
    return record("orcid", orcid or text(r.get("name")), name=text(r.get("name")), name_variants=variants,
                  orcid=orcid, current_affiliation=text(r.get("current_affiliation")),
                  country=text(r.get("country")), homepage=text(r.get("homepage")),
                  paper_count=as_int(r.get("paper_count")),
                  first_publication_year=as_int(r.get("first_publication_year")),
                  last_publication_year=as_int(r.get("last_publication_year")),
                  citation_count=as_int(r.get("citation_count")), h_index=as_int(r.get("h_index")),
                  works=works)


def convert(path, name="orcid", out_dir=None) -> dict:
    out = Writer(name, **({"out_dir": out_dir} if out_dir else {}))
    read = 0
    with open(path, "rb") as f:
        for r in ijson.items(f, "item"):
            out.write(to_unified(r))
            read += 1
    return out.close(input=path.name, read=read)
