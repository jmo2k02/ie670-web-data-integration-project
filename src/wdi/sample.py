"""Small samples of the full data for the dev lineage (docs/pipeline-design.md, decision 11).

The samples are coordinated through ORCID iDs, so the overlap of DBLP and OpenAlex stays measurable:
  1. dblp_persons: N random AI persons of the DBLP translation (dblp.jsonl), with their ORCID iDs
  2. cut_dblp: their person records and every publication that lists one of their names, cut byte for byte
     out of the dump (like samples/dblp/make_sample.py), so the sample parses like the full dump
  3. openalex_authors: the authors of the OpenAlex export with one of those ORCID iDs, plus N random others
  4. works: the lines of the OpenAlex works file of the sampled authors
  5. orcid_researchers: the researchers of the ORCID export with one of those ORCID iDs, plus N random others
Random choices use a fixed seed: the same inputs and config give the same sample.
"""

import gzip
import html
import json
import random
import re
from pathlib import Path

import ijson

from wdi.openalex import RepairedJson, short
from wdi.orcid import researchers
from wdi.schema import bare_orcid

TAGS = "article|inproceedings|proceedings|book|incollection|phdthesis|mastersthesis|www|data"
RECORD = re.compile(rf"<({TAGS})\s[^>]*>.*?</\1>", re.S)
KEY = re.compile(r'\skey="([^"]*)"')
PERSON = re.compile(r"<(?:author|editor)\b[^>]*>(.*?)</(?:author|editor)>", re.S)
CHUNK = 1 << 24


def reservoir(items, n: int, rng: random.Random) -> list:
    """n random items of an iterable of unknown length, in their original order."""
    picked = []
    for i, item in enumerate(items):
        if i < n:
            picked.append((i, item))
        elif (j := rng.randrange(i + 1)) < n:
            picked[j] = (i, item)
    return [item for _, item in sorted(picked, key=lambda p: p[0])]


def dblp_persons(unified: Path, n: int, seed: int) -> list[dict]:
    """n random persons of a DBLP translation: [{"dblp_id", "name", "orcid"}]."""
    def persons():
        with open(unified, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                yield {"dblp_id": r["source_id"], "name": r["name"], "orcid": r["orcid"]}
    return reservoir(persons(), n, random.Random(seed))


def records(dump: Path):
    """Yield (tag, raw text) of every top-level record of the dump. Latin-1 maps every byte to one character,
    so the text is written back byte for byte, whatever the dump's encoding."""
    buf = ""
    with gzip.open(dump, "rt", encoding="iso-8859-1") as f:
        while chunk := f.read(CHUNK):
            buf += chunk
            end = 0
            for m in RECORD.finditer(buf):
                yield m.group(1), m.group(0)
                end = m.end()
            buf = buf[end:]


def names(rec: str) -> set[str]:
    return {html.unescape(n.strip()) for n in PERSON.findall(rec)}


def cut_dblp(dump: Path, dblp_ids: set[str], out: Path) -> dict:
    """Write the person records of dblp_ids and all publications of their names as a gzipped dump to out.
    Two passes: the person records give the names (with homonym numbers, "Wei Wang 0001"), then the cut."""
    keys = {f"homepages/{i}" for i in dblp_ids}
    wanted = set()
    for tag, rec in records(dump):
        if tag == "www" and KEY.search(rec).group(1) in keys:
            wanted |= names(rec)

    head = []
    with gzip.open(dump, "rt", encoding="iso-8859-1") as f:
        for line in f:
            head.append(line)
            if line.lstrip().startswith("<dblp"):
                break
    found, n = set(), 0
    with open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        gz.write("".join(head).encode("iso-8859-1"))
        for tag, rec in records(dump):
            if tag == "www":
                key = KEY.search(rec).group(1)
                if key not in keys:
                    continue
                found.add(key)
            elif not names(rec) & wanted:
                continue
            gz.write((rec + "\n").encode("iso-8859-1"))
            n += 1
        gz.write(b"</dblp>\n")
    return {"persons": len(found), "records": n - len(found)}


def openalex_authors(export: Path, orcids: set[str], extra: int, seed: int, out: Path) -> dict:
    """Write the authors of the export with one of the ORCID iDs, plus `extra` random others, as a JSON array."""
    matched, seen = [], set()
    rng = random.Random(seed)

    def others():
        with open(export, "rb") as raw:
            for i, r in enumerate(ijson.items(RepairedJson(raw), "item", use_float=True)):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                if bare_orcid(r.get("orcid")) in orcids:
                    matched.append((i, r))
                else:
                    yield i, r

    picked = reservoir(others(), extra, rng)
    authors = [r for _, r in sorted(matched + picked, key=lambda p: p[0])]
    out.write_text(json.dumps(authors, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"authors": len(authors), "matched_by_orcid": len(matched), "random_authors": len(picked)}


def author_ids(export: Path) -> set[str]:
    with open(export, "rb") as raw:
        return {short(r["id"]) for r in ijson.items(RepairedJson(raw), "item", use_float=True)}


def works(works_file: Path, ids: set[str], out: Path) -> dict:
    """Write the lines of a works file (wdi.openalex_works) of the given author ids."""
    authors = n = 0
    with open(works_file, encoding="utf-8") as f, open(out, "w", encoding="utf-8") as o:
        for line in f:
            r = json.loads(line)
            if r["author_id"] in ids:
                o.write(line)
                authors += 1
                n += len(r["works"])
    return {"authors": authors, "works": n}

def orcid_researchers(export: Path, orcids: set[str], extra: int, seed: int, out: Path) -> dict:
    """Write the researchers of the ORCID export with one of the iDs, plus `extra` random others, as a JSON array.
    Streams the export (it is large) and keeps the raw records, so the dev translation sees what prod sees."""
    matched, seen = [], set()

    def others():
        for i, r in enumerate(researchers(export)):
            key = bare_orcid(r.get("orcid"))
            if key and key in seen:
                continue
            seen.add(key)
            if key in orcids:
                matched.append((i, r))
            else:
                yield i, r

    picked = reservoir(others(), extra, random.Random(seed))
    recs = [r for _, r in sorted(matched + picked, key=lambda p: p[0])]
    out.write_text(json.dumps(recs, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"researchers": len(recs), "matched_by_orcid": len(matched), "random_researchers": len(picked)}