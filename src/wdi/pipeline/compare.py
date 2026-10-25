"""Comparison report of two or more versions of one dataset (Markdown, shown in the Dagster UI).

Every version is compared with the first one: config values that differ, input versions, metrics with
deltas, and, for datasets with records, which records were added, removed or changed.
"""

import hashlib
import json

from wdi.pipeline.registry import Version

SAMPLES = 10


def flatten(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and v:
            out.update(flatten(v, key + "."))
        else:
            out[key] = v
    return out


def short(value, width: int = 60) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text if len(text) <= width else text[: width - 1] + "…"


def number(v) -> str:
    if isinstance(v, float):
        return f"{v:,.3f}".rstrip("0").rstrip(".")
    return f"{v:,}" if isinstance(v, int) else short(v)


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |" for r in rows]
    return "\n".join(lines)


def records(path, key: str) -> tuple[dict, dict]:
    """{key: hash of the record}, {key: name} of a JSON Lines file."""
    hashes, names = {}, {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            hashes[r[key]] = hashlib.md5(line.encode()).hexdigest()
            names[r[key]] = r.get("name") or ""
    return hashes, names


def record_section(base: Version, other: Version, base_file, other_file, key: str) -> str:
    a, an = records(base_file, key)
    b, bn = records(other_file, key)
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    out = [table(["records", "count"], [["only in " + base.id, f"{len(removed):,}"],
                                        ["only in " + other.id, f"{len(added):,}"],
                                        ["in both, changed", f"{len(changed):,}"],
                                        ["in both, identical", f"{len(set(a) & set(b)) - len(changed):,}"]])]
    for title, keys, names in (("Only in " + other.id, added, bn), ("Only in " + base.id, removed, an),
                               ("Changed", changed, bn)):
        if keys:
            out.append(f"\n{title} (first {min(SAMPLES, len(keys))}): "
                       + ", ".join(f"`{k}` {names.get(k, '')}".strip() for k in keys[:SAMPLES]))
    return "\n".join(out)


def report(versions: list[Version], record_files: list | None = None, key: str | None = None) -> str:
    base, others = versions[0], versions[1:]
    ids = [v.id for v in versions]
    out = [f"# Comparison of `{base.asset}`", "",
           table(["", *ids], [
               ["made by", *[v.created_by for v in versions]],
               ["made at", *[f"{v.created_at:%Y-%m-%d %H:%M}" for v in versions]],
               ["git commit", *[(v.git.get("commit") or "–")[:10] + (" *" if v.git.get("dirty") else "")
                                for v in versions]],
               ["kind", *[v.kind for v in versions]],
           ]), "", "`*` = uncommitted code changes", ""]

    configs = [flatten(v.config) for v in versions]
    keys = sorted({k for c in configs for k in c})
    diff = [[f"`{k}`", *[short(c.get(k, "–")) for c in configs]] for k in keys
            if len({json.dumps(c.get(k), sort_keys=True) for c in configs}) > 1]
    out += ["## Config", "", table(["setting", *ids], diff) if diff else "Identical config.", ""]

    inputs = sorted({a for v in versions for a in v.inputs})
    rows = [[f"`{a}`", *[f"`{v.inputs.get(a, '–')}`" for v in versions]] for a in inputs
            if len({v.inputs.get(a) for v in versions}) > 1]
    out += ["## Input versions", "", table(["input", *ids], rows) if rows else "Same input versions.", ""]

    metrics = sorted({k for v in versions for k in v.metrics})
    rows = []
    for k in metrics:
        vals = [v.metrics.get(k) for v in versions]
        cells = [number(vals[0]) if vals[0] is not None else "–"]
        for val in vals[1:]:
            if isinstance(val, (int, float)) and isinstance(vals[0], (int, float)) and val != vals[0]:
                cells.append(f"{number(val)} ({'+' if val > vals[0] else ''}{number(val - vals[0])})")
            else:
                cells.append(number(val) if val is not None else "–")
        rows.append([f"`{k}`", *cells])
    out += ["## Metrics", "", table(["metric", *ids], rows) if rows else "No metrics.", ""]

    if record_files and key:
        out += ["## Records", ""]
        for other, f in zip(others, record_files[1:]):
            out += [f"### {base.id} → {other.id}", "", record_section(base, other, record_files[0], f, key), ""]
    return "\n".join(out)


def compare(store, dataset, versions: list[Version]) -> str:
    """The report of versions of a dataset (a Stage or Source), with record differences if it has records."""
    files = [store.fetch(v, dataset.records[0]) for v in versions] if dataset.records else None
    return report(versions, files, dataset.records[1] if dataset.records else None)
