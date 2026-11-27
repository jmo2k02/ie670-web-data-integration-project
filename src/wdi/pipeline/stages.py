"""Stages and sources, and how they become Dagster assets.

A Stage computes datasets in Python. When Dagster materializes it, run_stage
  1. resolves each input to a version: the one this run produced (or reused), else the official one,
  2. computes the fingerprint (hash of the stage's code files, its config, the input version ids),
  3. reuses an existing version with the same fingerprint (from any teammate), unless the code has
     uncommitted changes or the run sets force,
  4. otherwise runs the stage function, uploads its files as a new version and records it.

A Source is a dataset that enters from outside: fetched by its refresh job (from a website or an API,
possibly for the records of an input dataset, like the works of the seed authors), or uploaded with the
register job (a team export, or the output of a MapForce mapping: kind "external"). Sources never run as
part of "Materialize all": fetching happens only when someone starts the refresh job.

Every dataset exists once per environment: prod/<name> works on the full data, dev/<name> on small
samples of it (docs/pipeline-design.md, decision 11). Stages and sources are declared once, with short names;
in_env() makes the dataset of one environment. Inside a stage, short names mean the stage's own environment,
full names (prod/dblp_dump) a dataset of another one.
"""

import ast
import copy
import hashlib
import json
import shutil
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from types import ModuleType

import dagster as dg
from pydantic import Field, create_model

from wdi.core.settings import get_runtime_settings, load_pipeline_config
from wdi.pipeline import preview
from wdi.pipeline.provenance import provenance
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.store import Store, version_key

CODE = Path(__file__).resolve().parents[1]  # src/wdi


def _is_excluded_module(module: str) -> bool:
    return module == "wdi.pipeline" or module.startswith("wdi.pipeline.")


def _module_to_path(module: str, code_root: Path = CODE) -> tuple[Path | None, bool]:
    """Resolve a dotted `wdi` module name to `(source_file, is_package)` below `code_root`.

    Returns `(None, False)` for third-party/stdlib modules or excluded `wdi.pipeline.*` orchestration glue.
    """
    if _is_excluded_module(module):
        return None, False
    if module == "wdi":
        init = code_root / "__init__.py"
        return (init, True) if init.is_file() else (None, False)
    if not module.startswith("wdi."):
        return None, False
    parts = module.split(".")[1:]
    pkg_init = code_root.joinpath(*parts, "__init__.py")
    if pkg_init.is_file():
        return pkg_init, True
    py_file = code_root.joinpath(*parts).with_suffix(".py")
    if py_file.is_file():
        return py_file, False
    return None, False


def _imported_wdi_modules(path: Path, module: str, is_package: bool, code_root: Path = CODE) -> list[str]:
    """Extract all local `wdi.*` modules imported statically from `path` (including relative & function-local)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pkg_parts = module.split(".") if is_package else module.split(".")[:-1]
    found: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if (name == "wdi" or name.startswith("wdi.")) and not _is_excluded_module(name):
                    found.append(name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                if up > len(pkg_parts):
                    continue
                anchor = pkg_parts[: len(pkg_parts) - up]
                rel = node.module.split(".") if node.module else []
                base = ".".join([*anchor, *rel])
            else:
                base = node.module or ""

            if not (base == "wdi" or base.startswith("wdi.")) or _is_excluded_module(base):
                continue

            submodules = []
            for alias in node.names:
                if alias.name == "*":
                    continue
                candidate = f"{base}.{alias.name}"
                sub_path, _ = _module_to_path(candidate, code_root)
                if sub_path is not None:
                    submodules.append(candidate)
            found.extend(submodules)
            # Also include the base module/package itself when it resolves to a file (e.g. symbols imported from
            # a module or a package's __init__.py).
            base_path, _ = _module_to_path(base, code_root)
            if base_path is not None:
                found.append(base)
    return found


def resolve_stage_code(entrypoints: Iterable[str | ModuleType], code_root: Path = CODE) -> list[str]:
    """Statically resolve transitive local `wdi.*` source files reachable from `entrypoints`.

    Excludes `wdi.pipeline.*` orchestration glue. Returns deterministic sorted POSIX paths relative to `code_root`.
    """
    queue: deque[str] = deque()
    for ep in entrypoints:
        name = ep.__name__ if isinstance(ep, ModuleType) else str(ep)
        path, _ = _module_to_path(name, code_root)
        if path is None:
            raise ValueError(f"Unknown or excluded stage entrypoint module: {name!r}")
        queue.append(name)

    visited: set[str] = set()
    files: dict[str, Path] = {}
    while queue:
        mod = queue.popleft()
        if mod in visited or _is_excluded_module(mod):
            continue
        visited.add(mod)
        path, is_pkg = _module_to_path(mod, code_root)
        if path is None:
            continue
        rel = path.relative_to(code_root).as_posix()
        files[rel] = path
        for dep in _imported_wdi_modules(path, mod, is_pkg, code_root):
            if dep not in visited:
                queue.append(dep)
    return sorted(files)


def stage_code_hashes(entrypoints: Iterable[str | ModuleType], code_root: Path = CODE) -> dict[str, str]:
    """Compute `{relative_path: sha256}` for all local `wdi.*` files reachable from `entrypoints`."""
    return {rel: sha256_file(code_root / rel) for rel in resolve_stage_code(entrypoints, code_root)}


def full_name(name: str, env: str) -> str:
    """'dblp_unified' -> 'dev/dblp_unified'; a full name stays as it is."""
    return name if "/" in name else f"{env}/{name}"


def asset_key(name: str) -> dg.AssetKey:
    return dg.AssetKey(name.split("/"))


def op_name(name: str) -> str:
    """Dagster's op name of an asset ('dev/overlap' -> 'dev__overlap'), as the launchpad config uses it."""
    return name.replace("/", "__")


@dataclass
class Stage:
    name: str
    fn: Callable[["StageRun"], dict | None]  # returns metrics
    inputs: list[str]
    outputs: dict[str, str | None]  # file name -> published path below data/ (None: not published)
    entrypoints: list[str] = field(default_factory=list)  # domain `wdi.*` modules fingerprinted via AST
    config: str | None = None  # section of config.yaml; editable per run in the launchpad
    records: tuple[str, str] | None = None  # (JSON Lines file, key field) for record-level comparison
    description: str = ""
    group: str = "2_integrated_schema_and_data_translation"
    # inputs that may be missing: without an official version the stage runs without them (not in run.inputs);
    # once one becomes official, the fingerprint changes and the stage runs again with it
    optional: list[str] = field(default_factory=list)
    # inputs without which the stage makes no version at all (stages reading it then run without it)
    skip_without: list[str] = field(default_factory=list)
    env: str = ""  # set by in_env()
    short: str = ""  # the name without the environment
    metadata: dict = field(default_factory=dict)
    config_defaults: dict = field(default_factory=dict)
    input_overrides: Callable[[Registry, str, dict], dict[str, Version]] | None = None

    @property
    def code(self) -> list[str]:
        return resolve_stage_code(self.entrypoints)


@dataclass
class Source:
    name: str
    outputs: dict[str, str | None]
    description: str = ""
    kind: str = "source"  # "source" (raw data) or "external" (made outside, e.g. by a MapForce mapping)
    refresh: Callable[["StageRun"], dict] | None = None  # writes the files into run.out_dir, returns the origin
    inputs: list[str] = field(default_factory=list)  # datasets the refresh reads (their official versions)
    entrypoints: list[str] = field(default_factory=list)  # domain `wdi.*` modules of the refresh
    config: str | None = None  # section of config.yaml for the refresh job
    records: tuple[str, str] | None = None
    group: str = "1_data_collection_and_profiling"
    env: str = ""
    short: str = ""
    # Optional boundary validation for files registered outside the pipeline; returns config/metrics.
    validate: Callable[[dict[str, Path], dict[str, dict[str, Path]]], dict] | None = None
    metadata: dict = field(default_factory=dict)

    @property
    def code(self) -> list[str]:
        return resolve_stage_code(self.entrypoints)


def in_env(ds: "Stage | Source", env: str):
    """The dataset in one environment: full names, its own lineage groups (the global lineage merges groups of
    the same name across code locations), and the published paths of dev below data/dev/."""
    names = {"inputs": [full_name(a, env) for a in ds.inputs]}
    if isinstance(ds, Stage):
        names |= {k: [full_name(a, env) for a in getattr(ds, k)] for k in ("optional", "skip_without")}
    outputs = {f: p if env == "prod" or p is None else f"{env}/{p}" for f, p in ds.outputs.items()}
    return replace(ds, name=full_name(ds.name, env), env=env, short=ds.name, group=f"{env}_{ds.group}",
                   outputs=outputs, **names)


@dataclass
class StageRun:
    """What a stage or refresh function gets: its inputs, where to write, its config."""
    store: Store
    inputs: dict[str, Version]
    out_dir: Path
    config: dict
    log: object = None
    state_prefix: str | None = None  # refresh jobs: where progress is saved, see save()
    env: str = "prod"

    def version(self, asset: str) -> Version | None:
        """The version of an input ('openalex_works' in this environment, or a full name); None if an optional
        input has none."""
        return self.inputs.get(full_name(asset, self.env))

    def input(self, asset: str, name: str) -> Path:
        """Local path of a file of an input dataset (downloaded on first use, then cached)."""
        return self.store.fetch(self.inputs[full_name(asset, self.env)], name)

    def output(self, name: str) -> Path:
        return self.out_dir / name

    def save(self, name: str, path: Path) -> None:
        """Save a finished part of a long refresh in the bucket. A restart with the same inputs, config and
        code finds it with saved() and continues from there, also when a teammate restarts it."""
        self.store.upload(path, f"{self.state_prefix}/{name}")

    def saved(self, name: str) -> Path | None:
        """Local copy of a part saved by an earlier, interrupted run; None if there is none."""
        key = f"{self.state_prefix}/{name}"
        if not self.store.head(key):
            return None
        return self.store.download(key, self.out_dir / ".saved" / name)

    def join_saved(self, names: list[str], name: str) -> dict:
        """Join saved parts in the bucket into one file there, without downloading them (for outputs too big
        for the disk); the refresh returns it in origin["remote_files"][name]."""
        key = f"{self.state_prefix}/{name}"
        size = self.store.concat([f"{self.state_prefix}/{n}" for n in names], key)
        return {"key": key, "sha256": self.store.sha256(key), "size": size}


@cache
def env() -> tuple[Store, Registry]:
    s = get_runtime_settings()
    return Store(s), Registry(s.pg_conninfo)


def new_version_id(asset: str, run_id: str | None = None) -> str:
    return f"{asset}@{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{(run_id or uuid.uuid4().hex)[:8]}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(code: dict, config: dict, inputs: dict) -> str:
    return hashlib.sha256(json.dumps({"code": code, "config": config, "inputs": inputs},
                                     sort_keys=True).encode()).hexdigest()


def resolve(reg: Registry, asset: str, run_id: str, optional: bool = False) -> Version | None:
    """The version of an input that a stage reads: made or reused in this run, else the official one."""
    vid = reg.run_output(run_id, asset) or reg.official(asset)
    if vid is None and optional:
        return None
    if vid is None:
        env_name, short = asset.split("/", 1)
        how = (f"promote one of its versions (promote_version in the {env_name} code location, version: {short})"
               if reg.versions(asset, 1) else f"materialize it ({env_name} run_pipeline), then promote it")
        raise dg.Failure(f"No version of '{asset}' to read: it has no official version and this run did not make "
                         f"one. To make one official, {how}.")
    return reg.get(vid)


def upload_version(store: Store, v: Version, paths: dict[str, Path], diff: str = "",
                   in_bucket: dict[str, str] | None = None, remote: dict[str, dict] | None = None) -> None:
    """Upload the files of a new version, then its record (version.json, config.yaml, code.diff).
    in_bucket: {file name: full key} of files already in the bucket, copied server-side instead of uploaded.
    remote: {file name: {"key", "size"}} of files only in the bucket (key below the prefix), copied server-side."""
    d = v.dir
    for name, f in (remote or {}).items():
        key = version_key(v.asset, d, name)
        store.copy(f["key"], key)
        v.files[name] = {"key": key, "size": f["size"]}
    for name, path in paths.items():
        key = version_key(v.asset, d, name)
        if in_bucket and name in in_bucket:
            store.copy(in_bucket[name], key, absolute_src=True)
        else:
            store.upload(path, key)
        v.files[name] = {"key": key, "size": path.stat().st_size}
    if diff:
        store.put_text(version_key(v.asset, d, "code.diff"), diff)
    store.put_text(version_key(v.asset, d, "config.yaml"), json.dumps(v.config, indent=2, ensure_ascii=False))
    store.put_json(version_key(v.asset, d, "version.json"), v.record())


def metadata(store: Store, v: Version, reused: bool = False) -> dict:
    """What the Dagster UI shows for a materialization; numeric metrics are plotted over time."""
    commit = (v.git.get("commit") or "none")[:10] + (" (uncommitted changes)" if v.git.get("dirty") else "")
    md = {
        "version": dg.MetadataValue.text(v.id),
        "status": dg.MetadataValue.text(f"reused (made {v.created_at:%Y-%m-%d %H:%M} by {v.created_by})"
                                        if reused else "computed"),
        "made by": dg.MetadataValue.text(v.created_by),
        "git commit": dg.MetadataValue.text(commit),
        "inputs": dg.MetadataValue.md("\n".join(f"- `{a}`: `{i}`" for a, i in v.inputs.items()) or "none"),
    }
    for k, val in v.metrics.items():
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            md[k] = val
    if 'record_preview' in v.metrics:
        md['record preview'] = dg.MetadataValue.json(v.metrics['record_preview'])
    md["config"] = dg.MetadataValue.json(v.config)
    md["location"] = dg.MetadataValue.text(store.url(f"versions/{v.asset}/{v.dir}/"))
    return md


def run_stage(stage: Stage, context: dg.AssetExecutionContext, cfg: dict) -> dg.MaterializeResult:
    store, reg = env()
    s = get_runtime_settings()
    force = cfg.pop("force", False)
    run_id = context.run.run_id
    overrides = stage.input_overrides(reg, stage.env, cfg) if stage.input_overrides else {}
    resolved = {a: overrides[a] if a in overrides else
                resolve(reg, a, run_id, a in stage.optional or a in stage.skip_without) for a in stage.inputs}
    if missing := [a for a in stage.skip_without if resolved[a] is None]:
        context.log.info(f"No version of {', '.join(missing)}: no version of {stage.name} (stages that read it "
                         f"run without it).")
        return dg.MaterializeResult(metadata={"status": dg.MetadataValue.text(
            f"skipped: {', '.join(missing)} has no official version")})
    inputs = {a: v for a, v in resolved.items() if v is not None}
    for a in resolved.keys() - inputs.keys():
        context.log.info(f"Optional input '{a}' has no official version: running without it.")
    git, diff = provenance(s.repo)
    code = stage_code_hashes(stage.entrypoints)
    fp = fingerprint(code, cfg, {a: v.id if v else None for a, v in resolved.items()})

    if not git["dirty"] and not force and (old := reg.find_reusable(stage.name, fp)):
        context.log.info(f"Reusing {old.id}: same code, config and inputs (made by {old.created_by}).")
        reg.set_run_output(run_id, stage.name, old.id, reused=True)
        try:  # versions made before record previews get one now; the preview never fails a run
            preview.fill(store, reg, old, stage.outputs, stage.records[0] if stage.records else None)
        except Exception as e:
            context.log.warning(f"No record preview for {old.id}: {e}")
        return dg.MaterializeResult(metadata=metadata(store, old, reused=True), data_version=dg.DataVersion(old.id))
    if git["dirty"]:
        context.log.info(f"Uncommitted code changes ({', '.join(git['changed_files'][:5])}): computing, and this "
                         f"version will not be reused or promoted.")

    v = Version(id=new_version_id(stage.name, run_id), asset=stage.name, kind="computed", created_by=s.user,
                run_id=run_id, fingerprint=fp, reusable=not git["dirty"], git=git, config=cfg,
                inputs={a: iv.id for a, iv in inputs.items()}, origin={"stage_code": code})
    out_dir = s.data / "work" / run_id / stage.name
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        run = StageRun(store, inputs, out_dir, copy.deepcopy(cfg), context.log, env=stage.env)
        v.metrics = dict(stage.fn(run) or {})
        v.metrics["runtime_seconds"] = round(time.time() - t0)
        missing = [n for n in stage.outputs if not (out_dir / n).exists()]
        if missing:
            raise dg.Failure(f"Stage '{stage.name}' did not write {', '.join(missing)}")
        if "record_preview" not in v.metrics and (found := preview.preview(
                {n: out_dir / n for n in stage.outputs}, stage.records[0] if stage.records else None)):
            v.metrics["record_preview"] = found
        upload_version(store, v, {n: out_dir / n for n in stage.outputs}, diff if git["dirty"] else "")
        reg.add(v)
        reg.set_run_output(run_id, stage.name, v.id, reused=False)
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
    context.log.info(f"New version {v.id}")
    return dg.MaterializeResult(metadata=metadata(store, v), data_version=dg.DataVersion(v.id))


def py_type(value):
    """Config field type for a config.yaml value (as Dagster's launchpad needs a typed schema)."""
    if isinstance(value, bool):
        return bool
    if isinstance(value, (int, float)):
        return type(value) if isinstance(value, int) else float
    if isinstance(value, list):
        return list[py_type(value[0]) if value else str]
    if isinstance(value, dict):
        return dict[str, py_type(next(iter(value.values()))) if value else str]
    return str


def config_class(stage: "Stage | Source", config: dict | None = None, force: bool = True):
    """A Dagster Config with the stage's config.yaml section as defaults (plus force for stages)."""
    cfg_dict = load_pipeline_config().model_dump() if config is None else config
    section = cfg_dict.get(stage.config, {}) if stage.config else {}
    if isinstance(stage, Stage):
        section = {**stage.config_defaults, **section}
    fields = {k: (py_type(v), Field(default_factory=lambda v=v: copy.deepcopy(v))) for k, v in section.items()}
    if force:
        fields["force"] = (bool, Field(False, description="Recompute even if an identical version exists"))
    return create_model(f"{op_name(stage.name)}_config", __base__=dg.Config, **fields)


def stage_asset(stage: Stage, config: dict | None = None):
    Cfg = config_class(stage, config)

    @dg.asset(key=asset_key(stage.name), deps=[asset_key(a) for a in stage.inputs], description=stage.description,
              group_name=stage.group, kinds={"python"}, tags={"env": stage.env}, metadata=stage.metadata)
    def _asset(context: dg.AssetExecutionContext, config: Cfg) -> dg.MaterializeResult:
        return run_stage(stage, context, config.model_dump())

    return _asset


def source_spec(src: Source) -> dg.AssetSpec:
    how = "refresh_" + src.short if src.refresh else "register_dataset"
    return dg.AssetSpec(asset_key(src.name), group_name=src.group, kinds={"s3"}, tags={"env": src.env},
                        deps=[asset_key(a) for a in src.inputs], metadata=src.metadata,
                        description=f"{src.description}\n\nNew versions come only from the `{how}` job.")
