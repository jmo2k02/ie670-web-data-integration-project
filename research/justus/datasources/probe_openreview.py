"""Probe the OpenReview API (v2) for profiles of AI researchers.

Without credentials it only records which endpoints guests can reach. With an
OpenReview account (OPENREVIEW_USERNAME / OPENREVIEW_PASSWORD in .env, see
.env.example) it also pulls the author profiles of ICLR 2024 submissions and
measures field completeness.
Writes results to output/openreview/.

    uv run probe_openreview.py
"""

import json
import os
import random
import time
from pathlib import Path

import openreview
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

BASE = "https://api2.openreview.net"
OUT = Path(__file__).parent / "output" / "openreview"
SEED_PROFILES = ["~Yoshua_Bengio1", "~Yann_LeCun1", "~Chelsea_Finn1", "~Percy_Liang1", "~Sergey_Levine1"]
GUEST_ENDPOINTS = {
    "profile_by_id": f"/profiles?id={SEED_PROFILES[0]}",
    "profile_search": "/profiles/search?term=bengio",
    "notes_iclr2024": "/notes?invitation=ICLR.cc/2024/Conference/-/Submission&limit=1",
    "groups_venues": "/groups?id=venues",
}


def probe_guest() -> dict:
    """Plain HTTP as a guest: status code, error name and rate-limit headers per endpoint."""
    report = {}
    for name, path in GUEST_ENDPOINTS.items():
        r = requests.get(f"{BASE}{path}", timeout=30)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        report[name] = {
            "status": r.status_code,
            "error": body.get("name"),
            "message": (body.get("message") or "")[:120],
            "ratelimit_policy": r.headers.get("ratelimit-policy"),
        }
        time.sleep(0.5)
    return report


def flatten_profile(p) -> dict:
    c = p.content
    names = c.get("names", [])
    preferred = next((n for n in names if n.get("preferred")), names[0] if names else {})
    history = c.get("history", [])
    current = next((h for h in history if not h.get("end")), history[0] if history else {})
    return {
        "id": p.id,
        "fullname": preferred.get("fullname"),
        "name_variants": len(names),
        "current_position": current.get("position"),
        "current_institution": (current.get("institution") or {}).get("name"),
        "institution_domain": (current.get("institution") or {}).get("domain"),
        "institution_country": (current.get("institution") or {}).get("country"),
        "history_entries": len(history),
        "expertise_keywords": [k for e in c.get("expertise", []) for k in e.get("keywords", [])],
        "relations": len(c.get("relations", [])),
        "homepage": c.get("homepage"),
        "gscholar": c.get("gscholar"),
        "dblp": c.get("dblp"),
        "orcid": c.get("orcid"),
        "semanticScholar": c.get("semanticScholar"),
        "linkedin": c.get("linkedin"),
        "wikipedia": c.get("wikipedia"),
        "gender": c.get("gender"),
        "yearOfBirth": c.get("yearOfBirth"),
        "emailDomains": c.get("emailsConfirmed") or c.get("emails"),
    }


def probe_authenticated(client: openreview.api.OpenReviewClient) -> dict:
    """Fetch ICLR 2024 submission authors' profiles and report field fill rates."""
    subs = client.get_all_notes(invitation="ICLR.cc/2024/Conference/-/Submission")
    author_ids = sorted({a for n in subs for a in n.content.get("authorids", {}).get("value", []) if a.startswith("~")})
    random.seed(42)
    sample = random.sample(author_ids, min(1000, len(author_ids))) + SEED_PROFILES
    profiles = [flatten_profile(p) for p in openreview.tools.get_profiles(client, sample)]
    (OUT / "profile_sample.json").write_text(json.dumps(profiles, indent=2, ensure_ascii=False))

    n = len(profiles)
    fill = {k: round(sum(v not in (None, "", [], 0) for v in (p[k] for p in profiles)) / n, 3)
            for k in profiles[0] if k != "id"}
    return {"iclr2024_submissions": len(subs), "distinct_tilde_author_ids": len(author_ids),
            "sample_size": n, "completeness": fill}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {"guest_access": probe_guest()}
    user, pw = os.environ.get("OPENREVIEW_USERNAME"), os.environ.get("OPENREVIEW_PASSWORD")
    if user and pw:
        client = openreview.api.OpenReviewClient(baseurl=BASE, username=user, password=pw)
        summary["authenticated"] = probe_authenticated(client)
    else:
        summary["authenticated"] = "skipped: set OPENREVIEW_USERNAME and OPENREVIEW_PASSWORD in .env"
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
