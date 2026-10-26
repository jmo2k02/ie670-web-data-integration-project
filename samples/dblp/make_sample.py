"""Cut a raw-XML sample out of the DBLP dump for schema matching.

Takes the 300 persons of ai_person_sample.json (next to this script) and copies,
byte for byte, from the dump:
  - their person records (<www key="homepages/<dblp_id>">)
  - every publication record that lists one of their names as <author> or <editor>
Records are cut at the text level, so attributes, entities (&uuml; ...) and element order stay
exactly as in dblp.xml. The output keeps the dump's XML declaration (ISO-8859-1) and DOCTYPE;
dblp.dtd is copied next to it, so it parses like the full dump (lxml: load_dtd=True).

The dump is read from DBLP_CACHE_DIR (default data/dblp, where `uv run dblp-to-unified` puts it).
Writes dblp_sample.xml and dblp.dtd next to this script. Takes ~5 min.

    uv run samples/dblp/make_sample.py
"""

import gzip
import html
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
CACHE = Path(os.environ.get("DBLP_CACHE_DIR") or HERE.parents[1] / "data" / "dblp").expanduser()
SAMPLE = HERE / "ai_person_sample.json"
OUT = HERE

TAGS = "article|inproceedings|proceedings|book|incollection|phdthesis|mastersthesis|www|data"
RECORD = re.compile(rf"<({TAGS})\s[^>]*>.*?</\1>", re.S)
KEY = re.compile(r'\skey="([^"]*)"')
PERSON = re.compile(r"<(?:author|editor)\b[^>]*>(.*?)</(?:author|editor)>", re.S)
CHUNK = 1 << 24


def records(gz: Path):
    """Yield (tag, raw record text) for every top-level record of the dump."""
    buf = ""
    with gzip.open(gz, "rt", encoding="iso-8859-1") as f:
        while chunk := f.read(CHUNK):
            buf += chunk
            end = 0
            for m in RECORD.finditer(buf):
                yield m.group(1), m.group(0)
                end = m.end()
            buf = buf[end:]


def main() -> None:
    persons = json.loads(SAMPLE.read_text())
    keys = {f"homepages/{p['dblp_id']}" for p in persons}
    names = {n for p in persons for n in [p["name"], *p["name_variants"]]}

    head = []
    with gzip.open(CACHE / "dblp.xml.gz", "rt", encoding="iso-8859-1") as f:
        for line in f:
            head.append(line)
            if line.startswith("<dblp>"):
                break

    OUT.mkdir(parents=True, exist_ok=True)
    found, tags = set(), Counter()
    with open(OUT / "dblp_sample.xml", "w", encoding="iso-8859-1") as out:
        out.writelines(head)
        for tag, rec in records(CACHE / "dblp.xml.gz"):
            if tag == "www":
                key = KEY.search(rec).group(1)
                if key not in keys:
                    continue
                found.add(key)
            elif not any(html.unescape(n.strip()) in names for n in PERSON.findall(rec)):
                continue
            out.write(rec + "\n")
            tags[tag] += 1
        out.write("</dblp>\n")
    shutil.copy(CACHE / "dblp.dtd", OUT / "dblp.dtd")
    print(f"person records {len(found)}/{len(keys)}; records by tag: {dict(tags)}")
    if keys - found:
        print("missing:", sorted(keys - found))


if __name__ == "__main__":
    main()
