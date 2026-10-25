"""DBLP -> integrated schema.

Reads the DBLP XML dump (https://dblp.org/xml/dblp.xml.gz, ~1.1 GB, CC0) from data/dblp/ and
downloads it there if it is missing. The search API and the person pages sit behind a bot check,
so the dump is the only access path. Three streaming passes:

  1. count each author name's papers at the 12 AI conferences (AI_VENUES) and in the 12 AI
     journals (AI_JOURNALS)
  2. keep the person records (<www key="homepages/...">, no disambiguation pages) whose names
     together have >= --min-ai-papers AI papers
  3. collect the works of these persons: every record listing one of their names as <author>

Mapping
    source_id               DBLP person id ("56/953", from key="homepages/56/953")
    name                    first <author> of the person record, homonym number removed
    name_variants           the other <author> names of the person record
    orcid                   orcid of the person record, else the most frequent one on its publications
    current_affiliation     first <note type="affiliation"> without label (labelled notes are history)
    country                 null (not in DBLP)
    homepage                first <url> that is no known profile site (Scholar, ORCID, Wikidata, ...)
    paper_count             number of works
    first/last_publication_year   min/max year of the works
    citation_count, h_index null (not in DBLP)
    works                   title, DOI (from <ee>), year, venue (<booktitle> or <journal>,
                            else <school> or <publisher>)

    uv run dblp-to-unified                    # data/unified/dblp.jsonl, ~6 min
    uv run dblp-to-unified --min-ai-papers 5
"""

import argparse
import gzip
import shutil
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from lxml import etree

from wdi import DATA
from wdi.schema import Writer, bare_doi, bare_orcid, clean_name, print_profile, record, variants

DUMP_URL = "https://dblp.org/xml/dblp.xml.gz"
DTD_URL = "https://dblp.org/xml/dblp.dtd"
DUMP_DIR = DATA / "dblp"

# DBLP key prefixes of the 12 AI conferences (the CSRankings AI areas)
AI_VENUES = ("aaai", "ijcai", "cvpr", "eccv", "iccv", "icml", "iclr", "kdd", "nips", "acl", "emnlp", "naacl")
AI_PREFIXES = tuple(f"conf/{v}/" for v in AI_VENUES)
# DBLP keys of the three highest-ranked journals in each Google Scholar Metrics subcategory that matches
# a CSRankings AI area (top-20 lists accessed 2026-10-18; conferences and workshops skipped).
# CSRankings counts no journals.
AI_JOURNALS = {
    "Artificial Intelligence": ("eswa", "tnn", "tcyb"),        # Expert Syst. Appl., IEEE TNNLS, IEEE Trans. Cybern.
    "Computer Vision & Pattern Recognition": ("pami", "tip", "mia"),  # IEEE TPAMI, IEEE TIP, Medical Image Anal.
    "Computational Linguistics": ("tacl", "csl", "coling"),     # TACL, Comput. Speech Lang., Comput. Linguistics
    "Data Mining & Analysis": ("tkde", "jbd", "widm"),          # IEEE TKDE, J. Big Data, WIREs Data Min. Knowl. Discov.
}
JOURNAL_PREFIXES = tuple(f"journals/{j}/" for js in AI_JOURNALS.values() for j in js)
TAGS = ("article", "inproceedings", "proceedings", "book", "incollection", "phdthesis", "mastersthesis", "data", "www")
VENUE_TAGS = ("booktitle", "journal", "school", "publisher")
PROFILE_SITES = ("orcid.org", "scholar.google", "wikidata.org", "wikipedia.org", "twitter.com", "x.com/",
                 "github.com", "linkedin.com", "openreview.net", "dl.acm.org", "researchgate.net", "mathgenealogy.org")
UA = {"User-Agent": "uni-mannheim-ie670-student-project (dump download)"}


def download(dump_dir: Path) -> Path:
    dump_dir.mkdir(parents=True, exist_ok=True)
    for url in (DTD_URL, DUMP_URL):
        target = dump_dir / url.rsplit("/", 1)[-1]
        if target.exists():
            continue
        print(f"downloading {url} ...", flush=True)
        part = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        part.rename(target)
    return dump_dir / "dblp.xml.gz"


def records(dump: Path):
    """Yield (tag, element) for every top-level record of the dump, freeing memory as it goes."""
    class DtdResolver(etree.Resolver):  # the DTD defines the &uuml; etc. entities
        def resolve(self, url, pubid, context):
            return self.resolve_filename(str(dump.parent / "dblp.dtd"), context) if url.endswith("dblp.dtd") else None

    opener = gzip.open if dump.suffix == ".gz" else open
    ctx = etree.iterparse(opener(dump, "rb"), events=("end",), tag=TAGS, load_dtd=True,
                          resolve_entities=True, huge_tree=True)
    ctx.resolvers.add(DtdResolver())
    for _, el in ctx:
        if el.getparent() is not None and el.getparent().tag != "dblp":
            continue
        yield el.tag, el
        el.clear()
        while el.getprevious() is not None:
            del el.getparent()[0]


def text(el) -> str | None:
    """Element text with inline markup (<i>, <sub>, ...) flattened and a final '.' removed."""
    t = " ".join("".join(el.itertext()).split()) if el is not None else ""
    return t.rstrip(".") or None


def parse_person(el) -> dict:
    names = [a.text for a in el.iterfind("author") if a.text]
    orcid = next((a.get("orcid") for a in el.iterfind("author") if a.get("orcid")), None)
    affiliation = next((n.text for n in el.iterfind("note")
                        if n.get("type") == "affiliation" and not n.get("label") and n.text), None)
    homepage = next((u.text for u in el.iterfind("url") if u.text and u.get("type") != "archive"
                     and not any(s in u.text for s in PROFILE_SITES)), None)
    return {"id": el.get("key").removeprefix("homepages/"), "names": names, "orcid": orcid,
            "affiliation": affiliation, "homepage": homepage}


def is_ai_paper(tag: str, key: str) -> bool:
    return ((tag == "inproceedings" and key.startswith(AI_PREFIXES))
            or (tag == "article" and key.startswith(JOURNAL_PREFIXES)))


def ai_paper_counts(dump: Path) -> Counter:
    ai = Counter()
    for tag, el in records(dump):
        if is_ai_paper(tag, el.get("key", "")):
            ai.update(a.text for a in el.iterfind("author"))
    return ai


def ai_persons(dump: Path, ai: Counter, min_ai_papers: int) -> list[dict]:
    persons = []
    for tag, el in records(dump):
        if tag != "www" or not el.get("key", "").startswith("homepages/") or el.get("publtype") == "disambiguation":
            continue
        names = [a.text for a in el.iterfind("author")]
        if sum(ai[n] for n in names) >= min_ai_papers:
            persons.append(parse_person(el))
    return persons


def works_by_name(dump: Path, names: set[str]) -> tuple[dict, dict]:
    works, orcids = defaultdict(list), defaultdict(Counter)
    for tag, el in records(dump):
        if tag == "www":
            continue
        authors = [a for a in el.iterfind("author") if a.text in names]
        if not authors:
            continue
        year = el.findtext("year")
        work = {"title": text(el.find("title")),
                "doi": next((d for d in (bare_doi(e.text) for e in el.iterfind("ee")) if d), None),
                "year": int(year) if year and year.isdigit() else None,
                "venue": next((v for v in (text(el.find(t)) for t in VENUE_TAGS) if v), None)}
        for a in authors:
            works[a.text].append(work)
            if a.get("orcid"):
                orcids[a.text][a.get("orcid")] += 1
    return works, orcids


def to_unified(p: dict, works: dict, orcids: dict) -> dict:
    ws, seen, oc = [], set(), Counter()
    for n in p["names"]:
        oc.update(orcids.get(n, {}))
        for w in works.get(n, []):
            if id(w) not in seen:  # a paper listing two names of the same person counts once
                seen.add(id(w))
                ws.append(w)
    ws.sort(key=lambda w: (w["year"] or 0, w["title"] or ""))
    years = [w["year"] for w in ws if w["year"]]
    name = clean_name(p["names"][0]) if p["names"] else None
    return record(
        "dblp", p["id"],
        name=name,
        name_variants=variants(name, p["names"][1:]),
        orcid=bare_orcid(p["orcid"]) or (bare_orcid(oc.most_common(1)[0][0]) if oc else None),
        current_affiliation=p["affiliation"],
        homepage=p["homepage"],
        paper_count=len(ws),
        first_publication_year=min(years, default=None),
        last_publication_year=max(years, default=None),
        works=ws,
    )


def convert(dump: Path, min_ai_papers: int = 3, name: str = "dblp", out_dir: Path | None = None) -> dict:
    t0 = time.time()
    ai = ai_paper_counts(dump)
    print(f"pass 1/3: {len(ai):,} names with AI papers ({time.time() - t0:.0f}s)", flush=True)
    persons = ai_persons(dump, ai, min_ai_papers)
    print(f"pass 2/3: {len(persons):,} persons with >= {min_ai_papers} AI papers ({time.time() - t0:.0f}s)", flush=True)
    works, orcids = works_by_name(dump, {n for p in persons for n in p["names"]})
    print(f"pass 3/3: works collected ({time.time() - t0:.0f}s)", flush=True)
    out = Writer(name, **({"out_dir": out_dir} if out_dir else {}))
    for p in persons:
        out.write(to_unified(p, works, orcids))
    return out.close(input=f"{dump.name} ({time.strftime('%Y-%m-%d', time.localtime(dump.stat().st_mtime))})",
                     selection=f">= {min_ai_papers} papers at {', '.join(AI_VENUES)} "
                               f"or in {', '.join(j for js in AI_JOURNALS.values() for j in js)}",
                     runtime_seconds=round(time.time() - t0))


def main() -> None:
    ap = argparse.ArgumentParser(description="DBLP XML dump -> data/unified/<name>.jsonl (integrated schema)")
    ap.add_argument("--dump-dir", type=Path, default=DUMP_DIR, help="folder with dblp.xml.gz and dblp.dtd "
                    "(downloaded there if missing; default data/dblp)")
    ap.add_argument("--min-ai-papers", type=int, default=3, help="papers at the 12 AI conferences and journals (default 3)")
    ap.add_argument("--name", default="dblp", help="output name (default dblp)")
    args = ap.parse_args()
    print_profile(convert(download(args.dump_dir), args.min_ai_papers, args.name))


if __name__ == "__main__":
    main()
