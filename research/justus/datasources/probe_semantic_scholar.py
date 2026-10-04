"""Probe the Semantic Scholar Graph API for records on AI researchers.

Runs without an API key (shared anonymous rate-limit pool). Set S2_API_KEY in .env
(see .env.example) to use a key.
Writes raw samples and a summary to output/semantic_scholar/.

    uv run probe_semantic_scholar.py
"""

import json
import os
import random
import time
from collections import Counter
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

BASE = "https://api.semanticscholar.org/graph/v1"
OUT = Path(__file__).parent / "output" / "semantic_scholar"
HEADERS = {"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else {}
AUTHOR_FIELDS = "name,affiliations,homepage,url,externalIds,paperCount,citationCount,hIndex"

SEED_RESEARCHERS = [
    "Yoshua Bengio", "Geoffrey Hinton", "Yann LeCun", "Fei-Fei Li", "Andrew Ng",
    "Ian Goodfellow", "Demis Hassabis", "Jürgen Schmidhuber", "Daphne Koller", "Michael I. Jordan",
    "Christopher D. Manning", "Pieter Abbeel", "Sergey Levine", "Chelsea Finn", "Percy Liang",
    "Kaiming He", "Ilya Sutskever", "Oriol Vinyals", "Bernhard Schölkopf", "Max Welling",
    "Zoubin Ghahramani", "Raia Hadsell", "Hugo Larochelle", "Samy Bengio", "Doina Precup",
]
VENUES = [("NeurIPS", 2023), ("ICLR", 2024), ("ICML", 2023)]

status_log: Counter = Counter()


def call(method: str, path: str, **kwargs) -> dict:
    """Request with exponential backoff on 429/5xx; every status code is counted."""
    for attempt in range(8):
        r = requests.request(method, f"{BASE}{path}", headers=HEADERS, timeout=60, **kwargs)
        status_log[r.status_code] += 1
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(min(2**attempt, 60))
            continue
        r.raise_for_status()
    raise RuntimeError(f"giving up on {path} after repeated {r.status_code}")


def probe_seed_lookup() -> list[dict]:
    """Search each seed name: how many author records does the name map to?"""
    rows = []
    for name in SEED_RESEARCHERS:
        res = call("GET", "/author/search", params={"query": name, "fields": AUTHOR_FIELDS, "limit": 100})
        cands = res.get("data", [])
        top = max(cands, key=lambda a: a.get("paperCount") or 0) if cands else None
        rows.append({
            "query": name,
            "candidates": res.get("total", 0),
            "candidates_with_10plus_papers": sum((a.get("paperCount") or 0) >= 10 for a in cands),
            "top": top,
        })
        time.sleep(1.1)
    return rows


def probe_venue_authors(per_venue: int = 1000) -> tuple[dict, set[str]]:
    """Collect author ids from papers at top ML venues; report total paper counts per venue."""
    totals, author_ids = {}, set()
    for venue, year in VENUES:
        res = call("GET", "/paper/search/bulk",
                   params={"venue": venue, "year": str(year), "fields": "title,authors,venue,year"})
        totals[f"{venue} {year}"] = res.get("total")
        for p in res.get("data", [])[:per_venue]:
            author_ids.update(a["authorId"] for a in p.get("authors", []) if a.get("authorId"))
        time.sleep(1.1)
    return totals, author_ids


def fetch_authors(ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), 500):
        out += [a for a in call("POST", "/author/batch", params={"fields": AUTHOR_FIELDS},
                                json={"ids": ids[i:i + 500]}) if a]
        time.sleep(1.1)
    return out


def completeness(authors: list[dict]) -> dict:
    def filled(v):
        return v not in (None, "", [], {})

    n = len(authors)
    fields = ["name", "affiliations", "homepage", "paperCount", "citationCount", "hIndex"]
    report = {f: round(sum(filled(a.get(f)) for a in authors) / n, 3) for f in fields}
    for ext in ("DBLP", "ORCID"):
        report[f"externalIds.{ext}"] = round(sum(filled((a.get("externalIds") or {}).get(ext)) for a in authors) / n, 3)
    return report


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()

    seeds = probe_seed_lookup()
    (OUT / "seed_lookup.json").write_text(json.dumps(seeds, indent=2, ensure_ascii=False))

    totals, ids = probe_venue_authors()
    sample_ids = random.sample(sorted(ids), min(1000, len(ids)))
    authors = fetch_authors(sample_ids)
    (OUT / "venue_author_sample.json").write_text(json.dumps(authors, indent=2, ensure_ascii=False))

    seed_top = [s["top"] for s in seeds if s["top"]]
    summary = {
        "api_key_used": bool(HEADERS),
        "seed_lookup": [{k: s[k] for k in ("query", "candidates", "candidates_with_10plus_papers")}
                        | {"top_name": (s["top"] or {}).get("name"), "top_paperCount": (s["top"] or {}).get("paperCount")}
                        for s in seeds],
        "seed_top_completeness": completeness(seed_top),
        "venue_paper_totals": totals,
        "distinct_author_ids_from_venue_papers": len(ids),
        "venue_sample_size": len(authors),
        "venue_sample_completeness": completeness(authors),
        "venue_sample_paperCount_distribution": {
            "1": sum((a.get("paperCount") or 0) <= 1 for a in authors),
            "2-9": sum(2 <= (a.get("paperCount") or 0) < 10 for a in authors),
            "10+": sum((a.get("paperCount") or 0) >= 10 for a in authors),
        },
        "http_status_counts": dict(status_log),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
