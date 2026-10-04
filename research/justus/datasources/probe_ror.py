"""Probe ROR (Research Organization Registry) as an auxiliary source for normalising affiliations.

ROR holds institutions, not people. This probe checks whether ROR can turn the free-text
affiliations of our person sources into stable organisation IDs (plus country, city, type,
Wikidata/GRID/ISNI IDs), so that affiliation and country can be compared and fused.

  1. REST API (api.ror.org/v2, no key): total count, counts per type, response headers.
  2. Data dump (latest Zenodo record of the "ror-data" community, ~40 MB zip, CC0):
     downloaded to a temp dir, parsed for the fill rate of every field, then deleted.
  3. Affiliation matching: the S2 venue sample affiliations, the AI 2000 org names and 150 raw
     OAG person org strings (from output/aminer/*, written by probe_aminer.py, if present) are
     sent to the `affiliation` endpoint; we count confident ("chosen") matches. Unmatched strings
     get a second try with the `query` endpoint, accepted only on an exact name/alias/acronym hit.

Writes output/ror/summary.json and small raw samples.

    uv run probe_ror.py
"""

import io
import json
import os
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

API = "https://api.ror.org/v2/organizations"
ZENODO = "https://zenodo.org/api/records"
OUT = Path(__file__).parent / "output" / "ror"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
OAG_SAMPLE = Path(__file__).parent / "output" / "aminer" / "oag_v3_3_person_sample.json"
AI2000_SAMPLE = Path(__file__).parent / "output" / "aminer" / "ai2000_sample.json"
# ROR client IDs are optional (registration paused as of 2026-10); sent if present.
HEADERS = {"Client-Id": os.environ["ROR_CLIENT_ID"]} if os.environ.get("ROR_CLIENT_ID") else {}

status_log: Counter = Counter()
SESSION = requests.Session()
SESSION.mount("https://", requests.adapters.HTTPAdapter(
    max_retries=requests.adapters.Retry(total=5, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))))


def call(params: dict | None = None) -> requests.Response:
    r = SESSION.get(API, params=params, headers=HEADERS, timeout=60)
    status_log[r.status_code] += 1
    r.raise_for_status()
    time.sleep(0.25)  # far below the documented 2000 requests / 5 min
    return r


def probe_api() -> dict:
    r = call()
    d = r.json()
    rate_headers = {k: v for k, v in r.headers.items() if "rate" in k.lower() or "limit" in k.lower()}
    return {
        "total_records": d["number_of_results"],
        "meta_types": d["meta"].get("types"),
        "meta_statuses": d["meta"].get("statuses"),
        "top_countries": d["meta"].get("countries", [])[:10],
        "rate_limit_headers": rate_headers or "none returned",
        "client_id_used": bool(HEADERS),
    }


def org_fields(o: dict) -> dict:
    """Flatten one ROR v2 record into canonical-ish fields."""
    names = o.get("names", [])
    ext = {e["type"]: e for e in o.get("external_ids", [])}
    links = {l["type"]: l["value"] for l in o.get("links", [])}
    loc = (o.get("locations") or [{}])[0].get("geonames_details", {})
    return {
        "id": o.get("id"),
        "name (ror_display)": next((n["value"] for n in names if "ror_display" in n["types"]), None),
        "aliases": [n["value"] for n in names if "alias" in n["types"]],
        "acronyms": [n["value"] for n in names if "acronym" in n["types"]],
        "labels (other languages)": [n["value"] for n in names if "label" in n["types"] and "ror_display" not in n["types"]],
        "types": o.get("types"),
        "status": o.get("status"),
        "established": o.get("established"),
        "country_code": loc.get("country_code"),
        "city": loc.get("name"),
        "lat/lng": loc.get("lat"),
        "website": links.get("website"),
        "wikipedia": links.get("wikipedia"),
        "domains": o.get("domains"),
        "external_ids.wikidata": (ext.get("wikidata") or {}).get("all"),
        "external_ids.grid": (ext.get("grid") or {}).get("all"),
        "external_ids.isni": (ext.get("isni") or {}).get("all"),
        "external_ids.fundref": (ext.get("fundref") or {}).get("all"),
        "relationships": o.get("relationships"),
    }


def filled(v) -> bool:
    return v not in (None, "", [], {})


def probe_dump() -> tuple[dict, list[dict]]:
    rec = SESSION.get(ZENODO, params={"communities": "ror-data", "sort": "mostrecent", "size": 1}, timeout=60)
    status_log[rec.status_code] += 1
    hit = rec.json()["hits"]["hits"][0]
    f = next(f for f in hit["files"] if f["key"].endswith(".zip"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f["key"]
        with SESSION.get(f["links"]["self"], stream=True, timeout=300) as r:
            status_log[r.status_code] += 1
            r.raise_for_status()
            with open(path, "wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    fh.write(chunk)
        z = zipfile.ZipFile(path)
        member = next(n for n in z.namelist() if n.endswith(".json") and "schema_v2" not in n)
        orgs = json.loads(z.read(member))
    flat = [org_fields(o) for o in orgs]
    edu = [x for x in flat if "education" in (x["types"] or []) and x["status"] == "active"]

    def fill(rows):
        return {k: round(sum(filled(r[k]) for r in rows) / len(rows), 3) for k in rows[0]}

    return {
        "zenodo_record": hit["metadata"]["title"],
        "published": hit["metadata"].get("publication_date"),
        "license": hit["metadata"].get("license"),
        "file": f["key"], "file_bytes": f["size"], "json_member": member,
        "records": len(flat),
        "status_counts": Counter(x["status"] for x in flat),
        "fill_rate_all": fill(flat),
        "active_education_records": len(edu),
        "fill_rate_active_education": fill(edu),
    }, edu[:200]


def match_affiliations(strings: list[str]) -> tuple[dict, list[dict]]:
    rows = []
    for s in strings:
        items = call({"affiliation": s}).json().get("items", [])
        chosen = next((i for i in items if i.get("chosen")), None)
        top = items[0] if items else None
        fallback = None
        if not chosen:  # e.g. "MIT", "EPFL": exact name/alias/acronym hit via the query endpoint
            q = call({"query": s}).json().get("items", [])
            if q and s.strip().lower() in {n["value"].lower() for n in q[0].get("names", [])}:
                fallback = {"id": q[0]["id"], "name": org_fields(q[0])["name (ror_display)"]}
        rows.append({
            "query_fallback_exact_name": fallback,
            "input": s,
            "chosen": chosen and {"id": chosen["organization"]["id"],
                                  "name": org_fields(chosen["organization"])["name (ror_display)"],
                                  "score": chosen["score"], "matching_type": chosen["matching_type"]},
            "top_candidate": top and {"name": org_fields(top["organization"])["name (ror_display)"],
                                      "score": top["score"]},
        })
    n = len(rows)
    return {"inputs": n, "chosen_match": sum(bool(r["chosen"]) for r in rows),
            "chosen_rate": round(sum(bool(r["chosen"]) for r in rows) / n, 3) if n else None,
            "chosen_or_exact_name_fallback": sum(bool(r["chosen"] or r["query_fallback_exact_name"]) for r in rows),
            "any_candidate": sum(bool(r["top_candidate"]) for r in rows)}, rows


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    api = probe_api()
    dump, dump_sample = probe_dump()
    print("dump parsed", flush=True)

    s2 = json.loads(S2_SAMPLE.read_text())
    s2_affs = sorted({aff for a in s2 for aff in (a.get("affiliations") or [])})
    s2_stats, s2_rows = match_affiliations(s2_affs)
    s2_stats["s2_authors_with_affiliation"] = sum(bool(a.get("affiliations")) for a in s2)

    ai2k_stats, ai2k_rows = None, []
    if AI2000_SAMPLE.exists():
        orgs = sorted({d["org"]["en"] for d in json.loads(AI2000_SAMPLE.read_text()) if d["org"].get("en")})
        ai2k_stats, ai2k_rows = match_affiliations(orgs)

    oag_stats, oag_rows = None, []
    if OAG_SAMPLE.exists():  # raw, messy AMiner/OAG affiliation strings (first 150 non-empty, distinct)
        orgs = list(dict.fromkeys(p["org"] for p in json.loads(OAG_SAMPLE.read_text()) if p.get("org")))[:150]
        oag_stats, oag_rows = match_affiliations(orgs)

    (OUT / "dump_active_education_sample.json").write_text(json.dumps(dump_sample, indent=1, ensure_ascii=False))
    (OUT / "affiliation_matches.json").write_text(json.dumps({"s2": s2_rows, "ai2000": ai2k_rows, "oag": oag_rows}, indent=1, ensure_ascii=False))
    summary = {
        "date": time.strftime("%Y-%m-%d"),
        "api": api,
        "dump": dump,
        "affiliation_matching_s2_sample": s2_stats,
        "affiliation_matching_ai2000_orgs": ai2k_stats,
        "affiliation_matching_oag_person_orgs": oag_stats,
        "http_status_counts": dict(status_log),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=dict))
    print(json.dumps(summary, indent=2, ensure_ascii=False, default=dict))


if __name__ == "__main__":
    main()
