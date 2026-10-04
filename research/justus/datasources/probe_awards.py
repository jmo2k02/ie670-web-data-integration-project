"""Probe award / fellow lists (AAAI Fellows, ACM Fellows, IEEE Fellows, ACM Turing Award) as a source of AI researchers.

Two access paths are checked:
  1. The official web pages. We only record what they answer and never try to get past a bot check.
       - AAAI: https://aaai.org/about-aaai/aaai-awards/the-aaai-fellows-program/elected-aaai-fellows/
         (one static WordPress page; parsed: name, affiliation + country at election, year, citation)
       - ACM:  https://awards.acm.org/fellows/award-recipients, .../turing/award-recipients
       - IEEE: https://www.ieee.org/membership/fellows/fellows-directory.html
  2. Wikidata "award received" (P166) as a lookup for the award lists only (Wikidata itself is a
     teammate's source): holders of ACM Fellow (Q18748039), IEEE Fellow (Q111734), AAAI Fellow
     (Q18748042) and Turing Award (Q185667), with the person attributes Wikidata has for them.

AI researchers = AAAI Fellows, plus any holder whose Wikidata "field of work" (P101) is one of a set
of AI fields (AI, machine learning, computer vision, NLP, robotics, ...), plus ACM/IEEE holders whose
name matches an AAAI Fellow.

Writes output/awards/summary.json, output/awards/aaai_fellows_official.json and
output/awards/wikidata_award_holders_sample.json. Runs in ~1-2 min, ~25 requests.

    uv run probe_awards.py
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

OUT = Path(__file__).parent / "output" / "awards"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
UA = {"User-Agent": "uni-mannheim-ie670-student-probe/0.1 (course project; https://www.uni-mannheim.de)"}
SPARQL = "https://query.wikidata.org/sparql"
AAAI_URL = "https://aaai.org/about-aaai/aaai-awards/the-aaai-fellows-program/elected-aaai-fellows/"
OFFICIAL = {
    "aaai_fellows": AAAI_URL,
    "aaai_robots": "https://aaai.org/robots.txt",
    "acm_fellows": "https://awards.acm.org/fellows/award-recipients",
    "acm_turing": "https://awards.acm.org/turing/award-recipients",
    "acm_robots": "https://awards.acm.org/robots.txt",
    "ieee_fellows_directory": "https://www.ieee.org/membership/fellows/fellows-directory.html",
}
AWARDS = {"Q18748039": "ACM Fellow", "Q111734": "IEEE Fellow", "Q18748042": "AAAI Fellow", "Q185667": "Turing Award"}
AI_FIELDS = {  # Wikidata items for "field of work" that count as AI
    "Q11660": "artificial intelligence", "Q2539": "machine learning", "Q844240": "computer vision",
    "Q30642": "natural language processing", "Q170978": "robotics", "Q197536": "deep learning",
    "Q192776": "artificial neural network", "Q1149751": "computational linguistics",
    "Q11663": "knowledge representation", "Q2374463": "data mining", "Q1128340": "pattern recognition",
    "Q3510521": "computational learning theory", "Q830687": "reinforcement learning",
    "Q189436": "speech recognition", "Q1062839": "multi-agent system", "Q2306092": "automated planning",
}
# Wikidata property -> (canonical attribute, value is an item that needs a label)
PROPS = {
    "P735": ("given_name", True), "P734": ("family_name", True), "P569": ("birth_date", False),
    "P21": ("gender", True), "P27": ("nationality", True), "P108": ("affiliation_history", True),
    "P69": ("education", True), "P184": ("phd_advisor", True), "P101": ("research_interests", True),
    "P106": ("position", True), "P2456": ("dblp_id", False), "P496": ("orcid", False),
    "P4012": ("s2_id", False), "P1960": ("google_scholar_id", False), "P10283": ("openalex_id", False),
    "P856": ("homepage", False), "P2002": ("twitter", False), "P2037": ("github", False),
    "P570": ("death_date", False),
}

status_log: dict = {}


def norm_name(name: str) -> str:
    """Lowercase, strip accents, drop middle initials' dots and punctuation."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", name.lower().replace("-", " "))).strip()


def first_last(name: str) -> str:
    """'Yoshua A. Bengio' -> 'yoshua bengio' (drops middle names/initials) for looser matching."""
    t = norm_name(name).split()
    return f"{t[0]} {t[-1]}" if len(t) >= 2 else " ".join(t)


def check_official() -> dict:
    """Fetch each official page once and record status / bot-check markers. Returns the AAAI HTML."""
    pages = {}
    for key, url in OFFICIAL.items():
        try:
            r = requests.get(url, headers=UA, timeout=60)
            body = r.text
            status_log[key] = {
                "url": url, "status": r.status_code, "bytes": len(r.content),
                "server": r.headers.get("server"),
                "cloudflare_block": "Sorry, you have been blocked" in body,
                "aws_waf_action": r.headers.get("x-amzn-waf-action"),
                "crawl_delay": (m.group(1) if (m := re.search(r"Crawl-delay:\s*(\d+)", body)) else None)
                if key.endswith("robots") else None,
            }
            pages[key] = body
        except requests.RequestException as e:
            status_log[key] = {"url": url, "error": str(e)}
        time.sleep(2)
    return pages


def parse_aaai(page: str) -> list[dict]:
    """Fellows follow an <h2>Elected in YYYY</h2>. Newer years: one <p> per fellow,
    'Name, <em>Affiliation, Country</em><br>Citation'. 1990-1993: one <p> with many
    'Name, <em>Affiliation</em><br>' entries and no citations. A few entries have no <em>."""
    rows, year = [], None
    for m in re.finditer(r"<h2[^>]*>(.*?)</h2>|<p[^>]*>(.*?)</p>", page, re.S):
        if m.group(1) is not None:
            y = re.search(r"Elected in ((?:19|20)\d\d)", re.sub(r"<[^>]+>", "", m.group(1)))
            year = int(y.group(1)) if y else None  # other <h2>s end the fellow list
            continue
        if year is None:
            continue
        for seg in re.split(r"<br\s*/?>", m.group(2)):
            em = re.search(r"<em>(.*?)</em>(.*)", seg, re.S)
            head = seg[:em.start()] if em else seg
            txt = lambda x: " ".join(html.unescape(re.sub(r"<[^>]+>", "", x)).replace("\xa0", " ").split())
            head_t = txt(head).strip().rstrip(",").strip()
            if not head_t:
                continue
            if re.match(r"(For|for|In recognition|Posthumously)\b", head_t) or (not em and len(head_t) > 60):
                if rows and rows[-1]["year_elected"] == year:  # citation (may itself contain <em>)
                    rows[-1]["citation"] = ((rows[-1]["citation"] or "") + " " + txt(seg)).strip()
                continue
            aff = txt(em.group(1)).strip(" ,") if em else None
            parts = [a.strip() for a in aff.split(",")] if aff else []
            rows.append({
                "name": head_t, "affiliation_at_election": aff or None,
                "country": parts[-1] if len(parts) > 1 else None,
                "year_elected": year, "citation": txt(em.group(2)) or None if em else None,
            })
    return rows


def sparql(query: str) -> list[dict]:
    for attempt in range(5):
        r = requests.get(SPARQL, params={"query": query, "format": "json"}, headers=UA, timeout=120)
        status_log.setdefault("wikidata_sparql_status", Counter())[r.status_code] += 1
        if r.status_code == 200:
            return [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(int(r.headers.get("retry-after", 2 ** attempt)))
            continue
        r.raise_for_status()
    raise RuntimeError("SPARQL kept failing")


def wikidata_holders() -> dict[str, dict]:
    values = " ".join(f"wd:{q}" for q in AWARDS)
    people: dict[str, dict] = defaultdict(lambda: {"awards_listed": []})
    rows = sparql(f"""SELECT ?p ?pLabel ?a ?t (GROUP_CONCAT(DISTINCT ?alt; separator="|") AS ?alts) WHERE {{
        VALUES ?a {{ {values} }} ?p p:P166 ?st . ?st ps:P166 ?a . OPTIONAL {{ ?st pq:P585 ?t }}
        OPTIONAL {{ ?p skos:altLabel ?alt FILTER(LANG(?alt) = "en") }}
        SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en,mul,de,fr,es,zh". }}
      }} GROUP BY ?p ?pLabel ?a ?t""")
    for r in rows:
        qid = r["p"].rsplit("/", 1)[1]
        p = people[qid]
        p["wikidata_id"], p["name"] = qid, r.get("pLabel")
        p["name_variants"] = [a for a in r.get("alts", "").split("|") if a]
        p["awards_listed"].append({"award": AWARDS[r["a"].rsplit("/", 1)[1]], "year": (r.get("t") or "")[:4] or None})
    time.sleep(1)
    for pid, (attr, is_item) in PROPS.items():
        val = "?vl" if is_item else "?v"
        lab = 'SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". ?v rdfs:label ?vl . }' if is_item else ""
        rows = sparql(f"""SELECT ?p (GROUP_CONCAT(DISTINCT STR({val}); separator="|") AS ?vals) WHERE {{
            VALUES ?a {{ {values} }} ?p wdt:P166 ?a . ?p wdt:{pid} ?v . {lab} }} GROUP BY ?p""")
        for r in rows:
            qid = r["p"].rsplit("/", 1)[1]
            if qid in people:
                vs = [v for v in r["vals"].split("|") if v]
                people[qid][attr] = vs[0][:10] if attr in ("birth_date", "death_date") else vs
        status_log.setdefault("wikidata_props_rows", {})[pid] = len(rows)
        time.sleep(1)
    # all awards (any award, not only the four) as a list attribute
    rows = sparql(f"""SELECT ?p (COUNT(DISTINCT ?aw) AS ?n) WHERE {{ VALUES ?a {{ {values} }}
        ?p wdt:P166 ?a . ?p wdt:P166 ?aw }} GROUP BY ?p""")
    for r in rows:
        qid = r["p"].rsplit("/", 1)[1]
        if qid in people:
            people[qid]["awards_count_all"] = int(r["n"])
    # AI field of work as item ids (labels are ambiguous)
    rows = sparql(f"""SELECT DISTINCT ?p ?f WHERE {{ VALUES ?a {{ {values} }} ?p wdt:P166 ?a . ?p wdt:P101 ?f .
        VALUES ?f {{ {" ".join("wd:" + q for q in AI_FIELDS)} }} }}""")
    for r in rows:
        qid = r["p"].rsplit("/", 1)[1]
        if qid in people:
            people[qid].setdefault("ai_fields", []).append(AI_FIELDS[r["f"].rsplit("/", 1)[1]])
    return dict(people)


def filled(v) -> bool:
    return v not in (None, "", [], {})


def fill_rates(rows: list[dict], keys: list[str]) -> dict:
    return {k: round(sum(filled(r.get(k)) for r in rows) / len(rows), 3) for k in keys} if rows else {}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()
    pages = check_official()
    aaai = parse_aaai(pages.get("aaai_fellows", "")) if status_log.get("aaai_fellows", {}).get("status") == 200 else []
    people = wikidata_holders()

    # --- AI selection
    aaai_names = {first_last(r["name"]) for r in aaai} | {norm_name(r["name"]) for r in aaai}
    for p in people.values():
        names = [p.get("name") or "", *p.get("name_variants", [])]
        p["award_names"] = sorted({a["award"] for a in p["awards_listed"]})
        p["matches_aaai_official"] = any(norm_name(n) in aaai_names or first_last(n) in aaai_names for n in names)
        p["is_ai"] = ("AAAI Fellow" in p["award_names"] or bool(p.get("ai_fields")) or p["matches_aaai_official"])
    ai = [p for p in people.values() if p["is_ai"]]

    per_award = {}
    for aw in AWARDS.values():
        holders = [p for p in people.values() if aw in p["award_names"]]
        per_award[aw] = {
            "wikidata_holders": len(holders), "ai_holders": sum(p["is_ai"] for p in holders),
            "with_ai_field_of_work": sum(bool(p.get("ai_fields")) for p in holders),
            "award_year_qualifier_filled": round(sum(any(a["award"] == aw and a["year"] for a in p["awards_listed"])
                                                     for p in holders) / max(len(holders), 1), 3),
        }

    keys = ["name", "name_variants", "given_name", "family_name", "birth_date", "death_date", "gender", "nationality",
            "affiliation_history", "education", "phd_advisor", "research_interests", "position", "dblp_id",
            "orcid", "s2_id", "google_scholar_id", "openalex_id", "homepage", "twitter", "github", "awards_listed",
            "awards_count_all"]

    # --- AAAI official vs. Wikidata AAAI Fellow
    wd_aaai = [p for p in people.values() if "AAAI Fellow" in p["award_names"]]
    wd_aaai_names = {first_last(n) for p in wd_aaai for n in [p.get("name") or "", *p.get("name_variants", [])]}
    aaai_in_wd = sum(first_last(r["name"]) in wd_aaai_names for r in aaai)
    all_wd_names = {first_last(n) for p in people.values() for n in [p.get("name") or "", *p.get("name_variants", [])]}
    aaai_in_wd_any_award = sum(first_last(r["name"]) in all_wd_names for r in aaai)

    # --- overlap with S2 venue sample
    s2 = json.loads(S2_SAMPLE.read_text())
    s2_orcid = {(a.get("externalIds") or {}).get("ORCID") for a in s2} - {None}
    s2_norm = {norm_name(a["name"]) for a in s2}
    s2_fl = {first_last(a["name"]) for a in s2}
    ai_orcid = sum(any(o in s2_orcid for o in p.get("orcid", [])) for p in ai)
    ai_name_exact = [p["name"] for p in ai if norm_name(p.get("name") or "") in s2_norm]
    ai_name_fl = [p["name"] for p in ai if first_last(p.get("name") or "") in s2_fl]
    aaai_name_exact = [r["name"] for r in aaai if norm_name(r["name"]) in s2_norm]
    all_name_exact = sum(norm_name(p.get("name") or "") in s2_norm for p in people.values())

    sample = random.sample(ai, min(300, len(ai)))
    (OUT / "aaai_fellows_official.json").write_text(json.dumps(aaai, indent=2, ensure_ascii=False))
    (OUT / "wikidata_award_holders_sample.json").write_text(json.dumps(sample, indent=2, ensure_ascii=False))
    status_log["wikidata_sparql_status"] = dict(status_log.get("wikidata_sparql_status", {}))
    summary = {
        "official_pages": {k: v for k, v in status_log.items() if k in OFFICIAL},
        "aaai_official": {
            "fellows_parsed": len(aaai),
            "years": f"{min(r['year_elected'] for r in aaai)}-{max(r['year_elected'] for r in aaai)}" if aaai else None,
            "fill_rates": fill_rates(aaai, ["name", "affiliation_at_election", "country", "year_elected", "citation"]),
            "found_in_wikidata_as_aaai_fellow_by_name": aaai_in_wd,
            "found_in_wikidata_with_any_of_the_4_awards_by_name": aaai_in_wd_any_award,
        },
        "wikidata": {
            "award_items": AWARDS, "ai_field_items": AI_FIELDS,
            "distinct_holders_any_of_4_awards": len(people),
            "ai_holders": len(ai),
            "ai_holders_by_rule": {
                "aaai_fellow": sum("AAAI Fellow" in p["award_names"] for p in ai),
                "ai_field_of_work": sum(bool(p.get("ai_fields")) for p in ai),
                "name_matches_aaai_official": sum(p["matches_aaai_official"] for p in ai),
            },
            "per_award": per_award,
            "holders_with_2plus_of_4_awards": sum(len(p["award_names"]) >= 2 for p in people.values()),
            "fill_rates_all_holders": fill_rates(list(people.values()), keys),
            "fill_rates_ai_holders": fill_rates(ai, keys),
            "sparql_status": status_log.get("wikidata_sparql_status"),
            "prop_rows": status_log.get("wikidata_props_rows"),
        },
        "overlap_with_s2_venue_sample": {
            "s2_sample_size": len(s2), "s2_with_orcid": len(s2_orcid),
            "ai_holders_orcid_match": ai_orcid,
            "ai_holders_normalised_name_match": len(ai_name_exact),
            "ai_holders_first_last_name_match": len(ai_name_fl),
            "all_holders_normalised_name_match": all_name_exact,
            "aaai_official_normalised_name_match": len(aaai_name_exact),
            "examples": ai_name_exact[:20],
        },
        "sample_size": len(sample),
        "runtime_seconds": round(time.time() - t0),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
