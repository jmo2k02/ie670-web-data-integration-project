"""Probe conference proceedings sites as a source of AI researchers.

Sites (static HTML, no key, no account):
  - PMLR (ICML):   https://proceedings.mlr.press/v202/ (ICML 2023), v235 (2024), v267 (2025)
                   GitHub Pages; one index page per volume, plus assets/bib/bibliography.bib
  - NeurIPS:       https://proceedings.neurips.cc/paper_files/paper/<year>  (papers.nips.cc mirrors it)
  - CVF (CVPR):    https://openaccess.thecvf.com/CVPR<year>?day=all

Each volume's index page lists every paper with its author names, so one request per volume gives
all authors. We also fetch a few paper pages per site to see which per-paper metadata exists
(citation_* meta tags; affiliations are NOT there, they are only inside the PDFs).

Entities are author *name strings* (the sites have no author IDs): we group by normalised name and
derive papers, coauthors, venues, years and paper counts per name.

Writes output/proceedings/summary.json and output/proceedings/author_sample.json
(~12 index pages, ~3-8 MB each, plus 9 paper pages and 1 bib file; runs in ~1-2 min).

    uv run probe_proceedings.py
"""

import html
import json
import random
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # nothing needed, kept for symmetry with the other probes

OUT = Path(__file__).parent / "output" / "proceedings"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
UA = {"User-Agent": "uni-mannheim-ie670-student-probe/0.1 (course project; https://www.uni-mannheim.de)"}

VOLUMES = [  # (venue, year, url, parser)
    ("ICML", 2023, "https://proceedings.mlr.press/v202/", "pmlr"),
    ("ICML", 2024, "https://proceedings.mlr.press/v235/", "pmlr"),
    ("ICML", 2025, "https://proceedings.mlr.press/v267/", "pmlr"),
    ("NeurIPS", 2023, "https://proceedings.neurips.cc/paper_files/paper/2023", "neurips"),
    ("NeurIPS", 2024, "https://proceedings.neurips.cc/paper_files/paper/2024", "neurips"),
    ("NeurIPS", 2025, "https://proceedings.neurips.cc/paper_files/paper/2025", "neurips"),
    ("CVPR", 2023, "https://openaccess.thecvf.com/CVPR2023?day=all", "cvf"),
    ("CVPR", 2024, "https://openaccess.thecvf.com/CVPR2024?day=all", "cvf"),
    ("CVPR", 2025, "https://openaccess.thecvf.com/CVPR2025?day=all", "cvf"),
]
EXTRA = {
    "pmlr_robots": "https://proceedings.mlr.press/robots.txt",
    "neurips_robots": "https://proceedings.neurips.cc/robots.txt",
    "papers_nips_cc": "https://papers.nips.cc/",
    "cvf_robots": "https://openaccess.thecvf.com/robots.txt",
    "pmlr_bib_v202": "https://proceedings.mlr.press/v202/assets/bib/bibliography.bib",
}

status_log: dict = {}


def get(key: str, url: str) -> str | None:
    t = time.time()
    try:
        r = requests.get(url, headers=UA, timeout=180)
    except requests.RequestException as e:
        status_log[key] = {"url": url, "error": str(e)}
        return None
    status_log[key] = {
        "url": url, "status": r.status_code, "bytes": len(r.content), "seconds": round(time.time() - t, 1),
        "server": r.headers.get("server"), "cache_control": r.headers.get("cache-control"),
        "rate_limit_headers": {k: v for k, v in r.headers.items() if "ratelimit" in k.lower() or k.lower() == "retry-after"},
    }
    time.sleep(2)
    return r.text if r.status_code == 200 else None


def clean(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ").split())


def parse_index(kind: str, page: str) -> list[dict]:
    """Return [{title, url, authors[]}] from a volume index page."""
    papers = []
    if kind == "pmlr":
        for m in re.finditer(r'<div class="paper">\s*<p class="title">(.*?)</p>.*?<span class="authors">(.*?)</span>'
                             r'.*?<a href="([^"]+)">abs</a>(.*?)</div>', page, re.S):
            ore = re.search(r'href="(https://openreview\.net/forum\?id=[^"]+)"', m.group(4))
            papers.append({"title": clean(m.group(1)), "url": m.group(3),
                           "authors": [clean(a) for a in re.split(r",\s*(?:&nbsp;)?", m.group(2)) if clean(a)],
                           "openreview": ore.group(1) if ore else None})
    elif kind == "neurips":
        for m in re.finditer(r'<li class="[^"]*"[^>]*>\s*<div class="paper-content">\s*<a title="paper title" '
                             r'href="([^"]+)">(.*?)</a>\s*<span class="paper-authors">(.*?)</span>', page, re.S):
            track = re.search(r"-(Conference|Datasets_and_Benchmarks[^.]*)\.html", m.group(1))
            papers.append({"title": clean(m.group(2)), "url": "https://proceedings.neurips.cc" + m.group(1),
                           "authors": [a.strip() for a in clean(m.group(3)).split(",") if a.strip()],
                           "track": track.group(1) if track else None})
        if not papers:  # older layout: <li><a href=...>title</a> <i>authors</i></li>
            for m in re.finditer(r'<li[^>]*><a[^>]+href="(/paper_files/[^"]+)"[^>]*>(.*?)</a>.*?<i>(.*?)</i>', page, re.S):
                papers.append({"title": clean(m.group(2)), "url": "https://proceedings.neurips.cc" + m.group(1),
                               "authors": [a.strip() for a in clean(m.group(3)).split(",") if a.strip()]})
    elif kind == "cvf":
        for m in re.finditer(r'<dt class="ptitle"><br><a href="([^"]+)">(.*?)</a></dt>\s*<dd>(.*?)</dd>', page, re.S):
            authors = re.findall(r'name="query_author" value="([^"]+)"', m.group(3))
            papers.append({"title": clean(m.group(2)), "url": "https://openaccess.thecvf.com" + m.group(1),
                           "authors": [html.unescape(a).strip() for a in authors]})
    return papers


def paper_meta(url: str, key: str) -> dict:
    page = get(key, url) or ""
    tags = Counter(re.findall(r'<meta name="(citation_[a-z_]+)"', page))
    return {"url": url, "citation_meta_tags": dict(tags),
            "has_affiliation_meta": "citation_author_institution" in tags or "affiliation" in page.lower(),
            "has_email": bool(re.search(r"[\w.+-]+@[A-Za-z-]+(?:\.[A-Za-z-]+)*\.[A-Za-z]{2,}\b", re.sub(r"<script.*?</script>", "", page, flags=re.S)))}


def norm_name(name: str) -> str:
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", name.lower().replace("-", " "))).strip()


def first_last(name: str) -> str:
    t = norm_name(name).split()
    return f"{t[0]} {t[-1]}" if len(t) >= 2 else " ".join(t)


def filled(v) -> bool:
    return v not in (None, "", [], {})


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()
    for k, u in EXTRA.items():
        txt = get(k, u)
        if k == "pmlr_bib_v202" and txt:
            status_log[k]["entries"] = txt.count("@InProceedings")
            status_log[k]["fields"] = sorted(set(re.findall(r"^\s*([a-z]+)\s*=", txt, re.M)))

    per_volume, all_papers = {}, []
    for venue, year, url, kind in VOLUMES:
        page = get(f"{venue}{year}", url)
        papers = parse_index(kind, page) if page else []
        for p in papers:
            p["venue"], p["year"], p["site"] = venue, year, kind
        all_papers += papers
        per_volume[f"{venue} {year}"] = {
            "status": status_log[f"{venue}{year}"].get("status"), "papers": len(papers),
            "author_slots": sum(len(p["authors"]) for p in papers),
            "distinct_author_names": len({a for p in papers for a in p["authors"]}),
            "papers_without_authors": sum(not p["authors"] for p in papers),
            "papers_with_openreview_link": sum(bool(p.get("openreview")) for p in papers) if kind == "pmlr" else None,
        }

    # per-paper metadata check: 3 papers per site
    paper_checks = []
    for kind in ("pmlr", "neurips", "cvf"):
        cands = [p for p in all_papers if p["site"] == kind]
        for i, p in enumerate(random.sample(cands, min(3, len(cands)))):
            paper_checks.append(paper_meta(p["url"], f"paper_{kind}_{i}"))

    # author entities keyed by normalised name
    authors: dict[str, dict] = defaultdict(lambda: {"name_variants": set(), "papers": [], "coauthors": set(),
                                                    "venues": Counter(), "years": set(), "openreview_forums": []})
    for p in all_papers:
        for a in p["authors"]:
            e = authors[norm_name(a)]
            e["name_variants"].add(a)
            e["papers"].append(p["title"])
            e["coauthors"].update(x for x in p["authors"] if x != a)
            e["venues"][p["venue"]] += 1
            e["years"].add(p["year"])
            if p.get("openreview"):
                e["openreview_forums"].append(p["openreview"])
    authors.pop("", None)
    entities = []
    for key, e in authors.items():
        variants = sorted(e["name_variants"])
        name = Counter(variants).most_common(1)[0][0]
        toks = name.split()
        entities.append({
            "name": name, "name_variants": variants if len(variants) > 1 else [],
            "given_name": " ".join(toks[:-1]) if len(toks) > 1 else None,  # naive split, see notes
            "family_name": toks[-1] if toks else None,
            "paper_count": len(e["papers"]), "papers": e["papers"], "coauthors": sorted(e["coauthors"]),
            "venues": dict(e["venues"]), "first_year": min(e["years"]), "last_year": max(e["years"]),
            "openreview_forums": e["openreview_forums"], "_key": key,
        })

    counts = {
        "distinct_normalised_names": len(entities),
        "with_2plus_papers": sum(e["paper_count"] >= 2 for e in entities),
        "with_3plus_papers": sum(e["paper_count"] >= 3 for e in entities),
        "in_2plus_venues": sum(len(e["venues"]) >= 2 for e in entities),
        "single_token_names": sum(len(e["name"].split()) == 1 for e in entities),
        "abbreviated_first_name": sum(bool(re.match(r"^[A-Z]\.", e["name"])) for e in entities),
        "names_with_multiple_spellings": sum(bool(e["name_variants"]) for e in entities),
        "first_last_collisions": len(entities) - len({first_last(e["name"]) for e in entities}),
    }
    sample = random.sample(entities, min(1000, len(entities)))
    keys = ["name", "name_variants", "given_name", "family_name", "paper_count", "papers", "coauthors", "venues",
            "first_year", "last_year", "openreview_forums"]
    fill = {k: round(sum(filled(e.get(k)) for e in sample) / len(sample), 3) for k in keys}

    # overlap with S2 venue sample (no shared IDs: normalised-name matching only)
    s2 = json.loads(S2_SAMPLE.read_text())
    keyset = {e["_key"] for e in entities}
    fl_set = {first_last(e["name"]) for e in entities}
    m_exact = sum(norm_name(a["name"]) in keyset for a in s2)
    m_fl = sum(first_last(a["name"]) in fl_set for a in s2)
    m_abbrev = sum(bool(re.match(r"^[A-Z]\.", a["name"])) for a in s2)

    for e in sample:
        e.pop("_key")
        e["papers"], e["coauthors"] = e["papers"][:10], e["coauthors"][:20]
    (OUT / "author_sample.json").write_text(json.dumps(sample[:300], indent=2, ensure_ascii=False))
    summary = {
        "requests": status_log,
        "per_volume": per_volume,
        "papers_total": len(all_papers),
        "entity_counts": counts,
        "paper_meta_checks": paper_checks,
        "sample_size": len(sample),
        "fill_rates_sample": fill,
        "overlap_with_s2_venue_sample": {
            "method": "normalised full name (accents/punctuation stripped, lowercase); and first+last token",
            "s2_sample_size": len(s2), "normalised_name_match": m_exact, "first_last_match": m_fl,
            "s2_abbreviated_first_names": m_abbrev,
        },
        "runtime_seconds": round(time.time() - t0),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in summary.items() if k != "requests"}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
