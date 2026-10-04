"""Probe the GitHub REST API (api.github.com) as a source of AI researcher profiles.

Runs without a token (unauthenticated: 60 core requests/hour per IP, 10 search
requests/minute). Set GITHUB_TOKEN in .env to use a personal token (5,000 req/h);
the probe works without one and spends at most ~50 core requests.

What it does
  1. User search (`/search/users`, search quota) with AI keywords in the bio:
     total_count per query = rough size of the AI population on GitHub.
  2. Fetches full profiles (`/users/{login}`, core quota) of a random sample of the
     bio-search hits and measures the fill rate of every profile field.
  3. Overlap with the Semantic Scholar venue sample
     (output/semantic_scholar/venue_author_sample.json):
       a) ID route: S2 homepages that point to github.com / *.github.io
       b) name route: `fullname:"<name>"` user search for a random subset of S2
          names; unique hits are fetched and checked for AI keywords in the bio.

Writes output/github/summary.json, output/github/profile_sample.json and
output/github/s2_name_lookup.json.

    uv run probe_github.py
"""

import json
import os
import random
import re
import time
from collections import Counter
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

API = "https://api.github.com"
OUT = Path(__file__).parent / "output" / "github"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
           "User-Agent": "ie670-wdi-student-probe"}
if os.environ.get("GITHUB_TOKEN"):
    HEADERS["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"

BIO_QUERIES = [
    '"machine learning" in:bio type:user',
    '"deep learning" in:bio type:user',
    '"artificial intelligence" in:bio type:user',
    '"NLP" in:bio type:user',
    '"computer vision" in:bio type:user',
    '"reinforcement learning" in:bio type:user',
    '"research scientist" in:bio type:user',
    '"PhD student" "machine learning" in:bio type:user',
    '"professor" "machine learning" in:bio type:user',
]
SAMPLE_QUERIES = BIO_QUERIES[6:]  # researcher-ish queries; their hits form the profile sample
AI_WORDS = re.compile(r"machine learning|deep learning|\bML\b|\bAI\b|artificial intelligence|NLP|"
                      r"language model|computer vision|reinforcement|neural|robot|research|PhD|professor|"
                      r"universit|institute|lab\b", re.I)
PROFILE_FIELDS = ["login", "id", "name", "company", "blog", "location", "email", "bio",
                  "twitter_username", "hireable", "public_repos", "public_gists", "followers",
                  "following", "created_at", "updated_at"]
CORE_RESERVE = 3

status_log: Counter = Counter()
rate_seen: dict = {}


def get(path: str, params: dict | None = None) -> requests.Response:
    """GET with a wait on search rate limits; records status codes and the last rate headers."""
    for _ in range(4):
        r = requests.get(f"{API}{path}", params=params, headers=HEADERS, timeout=30)
        status_log[r.status_code] += 1
        res = r.headers.get("x-ratelimit-resource")
        if res:
            rate_seen[res] = {k: r.headers.get(f"x-ratelimit-{k}") for k in ("limit", "remaining", "reset")}
        if r.status_code in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
            wait = int(r.headers.get("x-ratelimit-reset", time.time() + 60)) - time.time() + 2
            if res == "search" and wait < 90:
                time.sleep(max(wait, 1))
                continue
        return r
    return r


def core_left() -> int:
    r = requests.get(f"{API}/rate_limit", headers=HEADERS, timeout=30)  # does not count against quota
    return r.json()["resources"]["core"]["remaining"]


def search(q: str, per_page: int = 100) -> dict:
    r = get("/search/users", {"q": q, "per_page": per_page})
    time.sleep(6.5)  # 10 search requests per minute unauthenticated
    if r.status_code != 200:
        return {"error": r.status_code, "message": r.text[:200]}
    return r.json()


def norm(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]+", " ", s).strip()


def fill_rates(profiles: list[dict]) -> dict:
    """Share of profiles with a value; counts (int) count as filled when present, hireable only when true."""
    n = len(profiles) or 1
    return {f: round(sum(p.get(f) not in (None, "", False) for p in profiles) / n, 3) for f in PROFILE_FIELDS}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()

    # 1. population size per bio query
    totals, logins = {}, set()
    for q in BIO_QUERIES:
        res = search(q)
        totals[q] = res.get("total_count", res)
        if q in SAMPLE_QUERIES:
            logins.update(i["login"] for i in res.get("items", []) if i.get("type") == "User")

    # 3a. ID route via S2 homepages
    s2 = json.loads(S2_SAMPLE.read_text())
    gh_home = [a for a in s2 if a.get("homepage") and re.search(r"github\.(com|io)", a["homepage"], re.I)]

    # 3b. name route: fullname search for S2 names with a full (non-abbreviated) first name
    full_named = [a for a in s2 if not re.match(r"^[A-Z]\.", a["name"]) and len(a["name"].split()) >= 2]
    lookup_n = 40
    lookup = []
    for a in random.sample(full_named, lookup_n):
        res = search(f'fullname:"{a["name"]}" type:user', per_page=5)
        lookup.append({"s2_id": a["authorId"], "name": a["name"], "hits": res.get("total_count"),
                       "logins": [i["login"] for i in res.get("items", [])]})

    # 2. profiles of bio-search hits (sample) + unique name-lookup hits (verification)
    budget = core_left() - CORE_RESERVE
    unique_hits = [x for x in lookup if x["hits"] == 1]
    verify_n = min(len(unique_hits), max(0, budget // 3))
    sample_logins = random.sample(sorted(logins), min(len(logins), max(0, budget - verify_n)))
    profiles = []
    for login in sample_logins:
        r = get(f"/users/{login}")
        if r.status_code == 200:
            profiles.append({k: r.json().get(k) for k in PROFILE_FIELDS})
    for x in unique_hits[:verify_n]:
        r = get(f"/users/{x['logins'][0]}")
        if r.status_code == 200:
            p = r.json()
            x["profile"] = {k: p.get(k) for k in ("name", "company", "blog", "location", "bio")}
            x["ai_or_research_words_in_profile"] = bool(AI_WORDS.search(" ".join(str(v) for v in x["profile"].values() if v)))
            x["name_equal"] = norm(p.get("name") or "") == norm(x["name"])

    (OUT / "profile_sample.json").write_text(json.dumps(profiles, indent=2, ensure_ascii=False))
    (OUT / "s2_name_lookup.json").write_text(json.dumps(lookup, indent=2, ensure_ascii=False))

    verified = [x for x in lookup if "profile" in x]
    summary = {
        "token_used": "Authorization" in HEADERS,
        "bio_search_total_count": totals,
        "profile_sample_source": f"random logins from the first 100 hits of {SAMPLE_QUERIES}",
        "profile_sample_size": len(profiles),
        "profile_fill_rates": fill_rates(profiles),
        "profile_sample_ai_words_in_bio_or_company": round(
            sum(bool(AI_WORDS.search(f"{p.get('bio') or ''} {p.get('company') or ''}")) for p in profiles) / (len(profiles) or 1), 3),
        "profile_sample_blog_kinds": Counter(
            "none" if not p.get("blog") else "github.io" if "github.io" in p["blog"] else
            "twitter/x" if re.search(r"twitter|x\.com", p["blog"]) else "scholar" if "scholar.google" in p["blog"] else
            "linkedin" if "linkedin" in p["blog"] else "other" for p in profiles),
        "overlap_s2": {
            "s2_sample_size": len(s2),
            "s2_homepage_on_github": len(gh_home),
            "s2_homepage_on_github_examples": [a["homepage"] for a in gh_home[:10]],
            "name_lookup_size": lookup_n,
            "name_lookup_hits_distribution": {
                "0": sum(x["hits"] == 0 for x in lookup), "1": sum(x["hits"] == 1 for x in lookup),
                "2-5": sum(1 < (x["hits"] or 0) <= 5 for x in lookup), ">5": sum((x["hits"] or 0) > 5 for x in lookup),
                "error": sum(x["hits"] is None for x in lookup)},
            "unique_hits_verified": len(verified),
            "unique_hits_with_ai_or_research_words": sum(x["ai_or_research_words_in_profile"] for x in verified),
        },
        "http_status_counts": dict(status_log),
        "rate_limit_headers_last_seen": rate_seen,
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
