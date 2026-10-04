"""Probe DBLP as a source of AI researchers, using the XML dump.

The dblp search API and the per-person pages (dblp.org/pid/....xml) answer with an
Anubis "Making sure you're not a bot!" challenge from this machine, and robots.txt
says "Disallow: /" for all user agents. We do not get past the challenge. The dump
https://dblp.org/xml/dblp.xml.gz (~1.1 GB gzip, CC0) is the documented bulk access
and downloads without a challenge, so this probe works on the dump only.

The dump is downloaded once to DBLP_CACHE_DIR (default: <system temp>/dblp_cache,
outside the repo; set it in .env to reuse a copy) and parsed twice with lxml.iterparse:
  pass 1: count papers per author name in the AI conferences that CSRankings uses
          (aaai, ijcai, cvpr, eccv, iccv, icml, iclr, kdd, neurips, acl, emnlp, naacl)
  pass 2: person records (<www key="homepages/...">) of AI authors, total paper counts,
          years and ORCIDs; coauthor/venue lists only for a random sample of 1,000 AI
          authors plus the DBLP names of our Semantic Scholar sample.

Writes output/dblp/summary.json and output/dblp/ai_person_sample.json.
Takes ~15-25 min (two passes over ~5 GB of XML). Set DBLP_DELETE_DUMP=1 to delete the dump afterwards.

    uv run probe_dblp.py
"""

import gzip
import json
import os
import random
import re
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import requests
from dotenv import load_dotenv
from lxml import etree

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

DUMP_URL = "https://dblp.org/xml/dblp.xml.gz"
DTD_URL = "https://dblp.org/xml/dblp.dtd"
CACHE = Path(os.environ.get("DBLP_CACHE_DIR") or Path(tempfile.gettempdir()) / "dblp_cache")
OUT = Path(__file__).parent / "output" / "dblp"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
UA = {"User-Agent": "uni-mannheim-ie670-student-probe (course project; dump download only)"}

# dblp key prefixes of the main AI conferences (same venue set as the CSRankings "AI" areas)
AI_PREFIXES = tuple(f"conf/{v}/" for v in
                    ("aaai", "ijcai", "cvpr", "eccv", "iccv", "icml", "iclr", "kdd", "nips", "acl", "emnlp", "naacl"))
PUB_TAGS = ("article", "inproceedings", "proceedings", "book", "incollection", "phdthesis", "mastersthesis", "data")
ALL_TAGS = PUB_TAGS + ("www",)
URL_KINDS = {  # url pattern -> canonical attribute
    "orcid.org": "orcid", "scholar.google": "google_scholar_id", "wikidata.org": "wikidata_id",
    "wikipedia.org": "wikipedia", "twitter.com": "twitter", "x.com/": "twitter", "github.com": "github",
    "linkedin.com": "linkedin", "openreview.net": "openreview", "dl.acm.org": "acm_dl",
    "researchgate.net": "researchgate", "mathgenealogy.org": "math_genealogy",
}

status_log: dict = {}


def check_live_endpoints() -> None:
    """Record what the non-dump endpoints answer (no attempt to pass any challenge)."""
    for name, url in [("search_api", "https://dblp.org/search/author/api?q=bengio&format=json"),
                      ("pid_person_xml", "https://dblp.org/pid/56/953.xml"),
                      ("robots_txt", "https://dblp.org/robots.txt")]:
        try:
            r = requests.get(url, headers=UA, timeout=30, allow_redirects=False)
            body = r.text[:3000]
            status_log[name] = {
                "url": url, "status": r.status_code, "content_type": r.headers.get("content-type"),
                "bot_challenge": "not a bot" in body.lower() or "anubis" in body.lower(),
                "refresh_header": (r.headers.get("refresh") or "")[:80],
                "robots_disallow_all": "User-agent: *\nDisallow: /" in r.text if name == "robots_txt" else None,
            }
        except requests.RequestException as e:
            status_log[name] = {"url": url, "error": str(e)}
        time.sleep(1)


def download_dump() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    gz, dtd = CACHE / "dblp.xml.gz", CACHE / "dblp.dtd"
    head = requests.head(DUMP_URL, headers=UA, timeout=30)
    status_log["dump_head"] = {"status": head.status_code, "content_length": head.headers.get("content-length"),
                               "last_modified": head.headers.get("last-modified")}
    if not dtd.exists():
        dtd.write_bytes(requests.get(DTD_URL, headers=UA, timeout=60).content)
    if not gz.exists():
        with requests.get(DUMP_URL, headers=UA, stream=True, timeout=120) as r:
            r.raise_for_status()
            tmp = gz.with_suffix(".part")
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            tmp.rename(gz)
    return gz


def records(path: Path):
    """Yield (tag, element) for every top-level record.

    libxml2 >= 2.14 no longer reads .gz files itself, so we stream through gzip.open;
    the resolver maps the DOCTYPE's "dblp.dtd" (needed for the &uuml; etc. entities) to the local copy.
    """
    class DtdResolver(etree.Resolver):
        def resolve(self, url, pubid, context):
            return self.resolve_filename(str(path.parent / "dblp.dtd"), context) if url.endswith("dblp.dtd") else None

    ctx = etree.iterparse(gzip.open(path), events=("end",), tag=ALL_TAGS, load_dtd=True,
                          resolve_entities=True, huge_tree=True)
    ctx.resolvers.add(DtdResolver())
    for _, el in ctx:
        if el.getparent() is not None and el.getparent().tag != "dblp":
            continue  # nested element with the same tag name (does not occur, but be safe)
        yield el.tag, el
        el.clear()
        while el.getprevious() is not None:
            del el.getparent()[0]


def norm_name(name: str) -> str:
    name = re.sub(r"\s+\d{4}$", "", name or "")
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", name.lower().replace("-", " ")).strip()


def pass1(path: Path) -> tuple[Counter, Counter, Counter]:
    ai, ai_recent, tags = Counter(), Counter(), Counter()
    for tag, el in records(path):
        tags[tag] += 1
        if tag == "inproceedings" and el.get("key", "").startswith(AI_PREFIXES):
            year = int(el.findtext("year") or 0)
            for a in el.iterfind("author"):
                ai[a.text] += 1
                if year >= 2018:
                    ai_recent[a.text] += 1
    return ai, ai_recent, tags


def parse_person(el) -> dict:
    names = [a.text for a in el.iterfind("author")]
    rec = {"dblp_id": el.get("key", "").removeprefix("homepages/"), "name": names[0] if names else None,
           "name_variants": names[1:], "publtype": el.get("publtype"),
           "affiliation_current": [], "affiliation_history": [], "awards": [], "homepage": None,
           "uname": [], "other_urls": []}
    for a in el.iterfind("author"):
        if a.get("orcid"):
            rec["orcid"] = a.get("orcid")
    for n in el.iterfind("note"):
        t, label = n.get("type"), n.get("label")
        if t == "affiliation":
            (rec["affiliation_history"] if label else rec["affiliation_current"]).append(
                n.text if not label else f"{n.text} ({label})")
        elif t == "award":
            rec["awards"].append(f"{n.text} ({label})" if label else n.text)
        elif t == "uname":
            rec["uname"].append(n.text)
    for u in el.iterfind("url"):
        url = u.text or ""
        kind = next((v for k, v in URL_KINDS.items() if k in url), None)
        if kind:
            rec.setdefault(kind, url)
        elif u.get("type") == "archive":
            rec["other_urls"].append(url)
        elif rec["homepage"] is None:
            rec["homepage"] = url
        else:
            rec["other_urls"].append(url)
    return rec


def pass2(path: Path, ai_names: set[str], detail_names: set[str]):
    persons, all_dblp_names = [], set()
    totals, years, orcids = Counter(), defaultdict(list), defaultdict(Counter)
    coauthors, venues, papers = defaultdict(set), defaultdict(Counter), defaultdict(list)
    for tag, el in records(path):
        if tag == "www":
            key = el.get("key", "")
            if not key.startswith("homepages/"):
                continue
            names = [a.text for a in el.iterfind("author")]
            hit = [n for n in names if n in detail_names]
            all_dblp_names.update(hit)  # only need to know which S2/detail names exist at all
            if any(n in ai_names for n in names):
                persons.append(parse_person(el))
            continue
        authors = [a for a in el.iterfind("author")]
        if not authors:
            continue
        year = int(el.findtext("year") or 0)
        key = el.get("key", "")
        for a in authors:
            n = a.text
            if n in detail_names:
                all_dblp_names.add(n)
            if n not in ai_names:
                continue
            totals[n] += 1
            if year:
                years[n].append(year)
            if a.get("orcid"):
                orcids[n][a.get("orcid")] += 1
            if n in detail_names:
                coauthors[n].update(x.text for x in authors if x.text != n)
                venues[n]["/".join(key.split("/")[:2])] += 1
                if len(papers[n]) < 20:
                    papers[n].append({"key": key, "title": el.findtext("title"), "year": year})
    return persons, all_dblp_names, totals, years, orcids, coauthors, venues, papers


def filled(v) -> bool:
    return v not in (None, "", [], {})


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()
    check_live_endpoints()
    gz = download_dump()
    t_dl = time.time()

    ai, ai_recent, tags = pass1(gz)
    t_p1 = time.time()
    print(f"pass 1 done in {t_p1 - t_dl:.0f}s: {len(ai)} names with >=1 AI paper", flush=True)

    s2 = json.loads(S2_SAMPLE.read_text())
    s2_dblp = {a["authorId"]: [d] if isinstance(d, str) else d
               for a in s2 if (d := (a.get("externalIds") or {}).get("DBLP"))}
    ai_names = set(ai)
    sample_names = set(random.sample(sorted(ai_names), 1000))
    detail_names = sample_names | {n for v in s2_dblp.values() for n in v}

    persons, existing_names, totals, years, orcids, coauthors, venues, papers = pass2(gz, ai_names, detail_names)
    t_p2 = time.time()
    print(f"pass 2 done in {t_p2 - t_p1:.0f}s: {len(persons)} person records", flush=True)

    # merge per-name statistics into persons (a person can publish under several name variants)
    for p in persons:
        if p["publtype"] == "disambiguation":
            continue
        ns = [p["name"], *p["name_variants"]]
        p["ai_paper_count"] = sum(ai[n] for n in ns)
        p["ai_paper_count_since_2018"] = sum(ai_recent[n] for n in ns)
        p["paper_count"] = sum(totals[n] for n in ns)
        ys = [y for n in ns for y in years[n]]
        p["first_year"], p["last_year"] = (min(ys), max(ys)) if ys else (None, None)
        if "orcid" not in p:
            oc = sum((orcids[n] for n in ns), Counter())
            if oc:
                p["orcid"] = oc.most_common(1)[0][0]
                p["orcid_from_publications"] = True
    real = [p for p in persons if p["publtype"] != "disambiguation"]
    disamb = [p for p in persons if p["publtype"] == "disambiguation"]
    entity_counts = {f">={t}_ai_papers": sum(p["ai_paper_count"] >= t for p in real) for t in (1, 3, 5, 10)}
    entity_counts[">=1_ai_paper_since_2018"] = sum(p["ai_paper_count_since_2018"] >= 1 for p in real)
    entity_counts[">=3_ai_papers_since_2018"] = sum(p["ai_paper_count_since_2018"] >= 3 for p in real)

    # sample: persons hit by the 1,000 sampled AI names, with coauthors/venues/papers lists
    sample = []
    for p in real:
        ns = [p["name"], *p["name_variants"]]
        if any(n in sample_names for n in ns):
            p = dict(p)
            p["coauthors"] = sorted(set().union(*(coauthors[n] for n in ns)))
            p["venues"] = dict(sum((venues[n] for n in ns), Counter()).most_common(10))
            p["papers"] = [x for n in ns for x in papers[n]][:20]
            sample.append(p)

    attr_keys = ["name", "name_variants", "dblp_id", "affiliation_current", "affiliation_history", "awards",
                 "homepage", "orcid", "google_scholar_id", "wikidata_id", "wikipedia", "twitter", "github",
                 "linkedin", "openreview", "acm_dl", "uname", "other_urls", "paper_count", "ai_paper_count",
                 "first_year", "last_year"]
    fill_all = {k: round(sum(filled(p.get(k)) for p in real) / len(real), 3) for k in attr_keys}
    ai3 = [p for p in real if p["ai_paper_count"] >= 3]
    fill_ai3 = {k: round(sum(filled(p.get(k)) for p in ai3) / len(ai3), 3) for k in attr_keys}
    fill_sample = {k: round(sum(filled(p.get(k)) for p in sample) / len(sample), 3)
                   for k in attr_keys + ["coauthors", "venues", "papers"]}
    orcid_from_pubs = round(sum(bool(p.get("orcid_from_publications")) for p in real) / len(real), 3)

    # overlap with the Semantic Scholar venue sample: S2 stores DBLP *names* in externalIds.DBLP
    name_to_person = {}
    for p in real:
        for n in [p["name"], *p["name_variants"]]:
            name_to_person[n] = p
    m_exists = m_ai = m_ai3 = 0
    for ns in s2_dblp.values():
        if any(n in existing_names for n in ns):
            m_exists += 1
        hits = [name_to_person[n] for n in ns if n in name_to_person]
        if hits:
            m_ai += 1
            m_ai3 += any(h["ai_paper_count"] >= 3 for h in hits)
    norm_ai = {norm_name(n) for n in name_to_person}
    m_name = sum(norm_name(a["name"]) in norm_ai for a in s2)

    (OUT / "ai_person_sample.json").write_text(json.dumps(sample[:300], indent=2, ensure_ascii=False))
    summary = {
        "live_endpoints": status_log,
        "dump_path": str(gz),
        "dump_record_counts": dict(tags),
        "ai_venue_prefixes": AI_PREFIXES,
        "distinct_author_names_with_ai_paper": len(ai_names),
        "ai_person_records": len(real),
        "disambiguation_pages_touched": len(disamb),
        "ai_entity_counts": entity_counts,
        "fill_rates_all_ai_persons": fill_all,
        "fill_rates_ai_persons_3plus_papers": fill_ai3,
        "fill_rates_sample_with_lists": fill_sample,
        "sample_size": len(sample),
        "orcid_only_from_publication_author_attribute": orcid_from_pubs,
        "overlap_with_s2_venue_sample": {
            "s2_sample_size": len(s2), "s2_with_dblp_name": len(s2_dblp),
            "s2_dblp_name_exists_in_dump": m_exists,
            "match_by_dblp_name_ai_persons": m_ai,
            "match_by_dblp_name_ai_persons_3plus": m_ai3,
            "match_by_normalised_name_ai_persons": m_name,
        },
        "runtime_seconds": {"download": round(t_dl - t0), "pass1": round(t_p1 - t_dl), "pass2": round(t_p2 - t_p1),
                            "total": round(time.time() - t0)},
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if os.environ.get("DBLP_DELETE_DUMP") == "1":
        gz.unlink()


if __name__ == "__main__":
    main()
