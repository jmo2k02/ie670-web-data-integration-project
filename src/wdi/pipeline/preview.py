"""The record preview of a version: its first records, shown in the Dagster UI ("record preview").

A stage may return its own record_preview metric (openalex_recent_unified does); every other stage and source gets
one from its files: the first records of its records file, else of its first output that can be read. Long lists are
cut to their first items and long strings shortened, so the preview stays small.

Versions made before previews existed get theirs when they are next reused (fill()): from the first HEAD_BYTES of
their files in the bucket, not the whole files.
"""

import csv
import gzip
import itertools
import json
import math
import tempfile
from pathlib import Path

import ijson
import pyarrow.parquet as pq

from wdi.pipeline.registry import Registry, Version

RECORDS = 3  # records per preview
ITEMS = 3  # items kept of a list, e.g. the works of a researcher
CHARS = 300  # characters kept of a string
LINES = 15  # lines kept of a text file without records (the XML dump)
HEAD_BYTES = 8 << 20  # read of a file in the bucket for its preview; a JSON Lines record can be megabytes


def shorten(value):
    """value cut down for the UI: lists to their first ITEMS items and a note how many follow, strings to CHARS."""
    if isinstance(value, dict):
        return {k: shorten(v) for k, v in value.items()}
    if isinstance(value, list):
        head = [shorten(v) for v in value[:ITEMS]]
        return head + [f"... {len(value) - ITEMS} more"] if len(value) > ITEMS else head
    if isinstance(value, str) and len(value) > CHARS:
        return value[:CHARS] + "..."
    return value


def records(path: Path) -> list | None:
    """The first RECORDS records of a JSON Lines, JSON or CSV file (also gzipped) or of a Parquet table (NaN as
    None), the first LINES lines of an XML file; None for other files or a file that cannot be read."""
    name = path.name.removesuffix(".gz")
    opener = gzip.open if path.name.endswith(".gz") else open
    try:
        if name.endswith(".jsonl"):  # the file may be the cut-off start of a bigger one: stop at a broken line
            found = []
            with opener(path, "rt", encoding="utf-8") as f:
                try:
                    for line in itertools.islice((l for l in f if l.strip()), RECORDS):
                        found.append(json.loads(line))
                except (OSError, EOFError, ValueError):
                    pass
            return found or None
        if name.endswith(".csv"):
            with opener(path, "rt", encoding="utf-8", newline="") as f:
                return list(itertools.islice(csv.DictReader(f), RECORDS))
        if name.endswith(".json"):
            with opener(path, "rb") as f:
                start = f.read(1024).lstrip()[:1]
            with opener(path, "rb") as f:
                if start == b"[":  # an export: stream the first records, the rest may be gigabytes
                    return list(itertools.islice(ijson.items(f, "item", use_float=True), RECORDS))
                return [json.load(f)]
        if path.name.endswith(".parquet"):  # the first rows only, never the whole table
            with pq.ParquetFile(path) as table:
                batch = next(table.iter_batches(batch_size=RECORDS), None)
            nan = lambda v: isinstance(v, float) and math.isnan(v)
            return [{k: None if nan(v) else v for k, v in row.items()} for row in batch.to_pylist()] if batch else None
        if name.endswith(".xml"):
            with opener(path, "rt", encoding="utf-8", errors="replace") as f:
                return [line.rstrip("\n")[:CHARS] for line in itertools.islice(f, LINES)]
    except (OSError, EOFError, ValueError, UnicodeDecodeError, ijson.JSONError, ijson.IncompleteJSONError):
        return None
    return None


def preview(paths: dict[str, Path], records_file: str | None = None) -> list | None:
    """The record preview of a version with these files: from records_file if given, else from the first file
    that can be read."""
    names = [records_file] if records_file in paths else []
    for name in [*names, *(n for n in paths if n != records_file)]:
        found = records(paths[name])
        if found:
            return [shorten(r) for r in found]
    return None


def fill(store, reg: Registry, v: Version, outputs, records_file: str | None = None) -> bool:
    """Add a record preview to a version made without one, from the start of its files in the bucket, and save it
    in the registry. Returns whether it added one."""
    if "record_preview" in v.metrics:
        return False
    names = [records_file] if records_file in v.files else []
    names += [n for n in outputs if n in v.files and n != records_file]
    names = [n for n in names if v.files[n].get("size", 1) > 0]  # an empty file has no first byte to read
    with tempfile.TemporaryDirectory() as tmp:
        for name in names:
            head = Path(tmp) / name
            head.write_bytes(store.read_head(v.files[name]["key"], HEAD_BYTES))
            if found := records(head):
                v.metrics = {**v.metrics, "record_preview": [shorten(r) for r in found]}
                reg.update_metrics(v.id, v.metrics)
                return True
    return False
