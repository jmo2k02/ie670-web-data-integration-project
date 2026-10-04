"""Probe the ACL Anthology (github.com/acl-org/acl-anthology) as a source of AI (NLP) researchers.

No key or account needed. The probe streams the repo tarball from codeload.github.com
(~58 MB, not written to disk) and parses in memory:
  data/json/people.json   explicit person records: name variants, ORCID, degree institution,
                          disambiguation comment (34k people, only those that needed curation)
  data/xml/*.xml          every paper/volume; <author>/<editor> carry first/last name,
                          optional id / orcid / openreview attributes and a per-paper <affiliation>

Persons are resolved like the acl-anthology Python package does it (simplified):
explicit `id` attribute -> that id; else the name slug, if it maps to exactly one explicit
person in people.json that allows name matching; else an "unverified" person keyed by slug.

AI researchers = authors of the main NLP/CL venues 2023-2025 (ACL, EMNLP, NAACL, EACL, AACL,
Findings, TACL, CL, COLING, CoNLL, IJCNLP, LREC). The whole Anthology (all years, all
workshops) is reported as an upper bound.

Writes output/acl_anthology/summary.json and output/acl_anthology/person_sample.json.

    uv run probe_acl_anthology.py
"""

import io
import json
import random
import re
import tarfile
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import requests
from dotenv import load_dotenv
from lxml import etree

load_dotenv(Path(__file__).parent / ".env")  # nothing needed, kept for symmetry with the other probes

TARBALL = "https://codeload.github.com/acl-org/acl-anthology/tar.gz/refs/heads/master"
OUT = Path(__file__).parent / "output" / "acl_anthology"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
MAIN_VENUES = {"acl", "emnlp", "naacl", "eacl", "aacl", "findings", "tacl", "cl", "coling",
               "conll", "ijcnlp", "lrec"}
MAIN_YEARS = {"2023", "2024", "2025"}


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def text(el, tag: str) -> str:
    x = el.find(tag)
    return "".join(x.itertext()).strip() if x is not None else ""


def stream_repo() -> tuple[dict, dict, dict]:
    """Return people.json, {xml filename: bytes} and some file metadata, streaming the tarball."""
    r = requests.get(TARBALL, stream=True, timeout=300)
    r.raise_for_status()
    people, xmls, meta = {}, {}, {"http_status": r.status_code, "license_head": None}
    with tarfile.open(fileobj=r.raw, mode="r|gz") as tar:
        for m in tar:
            if not m.isfile():
                continue
            rel = m.name.split("/", 1)[1]
            if rel == "data/json/people.json":
                people = json.load(tar.extractfile(m))
            elif rel.startswith("data/xml/") and rel.endswith(".xml"):
                xmls[rel[len("data/xml/"):]] = tar.extractfile(m).read()
            elif rel == "LICENSE":
                meta["license_head"] = tar.extractfile(m).read(300).decode(errors="ignore").strip().splitlines()[0]
            elif rel == "README.md":
                readme = tar.extractfile(m).read().decode(errors="ignore")
                i = readme.lower().find("license")
                meta["readme_license_section"] = readme[i:i + 900] if i >= 0 else None
    meta["tarball_bytes"] = int(r.headers.get("content-length") or 0) or None
    return people, xmls, meta


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(42)
    t0 = time.time()
    people, xmls, meta = stream_repo()

    # name slug -> explicit ids that allow name matching
    slug2ids = defaultdict(set)
    for pid, p in people.items():
        if p.get("disable_name_matching"):
            continue
        for n in p["names"]:
            slug2ids[slugify(f"{n.get('first', '')} {n['last']}")].add(pid)

    persons = defaultdict(lambda: {"names": Counter(), "first_last": Counter(), "orcid": set(), "openreview": set(), "affiliations": [],
                                   "papers": 0, "main_papers": 0, "years": set(), "venues": set(), "coauthors": set()})
    mentions = Counter()
    for fname, blob in xmls.items():
        stem = fname[:-4]
        if "." in stem:  # new-style volume id, e.g. 2024.acl
            year, venue = stem.split(".", 1)
        else:  # old-style id, e.g. P13 = ACL 2013 (letter code + two-digit year)
            yy = int(stem[1:3])
            year, venue = str(1900 + yy if yy >= 60 else 2000 + yy), stem[0]
        is_main = year in MAIN_YEARS and venue in MAIN_VENUES
        root = etree.fromstring(blob)
        for paper in root.iter("paper"):
            pids = []
            for a in paper.findall("author"):
                first, last = text(a, "first"), text(a, "last")
                slug = slugify(f"{first} {last}")
                if a.get("id"):
                    pid = a.get("id")
                elif len(slug2ids.get(slug, ())) == 1:
                    pid = next(iter(slug2ids[slug]))
                else:
                    pid = f"{slug}/unverified"
                p = persons[pid]
                p["names"][f"{first} {last}".strip()] += 1
                p["first_last"][(first, last)] += 1
                if a.get("orcid"):
                    p["orcid"].add(a.get("orcid"))
                if a.get("openreview"):
                    p["openreview"].add(a.get("openreview"))
                aff = text(a, "affiliation")
                if aff:
                    p["affiliations"].append((year, aff))
                p["papers"] += 1
                p["main_papers"] += is_main
                p["years"].add(year)
                p["venues"].add(venue)
                mentions["author_mentions"] += 1
                mentions["with_affiliation"] += bool(aff)
                mentions["with_orcid_attr"] += bool(a.get("orcid"))
                mentions["with_openreview_attr"] += bool(a.get("openreview"))
                mentions["with_id_attr"] += bool(a.get("id"))
                if is_main:
                    mentions["main_author_mentions"] += 1
                    mentions["main_with_affiliation"] += bool(aff)
                pids.append(pid)
            for pid in pids:
                persons[pid]["coauthors"].update(x for x in pids if x != pid)

    def record(pid: str) -> dict:
        p = persons[pid]
        ex = people.get(pid, {})
        canonical = (f"{ex['names'][0].get('first', '')} {ex['names'][0]['last']}".strip() if ex
                     else p["names"].most_common(1)[0][0])
        variants = sorted(set(p["names"]) | {f"{n.get('first', '')} {n['last']}".strip() for n in ex.get("names", [])})
        affs = sorted(p["affiliations"])
        fl = p["first_last"].most_common(1)[0][0]
        first_last = ex["names"][0] if ex else {"first": fl[0], "last": fl[1]}
        return {
            "person_id": pid,
            "verified": not pid.endswith("/unverified"),
            "name": canonical,
            "given_name": first_last.get("first") if first_last else None,
            "family_name": first_last.get("last") if first_last else None,
            "name_variants": variants if len(variants) > 1 else [],
            "orcid": ex.get("orcid") or (sorted(p["orcid"])[0] if p["orcid"] else None),
            "openreview_id": sorted(p["openreview"]),
            "affiliation_current": affs[-1][1] if affs else None,
            "affiliation_history": sorted({a for _, a in affs}),
            "degree_institution": ex.get("degree"),
            "comment": ex.get("comment"),
            "paper_count": p["papers"],
            "main_venue_paper_count_2023_2025": p["main_papers"],
            "years": sorted(p["years"]),
            "venues": sorted(p["venues"]),
            "coauthor_count": len(p["coauthors"]),
        }

    main_ids = [pid for pid, p in persons.items() if p["main_papers"] > 0]
    sample_ids = random.sample(main_ids, 1000)
    sample = [record(pid) for pid in sample_ids]
    sample_full = []
    for pid in sample_ids[:50]:  # small raw sample with the list attributes spelled out
        rec = record(pid)
        rec["coauthors"] = sorted(persons[pid]["coauthors"])[:30]
        sample_full.append(rec)
    (OUT / "person_sample.json").write_text(json.dumps(sample_full, indent=2, ensure_ascii=False))

    def filled(v):
        return v not in (None, "", [], {}, False)

    fields = ["person_id", "name", "given_name", "family_name", "name_variants", "orcid", "openreview_id",
              "affiliation_current", "affiliation_history", "degree_institution", "comment", "paper_count",
              "years", "venues", "coauthor_count"]
    fill = {f: round(sum(filled(r[f]) for r in sample) / len(sample), 3) for f in fields}
    fill["verified_id"] = round(sum(r["verified"] for r in sample) / len(sample), 3)

    # overlap with Semantic Scholar sample: ORCID first, then normalised names (S2 name + DBLP names)
    s2 = json.loads(S2_SAMPLE.read_text())
    orcid2pid = {}
    for pid, p in persons.items():
        for o in p["orcid"] | ({people[pid]["orcid"]} if people.get(pid, {}).get("orcid") else set()):
            orcid2pid[o] = pid
    slug_all = defaultdict(set)
    slug_main = defaultdict(set)
    for pid, p in persons.items():
        for n in p["names"]:
            slug_all[slugify(n)].add(pid)
            if p["main_papers"]:
                slug_main[slugify(n)].add(pid)
    for pid, ex in people.items():
        for n in ex["names"]:
            slug_all[slugify(f"{n.get('first', '')} {n['last']}")].add(pid)
    ov = Counter()
    examples = []
    for a in s2:
        ext = a.get("externalIds") or {}
        o = ext.get("ORCID")
        names = {a["name"]} | {re.sub(r"\s+\d{4}$", "", d) for d in ext.get("DBLP", [])}
        slugs = {slugify(n) for n in names}
        ov["s2_with_orcid"] += bool(o)
        hit_orcid = bool(o and o in orcid2pid)
        ov["orcid_match"] += hit_orcid
        hit_all = any(s in slug_all for s in slugs)
        hit_main = any(s in slug_main for s in slugs)
        ov["name_match_any_anthology"] += hit_all
        ov["name_match_main_2023_2025"] += hit_main
        ov["orcid_or_name_match_any"] += hit_orcid or hit_all
        ov["name_match_ambiguous_any"] += any(len(slug_all.get(s, ())) > 1 for s in slugs)
        if hit_all and len(examples) < 15:
            examples.append({"s2_name": a["name"], "anthology_ids": sorted(set().union(*(slug_all.get(s, set()) for s in slugs)))[:5]})

    n_verified = sum(not pid.endswith("/unverified") for pid in persons)
    summary = {
        "source": "github.com/acl-org/acl-anthology (master tarball)",
        "repo_meta": meta,
        "xml_files": len(xmls),
        "people_json_explicit_persons": len(people),
        "people_json_field_counts": dict(Counter(k for v in people.values() for k in v)),
        "persons_total_resolved": len(persons),
        "persons_total_verified_ids": n_verified,
        "persons_main_venues_2023_2025": len(main_ids),
        "persons_main_venues_2023_2025_with_2plus_main_papers": sum(persons[p]["main_papers"] >= 2 for p in main_ids),
        "author_mention_stats": dict(mentions),
        "sample": "1,000 random persons with >=1 paper at a main venue 2023-2025",
        "sample_fill_rates": fill,
        "sample_paper_count_distribution": {
            "1": sum(r["paper_count"] == 1 for r in sample), "2-9": sum(2 <= r["paper_count"] < 10 for r in sample),
            "10+": sum(r["paper_count"] >= 10 for r in sample)},
        "overlap_s2": {"s2_sample_size": len(s2), **dict(ov), "examples": examples,
                       "method": "ORCID equality; else slug(S2 name or DBLP name without 4-digit suffix) "
                                 "equals slug of any Anthology name variant"},
        "runtime_seconds": None,
    }
    by_year = defaultdict(lambda: [0, 0])
    for fname, blob in xmls.items():
        y = fname[:4] if "." in fname[:-4] else str(2000 + int(fname[1:3])) if int(fname[1:3]) < 60 else "old"
        if y.isdigit() and int(y) >= 2015:
            for a in etree.fromstring(blob).iter("author"):
                by_year[y][0] += 1
                by_year[y][1] += a.find("affiliation") is not None
    summary["author_mentions_with_affiliation_by_year"] = {y: round(v[1] / v[0], 3) for y, v in sorted(by_year.items())}
    summary["runtime_seconds"] = round(time.time() - t0, 1)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
