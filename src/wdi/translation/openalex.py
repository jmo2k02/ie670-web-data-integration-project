"""OpenAlex author export -> integrated schema.

Works for every export of the team (all_authors_by_subfield.json, openalex_ai_authors7.json, a new
/authors API pull, ...): all are JSON arrays of /authors API records with the same fields. The file
is streamed, so its size does not matter. all_authors_by_subfield.json is not valid JSON (its array
closes after 299 MB and the remaining records follow without "["); that join is repaired while
reading. Records are de-duplicated by OpenAlex id.

Mapping
    source_id               short OpenAlex id ("A5023888391")
    name                    display_name
    name_variants           display_name_alternatives, "Last, First" flipped to "First Last";
                            entries with ";" (author lists, ORCID strings) dropped
    orcid                   orcid (bare iD)
    current_affiliation     first last_known_institutions[].display_name
    country                 its country_code
    homepage                null (not in OpenAlex)
    paper_count             works_count
    first/last_publication_year   min/max year in counts_by_year with works_count > 0
    citation_count          cited_by_count
    h_index                 summary_stats.h_index
    works                   null: author exports contain no works

    uv run openalex-to-unified openalex_ai_authors7.json
    uv run openalex-to-unified all_authors_by_subfield.json --min-ai-share 0.2   # seed of the abstract
"""

import argparse
import json
import os
import re
import time
from collections import Counter
from pathlib import Path

import ijson

from wdi.core.schema import Writer, bare_orcid, print_profile, record, variants
from wdi.core.settings import load_pipeline_config

AI_SUBFIELDS = set(load_pipeline_config().openalex.ai_subfields)  # see config.yaml


class RepairedJson:
    """File wrapper that turns a closed array followed by more records (`] {`) into `, {`."""

    BAD = re.compile(rb"\]\s*\{")

    def __init__(self, f, chunk: int = 1 << 24):
        self.f, self.chunk, self.tail = f, chunk, b""

    def read(self, size: int = -1) -> bytes:
        if size == 0:  # ijson probes with read(0)
            return b""
        while True:
            data = self.f.read(self.chunk)
            buf = self.tail + data
            if not data:
                self.tail = b""
                return buf
            buf = self.BAD.sub(b", {", buf)
            m = re.search(rb"\]\s*$", buf)  # hold back a trailing "]": its "{" may come with the next chunk
            self.tail, buf = (buf[m.start():], buf[:m.start()]) if m else (b"", buf)
            if buf:
                return buf


def short(url: str | None) -> str | None:
    return url.rsplit("/", 1)[-1] if url else None


def ai_share(r: dict, subfields=AI_SUBFIELDS) -> float:
    """Share of the author's topic counts in AI or Computer Vision, rounded to 3 decimals."""
    counts = Counter()
    for t in r.get("topics") or []:
        counts[(t.get("subfield") or {}).get("display_name")] += int(t.get("count") or 0)
    return round(sum(c for s, c in counts.items() if s in subfields) / (sum(counts.values()) or 1), 3)


def flip(name: str) -> str:
    last, comma, first = name.partition(",")
    return f"{first.strip()} {last.strip()}" if comma else name


def works_index(path: Path) -> dict[str, int]:
    """{author id: byte offset of its line} of a works file (wdi.openalex_works), to read one author's works."""
    index, offset = {}, 0
    with open(path, "rb") as f:
        for line in f:
            index[json.loads(line)["author_id"]] = offset
            offset += len(line)
    return index


def read_works(f, index: dict[str, int], author_id: str) -> list[dict] | None:
    """The author's works in the integrated schema ({title, doi, year, venue}); None if not fetched."""
    if author_id not in index:
        return None
    f.seek(index[author_id])
    return [{k: w[k] for k in ("title", "doi", "year", "venue")} for w in json.loads(f.readline())["works"]]


def to_unified(r: dict, works: list[dict] | None = None) -> dict:
    name = " ".join((r.get("display_name") or "").split())
    inst = (r.get("last_known_institutions") or [None])[0] or {}
    years = [y["year"] for y in r.get("counts_by_year") or [] if y.get("works_count")]
    country = inst.get("country_code")
    return record(
        "openalex", short(r["id"]),
        name=name,
        name_variants=variants(name, [flip(a) for a in r.get("display_name_alternatives") or [] if ";" not in a]),
        orcid=bare_orcid(r.get("orcid")),
        current_affiliation=inst.get("display_name"),
        country=country.upper() if country else None,
        paper_count=r.get("works_count"),
        first_publication_year=min(years, default=None),
        last_publication_year=max(years, default=None),
        citation_count=r.get("cited_by_count"),
        h_index=(r.get("summary_stats") or {}).get("h_index"),
        works=works,
    )


def convert(path: Path, min_ai_share: float = 0.0, name: str = "openalex", out_dir: Path | None = None,
            subfields=AI_SUBFIELDS, works: Path | None = None) -> dict:
    """works: the works of the authors (wdi.openalex_works); without it, `works` stays null."""
    t0 = time.time()
    out = Writer(name, **({"out_dir": out_dir} if out_dir else {}))
    seen, read, skipped = set(), 0, Counter()
    index = works_index(works) if works else {}
    with open(path, "rb") as raw, open(works or os.devnull, "rb") as wf:
        for r in ijson.items(RepairedJson(raw), "item", use_float=True):
            read += 1
            if r["id"] in seen:
                skipped["duplicate id"] += 1
            elif min_ai_share and ai_share(r, set(subfields)) < min_ai_share:
                skipped[f"AI share < {min_ai_share}"] += 1
            else:
                out.write(to_unified(r, read_works(wf, index, short(r["id"])) if works else None))
            seen.add(r["id"])
    return out.close(input=path.name, selection=f"AI + CV topic share >= {min_ai_share}" if min_ai_share else "all",
                     read=read, skipped=dict(skipped), works_input=works.name if works else None,
                     runtime_seconds=round(time.time() - t0))


def main() -> None:
    ap = argparse.ArgumentParser(description="OpenAlex author export -> data/unified/<name>.jsonl (integrated schema)")
    ap.add_argument("input", type=Path, help="OpenAlex author export (JSON array)")
    ap.add_argument("--min-ai-share", type=float, default=load_pipeline_config().openalex.min_ai_share,
                    help="keep authors with at least this share of topics in the AI subfields of config.yaml "
                         "(abstract seed: 0.2; default: config.yaml)")
    ap.add_argument("--name", default="openalex", help="output name (default openalex)")
    args = ap.parse_args()
    print_profile(convert(args.input, args.min_ai_share, args.name))


if __name__ == "__main__":
    main()
