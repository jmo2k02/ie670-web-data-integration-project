"""DBLP XML dump download from dblp.org."""

import shutil
import urllib.request
from pathlib import Path

from wdi import DATA

DUMP_URL = "https://dblp.org/xml/dblp.xml.gz"
DTD_URL = "https://dblp.org/xml/dblp.dtd"
DUMP_DIR = DATA / "dblp"
UA = {"User-Agent": "uni-mannheim-ie670-student-project (dump download)"}


def download(dump_dir: Path = DUMP_DIR) -> Path:
    """Download dblp.dtd and dblp.xml.gz into dump_dir if missing; returns path to dblp.xml.gz."""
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
