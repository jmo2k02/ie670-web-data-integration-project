"""Every version of every dataset, for notebooks. Reads the shared history (Postgres) and the bucket, with the
settings of .env; files are downloaded once into data/.versions/ (versions never change).

    from wdi.core import datasets as ds

    ds.datasets("prod")                             # every dataset of an environment: files, official, newest
    ds.official()                                   # the official version of every dataset
    ds.versions("dblp_unified")                     # all versions: who, when, commit, config, metrics
    df = ds.load("dblp_unified")                    # the official prod version, as a DataFrame
    df = ds.load("dblp_unified", env="dev")         # the official dev version (small samples)
    df = ds.load("dblp_unified", env="dev", latest=True)         # the newest version, official or not
    df = ds.load("prod/dblp_unified@20261025-140312-5b2d9d49")   # one exact version
    df = ds.load("overlap", run="<Dagster run id>")              # what a run made or reused
    df = ds.load("dblp_unified", columns=["source_id", "name", "orcid"])   # only some fields (less memory)
    ds.load("overlap")                              # a JSON object: dict; a JSON array: DataFrame
    ds.path("dblp_dump", "dblp.xml.gz")             # local path of any file, e.g. to stream it
    ds.compare("prod/overlap@…", "prod/overlap@…")  # the compare_versions report

A dataset is named by its short name ("dblp_unified", in `env`) or full name ("dev/dblp_unified").
"""

import json
from pathlib import Path

import ijson
import pandas as pd

from wdi.pipeline.registry import Version


def _env():
    from wdi.pipeline.stages import env
    return env()


def _datasets() -> dict:
    from wdi.pipeline.assets import DATASETS
    return DATASETS


def _name(dataset: str, env: str) -> str:
    from wdi.pipeline.stages import full_name
    name = full_name(dataset, env)
    if name not in _datasets():
        raise KeyError(f"no dataset {name!r}; datasets: {', '.join(sorted(_datasets()))}")
    return name


def version(ref: str, env: str = "prod", run: str | None = None, latest: bool = False) -> Version:
    """A version: by id ("prod/overlap@…"), or of a dataset: the official one, the newest one (latest), or the
    one a run made or reused."""
    reg = _env()[1]
    if "@" in ref:
        vid = ref
    else:
        name = _name(ref, env)
        if run:
            vid = reg.run_output(run, name)
        elif latest:
            vid = next((v.id for v in reg.versions(name, 1)), None)
        else:
            vid = reg.official(name)
        if vid is None:
            raise LookupError(f"{name} has no version from run {run}" if run else f"{name} has no versions yet"
                              if latest else f"{name} has no official version yet; latest=True loads the newest, "
                                             f"ds.versions({ref!r}, env={env!r}) lists all")
    v = reg.get(vid)
    if v is None:
        raise LookupError(f"no version {vid}")
    return v


def _file(v: Version, file: str | None) -> str:
    if file:
        if file not in v.files:
            raise KeyError(f"{v.id} has no file {file!r}; files: {', '.join(v.files)}")
        return file
    ds = _datasets().get(v.asset)
    if ds and ds.records:
        return ds.records[0]
    data = [f for f in v.files if f.endswith((".jsonl", ".json"))]
    if len(v.files) == 1 or len(data) == 1:
        return data[0] if data else next(iter(v.files))
    raise ValueError(f"{v.id} has several files, pick one with file=: {', '.join(v.files)}")


def path(ref: str, file: str | None = None, env: str = "prod", run: str | None = None,
         latest: bool = False) -> Path:
    """Local path of a file of a version (downloaded on first use)."""
    v = version(ref, env, run, latest)
    return _env()[0].fetch(v, _file(v, file))


def _records(p: Path, name: str):
    """The records of a JSON Lines file or of a JSON array (also the broken arrays of some OpenAlex exports)."""
    if name.endswith(".jsonl"):
        with open(p, encoding="utf-8") as f:
            yield from map(json.loads, f)
    else:
        from wdi.translation.openalex import RepairedJson
        with open(p, "rb") as raw:
            yield from ijson.items(RepairedJson(raw), "item", use_float=True)


def _is_array(p: Path) -> bool:
    with open(p, "rb") as f:
        while (c := f.read(1)) and c.isspace():
            pass
    return c == b"["


def load(ref: str, file: str | None = None, env: str = "prod", run: str | None = None, latest: bool = False,
         columns: list[str] | None = None, nrows: int | None = None) -> pd.DataFrame | dict | Path:
    """A file of a version: JSON Lines and JSON arrays as a DataFrame (attrs["version"] = the version id), a JSON
    object as dict, anything else as its local path. columns: keep only these fields; nrows: only the first rows."""
    v = version(ref, env, run, latest)
    name = _file(v, file)
    p = _env()[0].fetch(v, name)
    if name.endswith(".jsonl") or (name.endswith(".json") and _is_array(p)):
        rows = []
        for r in _records(p, name):
            if nrows is not None and len(rows) >= nrows:
                break
            rows.append({c: r.get(c) for c in columns} if columns else r)
        df = pd.DataFrame(rows, columns=columns).convert_dtypes()
        df.attrs["version"] = v.id
        return df
    if name.endswith(".json"):
        return json.loads(p.read_text(encoding="utf-8"))
    return p


def datasets(env: str = "prod") -> pd.DataFrame:
    """Every dataset of an environment: its files, its official and its newest version."""
    reg = _env()[1]
    official = {a: r["version_id"] for a, r in reg.all_official().items()}
    rows = [{"dataset": n, "kind": type(d).__name__.lower(), "files": list(d.outputs),
             "official": official.get(n), "newest": next((v.id for v in reg.versions(n, 1)), None)}
            for n, d in _datasets().items() if d.env == env]
    return pd.DataFrame(rows).set_index("dataset")


def versions(dataset: str, env: str = "prod", limit: int = 100) -> pd.DataFrame:
    """All versions of a dataset, newest first: who made them, when, from which commit, inputs, config, and
    one column per metric."""
    store, reg = _env()
    name = _name(dataset, env)
    official = reg.official(name)
    rows = [{"version": v.id, "official": v.id == official, "created_at": v.created_at,
             "created_by": v.created_by, "commit": (v.git.get("commit") or "")[:10], "dirty": bool(v.git.get("dirty")),
             "run_id": v.run_id, "inputs": v.inputs, "config": v.config, "note": v.note, **v.metrics}
            for v in reg.versions(name, limit)]
    return pd.DataFrame(rows).set_index("version") if rows else pd.DataFrame()


def official(env: str | None = None) -> pd.DataFrame:
    """The official version of every dataset (of one environment, or of both)."""
    rows = [{"dataset": a, "version": r["version_id"], "promoted_by": r["promoted_by"],
             "promoted_at": r["promoted_at"]}
            for a, r in _env()[1].all_official().items() if env is None or a.startswith(f"{env}/")]
    return pd.DataFrame(rows, columns=["dataset", "version", "promoted_by", "promoted_at"]).set_index("dataset")


def compare(*refs: str, env: str = "prod"):
    """The compare_versions report of two or more versions of one dataset (shown as Markdown in Jupyter)."""
    from wdi.pipeline.compare import compare as report
    vs = [version(r, env) for r in refs]
    if len(vs) < 2 or len({v.asset for v in vs}) > 1:
        raise ValueError("give two or more versions of the same dataset")
    text = report(_env()[0], _datasets()[vs[0].asset], vs)
    try:
        from IPython.display import Markdown
        return Markdown(text)
    except ImportError:
        return text
