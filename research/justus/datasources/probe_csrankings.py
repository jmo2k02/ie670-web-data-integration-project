"""Probe CSRankings (github.com/emeryberger/CSrankings) as a source of AI researchers.

CSRankings is a set of static CSV files in a public GitHub repo (branch gh-pages).
No key or account is needed; the files are fetched from raw.githubusercontent.com.
Licence: CC BY-NC-ND 4.0 (see README.md in the repo).

Files used:
  csrankings.csv             faculty: name (= DBLP name), affiliation, homepage, scholarid, orcid
  generated-author-info.csv  per author/dept/venue/year publication counts (venue = CSRankings "area")
  institutions.csv           institution -> region, country code
  dblp-aliases.csv           alias -> DBLP name
  acm-fellows.csv, turing.csv award lists keyed by name

AI researchers = faculty with publications in the CSRankings "AI" venues
(aaai, ijcai, cvpr, eccv, iccv, icml, iclr, kdd, nips, acl, emnlp, naacl; optionally sigir, www).

Writes output/csrankings/summary.json and output/csrankings/ai_faculty_sample.json.

    uv run probe_csrankings.py
"""

import csv
import io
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

RAW = "https://raw.githubusercontent.com/emeryberger/CSrankings/gh-pages"
OUT = Path(__file__).parent / "output" / "csrankings"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"

# Venue -> CSRankings area, copied from csrankings.js (areaMap / aiAreas)
AI_VENUES = {
    "aaai": "ai", "ijcai": "ai",
    "cvpr": "vision", "eccv": "vision", "iccv": "vision",
    "icml": "mlmining", "iclr": "mlmining", "kdd": "mlmining", "nips": "mlmining",
    "acl": "nlp", "emnlp": "nlp", "naacl": "nlp",
}
IR_VENUES = {"sigir": "inforet", "www": "inforet"}
ORCID_PLACEHOLDER = "0000-0000-0000-0000"
SCHOLAR_PLACEHOLDER = "NOSCHOLARPAGE"

http_log: list[dict] = []


def fetch_csv(name: str) -> list[dict]:
    r = requests.get(f"{RAW}/{name}", timeout=120)
    http_log.append({"file": name, "status": r.status_code, "bytes": len(r.content),
                     "cache-control": r.headers.get("cache-control"),
                     "ratelimit_headers": {k: v for k, v in r.headers.items() if "ratelimit" in k.lower()}})
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.content.decode("utf-8"))))


def norm_name(name: str) -> str:
    """Lowercase, strip accents, drop DBLP disambiguation numbers like ' 0001' and punctuation."""
    name = re.sub(r"\s+\d{4}$", "", name or "")
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", name.lower().replace("-", " ")).strip()


def filled(v) -> bool:
    return v not in (None, "", [], {})


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()

    faculty = fetch_csv("csrankings.csv")
    pubs = fetch_csv("generated-author-info.csv")
    institutions = {r["institution"]: r for r in fetch_csv("institutions.csv")}
    aliases = fetch_csv("dblp-aliases.csv")
    fellows = {r["name"]: r["year"] for r in fetch_csv("acm-fellows.csv")}
    turing = {r["name"]: r["year"] for r in fetch_csv("turing.csv")}

    alias_of = defaultdict(list)
    for r in aliases:
        alias_of[r["name"]].append(r["alias"])

    # per-name publication stats (generated-author-info is keyed by name + dept)
    stats = defaultdict(lambda: {"ai": 0.0, "ir": 0.0, "all": 0.0, "adj_ai": 0.0, "areas": Counter(),
                                 "venues": Counter(), "years": []})
    for p in pubs:
        s = stats[p["name"]]
        c = float(p["count"])
        s["all"] += c
        s["years"].append(int(p["year"]))
        if p["area"] in AI_VENUES:
            s["ai"] += c
            s["adj_ai"] += float(p["adjustedcount"])
            s["areas"][AI_VENUES[p["area"]]] += c
            s["venues"][p["area"]] += c
        elif p["area"] in IR_VENUES:
            s["ir"] += c

    names = [f["name"] for f in faculty]
    dup_names = sum(1 for _, c in Counter(names).items() if c > 1)
    by_name = {}
    for f in faculty:  # one record per person; keep the first affiliation, collect the rest
        rec = by_name.setdefault(f["name"], {**f, "other_affiliations": []})
        if rec is not f and f["affiliation"] != rec["affiliation"]:
            rec["other_affiliations"].append(f["affiliation"])

    def ai_count(n):
        return stats[n]["ai"] if n in stats else 0.0

    thresholds = {t: sum(ai_count(n) >= t for n in by_name) for t in (1, 3, 5, 10)}
    thresholds_incl_ir = {t: sum(ai_count(n) + (stats[n]["ir"] if n in stats else 0) >= t for n in by_name)
                          for t in (1, 3)}
    ai_names = sorted(n for n in by_name if ai_count(n) >= 1)

    def record(n: str) -> dict:
        f, s = by_name[n], stats[n]
        inst = institutions.get(f["affiliation"], {})
        awards = ([f"ACM Fellow {fellows[n]}"] if n in fellows else []) + ([f"Turing Award {turing[n]}"] if n in turing else [])
        return {
            "name": n,
            "name_variants": alias_of.get(n, []),
            "affiliation": f["affiliation"],
            "other_affiliations": f["other_affiliations"],
            "homepage": f["homepage"],
            "google_scholar_id": None if f["scholarid"] in ("", SCHOLAR_PLACEHOLDER) else f["scholarid"],
            "orcid": None if f["orcid"] in ("", ORCID_PLACEHOLDER) else f["orcid"],
            "country": inst.get("countryabbrv"),
            "region": inst.get("region"),
            "ai_areas": [a for a, _ in s["areas"].most_common()],
            "ai_venues": dict(s["venues"]),
            "ai_paper_count": s["ai"],
            "ai_adjusted_count": round(s["adj_ai"], 3),
            "paper_count_csr_venues": s["all"],
            "first_year": min(s["years"]) if s["years"] else None,
            "last_year": max(s["years"]) if s["years"] else None,
            "awards": awards,
        }

    ai_records = [record(n) for n in ai_names]
    fields = list(ai_records[0].keys())
    fill = {k: round(sum(filled(r[k]) for r in ai_records) / len(ai_records), 3) for k in fields}
    raw_fill_all = {
        "homepage": round(sum(filled(f["homepage"]) for f in faculty) / len(faculty), 3),
        "scholarid_real": round(sum(f["scholarid"] not in ("", SCHOLAR_PLACEHOLDER) for f in faculty) / len(faculty), 3),
        "orcid_real": round(sum(f["orcid"] not in ("", ORCID_PLACEHOLDER) for f in faculty) / len(faculty), 3),
        "orcid_placeholder": round(sum(f["orcid"] == ORCID_PLACEHOLDER for f in faculty) / len(faculty), 3),
    }
    affil_in_institutions = round(sum(r["affiliation"] in institutions for r in ai_records) / len(ai_records), 3)

    # overlap with the Semantic Scholar venue sample
    s2 = json.loads(S2_SAMPLE.read_text())
    csr_dblp_names = set(by_name) | {a for n in by_name for a in alias_of.get(n, [])}
    ai_dblp_names = set(ai_names) | {a for n in ai_names for a in alias_of.get(n, [])}
    csr_norm = defaultdict(set)
    for n in by_name:
        csr_norm[norm_name(n)].add(n)
    id_any = id_ai = name_any = 0
    matched_examples = []
    for a in s2:
        dblp = (a.get("externalIds") or {}).get("DBLP") or []
        dblp = dblp if isinstance(dblp, list) else [dblp]
        if any(d in csr_dblp_names for d in dblp):
            id_any += 1
            id_ai += any(d in ai_dblp_names for d in dblp)
            if len(matched_examples) < 10:
                matched_examples.append({"s2_name": a["name"], "s2_dblp": dblp,
                                         "s2_affiliations": a.get("affiliations")})
        if csr_norm.get(norm_name(a["name"])):
            name_any += 1
    s2_with_dblp = sum(bool((a.get("externalIds") or {}).get("DBLP")) for a in s2)

    sample = random.sample(ai_records, min(300, len(ai_records)))
    (OUT / "ai_faculty_sample.json").write_text(json.dumps(sample, indent=2, ensure_ascii=False))

    summary = {
        "files": http_log,
        "faculty_rows": len(faculty),
        "distinct_faculty_names": len(by_name),
        "names_with_multiple_rows": dup_names,
        "authors_in_generated_author_info": len(stats),
        "ai_faculty_by_min_ai_papers": thresholds,
        "ai_plus_ir_faculty_by_min_papers": thresholds_incl_ir,
        "ai_faculty_used_for_fill_rates": len(ai_records),
        "fill_rates_ai_faculty": fill,
        "raw_fill_rates_all_faculty": raw_fill_all,
        "affiliation_found_in_institutions_csv": affil_in_institutions,
        "ai_area_distribution": dict(Counter(a for r in ai_records for a in r["ai_areas"])),
        "awards": {"acm_fellows_listed": len(fellows), "turing_listed": len(turing),
                   "ai_faculty_with_award": sum(bool(r["awards"]) for r in ai_records)},
        "overlap_with_s2_venue_sample": {
            "s2_sample_size": len(s2),
            "s2_with_dblp_id": s2_with_dblp,
            "match_by_dblp_name_any_faculty": id_any,
            "match_by_dblp_name_ai_faculty": id_ai,
            "match_by_normalised_name_any_faculty": name_any,
            "examples": matched_examples,
        },
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
