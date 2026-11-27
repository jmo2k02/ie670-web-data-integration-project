"""The jobs next to the asset graph: refresh and register sources, promote, compare, pull.
Each code location (prod, dev) has its own promote, compare and pull jobs, for the versions of its datasets;
refresh and register exist in prod only (the dev sources are samples, computed by stages).

  refresh_<source>   fetch a new version of a source (e.g. the DBLP dump from dblp.org)
  register_dataset   upload files made elsewhere as a new version (a team export, a MapForce output)
  promote_version    make a version official (checks: committed code, pushed; inputs official)
  compare_versions   report of two or more versions of a dataset
  pull_official      download the official versions into data/ (where the notebooks read them)
"""

import shutil
import time
from pathlib import Path

import dagster as dg
from pydantic import Field

from wdi.core.settings import get_runtime_settings, load_pipeline_config
from wdi.pipeline import preview
from wdi.pipeline.compare import compare
from wdi.pipeline.provenance import file_provenance, on_origin, provenance
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import (CODE, Source, StageRun, asset_key, config_class, env, fingerprint, full_name,
                                 metadata, new_version_id, sha256_file, upload_version)
from wdi.pipeline.store import Store


def example(op: str, config: dict) -> dict:
    """Run config that prefills the launchpad with a working example."""
    return {"ops": {op: {"config": config}}}


def newest(reg: Registry, ref: str, env_name: str, n: int = 1) -> list[str]:
    """Version ids for a reference: a version id stays itself; a dataset name ('overlap') means its n newest
    versions in this environment."""
    if "@" in ref:
        return [ref]
    ids = [v.id for v in reg.versions(full_name(ref, env_name), n)]
    if not ids:
        raise dg.Failure(f"{full_name(ref, env_name)} has no versions.")
    return ids


def published(datasets: dict, asset: str) -> dict[str, str | None]:
    return datasets[asset].outputs


def add_source_version(store: Store, reg: Registry, src: Source, paths: dict[str, Path], origin: dict,
                       inputs: dict | None = None, note: str = "", log=None,
                       in_bucket: dict[str, str] | None = None, config: dict | None = None,
                       metrics: dict | None = None, remote: dict[str, dict] | None = None) -> tuple[Version, bool]:
    """Record files as a version of a source; returns (version, reused). The same content made from the same
    inputs and config is not stored twice. remote: files only in the bucket ({name: {"key", "sha256", "size"}})."""
    s = get_runtime_settings()
    remote = remote or {}
    if missing := set(src.outputs) - set(paths) - set(remote):
        raise dg.Failure(f"'{src.name}' needs the files {', '.join(sorted(src.outputs))}; missing: "
                         f"{', '.join(sorted(missing))}")
    checksums = {**{n: sha256_file(p) for n, p in paths.items()}, **{n: f["sha256"] for n, f in remote.items()}}
    fp = fingerprint({"sha256": checksums}, config or {}, inputs or {})
    if old := reg.find_reusable(src.name, fp):
        if log:
            log.info(f"Identical to {old.id}; no new version.")
        return old, True
    git, _ = provenance(s.repo)
    if src.kind == "external":
        git = origin.get("mapping") or git
    v = Version(id=new_version_id(src.name), asset=src.name, kind=src.kind, created_by=s.user,
                fingerprint=fp, reusable=True, git=git, inputs=inputs or {}, note=note, config=config or {},
                origin={**origin, "sha256": checksums})
    size = sum(p.stat().st_size for p in paths.values()) + sum(f["size"] for f in remote.values())
    v.metrics = {**(metrics or {}), "size_mb": round(size / 1e6, 1)}
    if "record_preview" not in v.metrics and (found := preview.preview(
            {n: paths[n] for n in src.outputs if n in paths}, src.records[0] if src.records else None)):
        v.metrics["record_preview"] = found
    upload_version(store, v, paths, in_bucket=in_bucket, remote=remote)
    reg.add(v)
    return v, False


# --- refresh ---------------------------------------------------------------------------------------


def refresh_job(src: Source):
    """Job that fetches a new version of a source. It reads the official versions of the source's inputs, and
    saves its progress (StageRun.save) under a key of inputs, config and code, so a restart continues."""
    Cfg = config_class(src, force=False)

    @dg.op(name=f"refresh_{src.short}_op")
    def refresh(context: dg.OpExecutionContext, config: Cfg) -> None:
        store, reg = env()
        cfg = config.model_dump()
        inputs = {}
        for asset in src.inputs:
            vid = reg.official(asset)
            if vid is None:
                raise dg.Failure(f"'{src.name}' reads the official version of '{asset}', and it has none yet.")
            inputs[asset] = reg.get(vid)
        code = {f: sha256_file(CODE / f) for f in src.code}
        key = fingerprint(code, cfg, {a: v.id for a, v in inputs.items()})[:16]
        state = f"refresh-state/{src.name}/{key}"
        folder = get_runtime_settings().data / "work" / context.run.run_id / src.name
        folder.mkdir(parents=True, exist_ok=True)
        try:
            origin = src.refresh(StageRun(store, inputs, folder, cfg, context.log, state, src.env))
            metrics, remote = origin.pop("metrics", {}), origin.pop("remote_files", {})
            v, reused = add_source_version(store, reg, src, {n: folder / n for n in src.outputs if n not in remote},
                                           {**origin, "refresh_code": code}, {a: iv.id for a, iv in inputs.items()},
                                           log=context.log, config=cfg, metrics=metrics, remote=remote)
            store.delete_prefix(state)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        context.log.info(f"{'Existing' if reused else 'New'} version {v.id}. Promote it to make it official.")
        context.log_event(dg.AssetMaterialization(asset_key(src.name), metadata=metadata(store, v, reused)))

    @dg.job(name=f"refresh_{src.short}", description=f"Fetch a new version of {src.name}. It becomes official "
                                                     f"only when promoted.",
            config=example(f"refresh_{src.short}_op",
                           load_pipeline_config().model_dump().get(src.config, {}) if src.config else {}))
    def job():
        refresh()

    return job


# --- register --------------------------------------------------------------------------------------


class RegisterConfig(dg.Config):
    dataset: str = Field(description="A source or external dataset, e.g. openalex_export (= prod/openalex_export)")
    files: dict[str, str] = Field(description="File name of the dataset -> local path (relative to the repo "
                                              "root) or s3://<bucket>/<key> of a file already in the bucket")
    origin: str = Field(description="Where the files come from, e.g. 'OpenAlex API, works_count >= 50, by Leart'")
    mapping: str = Field("", description="External datasets: the MapForce mapping (.mfd) in the repo")
    inputs: dict[str, str] = Field({}, description="External datasets: the version ids the mapping read")
    note: str = ""


def register_job(sources: dict[str, Source]):
    @dg.op
    def register_dataset_op(context: dg.OpExecutionContext, config: RegisterConfig) -> None:
        store, reg = env()
        s = get_runtime_settings()
        src = sources.get(full_name(config.dataset, "prod"))
        if src is None:
            raise dg.Failure(f"'{config.dataset}' is not a source or external dataset "
                             f"({', '.join(sorted(sources))}); stages are computed, not registered.")
        origin = {"description": config.origin, "registered_by": s.user,
                  "registered_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())}
        if src.kind == "external":
            if not config.mapping or not (s.repo / config.mapping).exists():
                raise dg.Failure("External datasets need `mapping`: the path of the MapForce mapping in the repo.")
            for asset, vid in config.inputs.items():
                if reg.get(vid) is None or reg.get(vid).asset != asset:
                    raise dg.Failure(f"Input version {vid} of {asset} does not exist.")
            origin["mapping"] = file_provenance(s.repo, config.mapping)
        folder = s.data / "work" / context.run_id / src.name
        folder.mkdir(parents=True, exist_ok=True)
        try:
            paths, in_bucket = {}, {}
            for name, where in config.files.items():
                if where.startswith("s3://"):
                    bucket, _, key = where[5:].partition("/")
                    if bucket != store.bucket:
                        raise dg.Failure(f"{where} is not in the bucket {store.bucket}.")
                    context.log.info(f"downloading {where} to compute its checksum")
                    store.client.download_file(bucket, key, str(folder / name))
                    paths[name], in_bucket[name] = folder / name, key
                else:
                    p = (s.repo / where) if not Path(where).is_absolute() else Path(where)
                    if not p.exists():
                        raise dg.Failure(f"{where} does not exist (paths are relative to the repo root).")
                    paths[name] = p
            validated = {}
            if src.validate:
                if set(config.inputs) != set(src.inputs):
                    raise dg.Failure(f"'{src.name}' requires input version ids for {', '.join(src.inputs)}")
                input_paths = {}
                for asset, vid in config.inputs.items():
                    version = reg.get(vid)
                    if version is None or version.asset != asset:
                        raise dg.Failure(f"Input version {vid} of {asset} does not exist.")
                    input_paths[asset] = {name: store.fetch(version, name) for name in version.files}
                try:
                    validated = src.validate(paths, input_paths)
                except (ValueError, KeyError, TypeError) as error:
                    raise dg.Failure(f"Cannot register {src.name}: {error}") from error
            v, reused = add_source_version(store, reg, src, paths, origin, config.inputs, config.note, context.log,
                                           in_bucket, config=validated.get('config'), metrics=validated.get('metrics'))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        context.log.info(f"{'Existing' if reused else 'New'} version {v.id}. Promote it to make it official.")
        context.log_event(dg.AssetMaterialization(asset_key(src.name), metadata=metadata(store, v, reused)))

    @dg.job(description="Upload files made outside the pipeline as a new version of a source or external dataset.",
            config=example("register_dataset_op", {
                "dataset": "openalex_export",
                "files": {"authors.json": "data/openalex/<your export>.json"},
                "origin": "<what it is and who made it, e.g. OpenAlex API, works_count >= 50, by Leart>"}))
    def register_dataset():
        register_dataset_op()

    return register_dataset


# --- promote ---------------------------------------------------------------------------------------


class PromoteConfig(dg.Config):
    version: str = Field(description="A version id (prod/overlap@20261025-154517-b95a21c0), or a dataset name "
                                     "(overlap): its newest version")
    with_inputs: bool = Field(True, description="Also promote its input versions that are not official yet")


def promotion_problems(reg: Registry, repo: Path, v: Version) -> list[str]:
    if v.kind == "computed" or v.kind == "external":
        what = "mapping" if v.kind == "external" else "code"
        if v.git.get("dirty") or not v.git.get("commit"):
            return [f"{v.id}: made from uncommitted {what}; commit it and run again"]
        if not on_origin(repo, v.git["commit"]):
            return [f"{v.id}: commit {v.git['commit'][:10]} is not on origin; push it (git push) and promote again"]
    return []


def version_in(reg: Registry, vid: str, env_name: str) -> Version:
    """The version, if it belongs to a dataset of this environment (code location)."""
    v = reg.get(vid)
    if v is None:
        raise dg.Failure(f"Version {vid} does not exist.")
    if not v.asset.startswith(f"{env_name}/"):
        other = v.asset.split("/", 1)[0]
        raise dg.Failure(f"{vid} is a {other} version; use this job in the {other} code location.")
    return v


def promote_job(datasets: dict, env_name: str = "prod"):
    @dg.op
    def promote_version_op(context: dg.OpExecutionContext, config: PromoteConfig) -> None:
        store, reg = env()
        s = get_runtime_settings()
        v = version_in(reg, newest(reg, config.version, env_name)[0], env_name)
        context.log.info(f"Promoting {v.id} (made {v.created_at:%Y-%m-%d %H:%M} by {v.created_by})")
        chain, problems, todo = [], [], [v]
        while todo:  # the version and, if needed, its inputs (upstream first in the end)
            cur = todo.pop()
            chain.append(cur)
            problems += promotion_problems(reg, s.repo, cur)
            for asset, vid in cur.inputs.items():
                if reg.official(asset) != vid:
                    if not asset.startswith(f"{env_name}/"):  # dev builds on the official prod data
                        problems.append(f"input {vid} is no longer official; run again on the official version")
                    elif not config.with_inputs:
                        problems.append(f"input {vid} is not official (set with_inputs to promote it too)")
                    elif vid not in [c.id for c in chain + todo]:
                        todo.append(reg.get(vid))
        if problems:
            raise dg.Failure("Cannot promote:\n- " + "\n- ".join(problems))
        for cur in reversed(chain):
            for name, path in published(datasets, cur.asset).items():
                if path:
                    store.copy(cur.files[name]["key"], path)
            prev = reg.promote(cur.asset, cur.id, s.user)
            context.log.info(f"{cur.id} is official (was {prev or 'none'})")
            context.log_event(dg.AssetObservation(asset_key(cur.asset), metadata={
                "official version": dg.MetadataValue.text(cur.id),
                "promoted by": dg.MetadataValue.text(s.user),
                "replaced": dg.MetadataValue.text(prev or "none")}))

    @dg.job(description="Make a version official (and its inputs): stages read it, data/ and the bucket's "
                        "published paths get it.",
            config=example("promote_version_op", {"version": "overlap", "with_inputs": True}))
    def promote_version():
        promote_version_op()

    return promote_version


# --- compare ---------------------------------------------------------------------------------------


class CompareConfig(dg.Config):
    versions: list[str] = Field(description="Two or more version ids of the same dataset, all compared with the "
                                            "first; or one dataset name (overlap): its two newest versions")


def compare_job(datasets: dict, env_name: str = "prod"):
    @dg.op
    def compare_versions_op(context: dg.OpExecutionContext, config: CompareConfig) -> None:
        store, reg = env()
        ids = [i for ref in config.versions for i in newest(reg, ref, env_name, 2 if len(config.versions) == 1 else 1)]
        versions = [reg.get(i) for i in ids]
        for v in versions:
            if v:
                version_in(reg, v.id, env_name)
        if len(versions) < 2 or None in versions:
            unknown = [i for i, v in zip(ids, versions) if v is None]
            raise dg.Failure(f"Give two or more existing versions{'; unknown: ' + ', '.join(unknown) if unknown else ''}.")
        if len({v.asset for v in versions}) > 1:
            raise dg.Failure("All versions must belong to the same dataset.")
        text = compare(store, datasets[versions[0].asset], versions)
        key = f"reports/{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{versions[0].asset}.md"
        store.put_text(key, text, "text/markdown; charset=utf-8")
        context.log_event(dg.AssetMaterialization(asset_key(f"{env_name}/comparison_reports"), metadata={
            "dataset": dg.MetadataValue.text(versions[0].asset),
            "versions": dg.MetadataValue.text(", ".join(ids)),
            "report": dg.MetadataValue.md(text),
            "location": dg.MetadataValue.text(store.url(key))}))

    @dg.job(description="Compare versions of a dataset: config, input versions, metrics, records.",
            config=example("compare_versions_op", {"versions": ["overlap"]}))
    def compare_versions():
        compare_versions_op()

    return compare_versions


# --- pull ------------------------------------------------------------------------------------------


def pull(datasets: dict, assets: list[str] | None = None, log=print) -> list[Path]:
    """Download the official versions to data/<published path>, skipping files that are up to date."""
    store, reg = env()
    s = get_runtime_settings()
    done = []
    for asset, row in reg.all_official().items():
        if (assets and asset not in assets) or asset not in datasets:
            continue
        v = reg.get(row["version_id"])
        for name, path in published(datasets, asset).items():
            if not path:
                continue
            target = s.data / path
            stamp = target.with_name(f".{target.name}.version")
            if target.exists() and stamp.exists() and stamp.read_text() == v.id:
                continue
            log(f"{asset}: {name} -> data/{path} ({v.id})")
            store.download(v.files[name]["key"], target)
            stamp.write_text(v.id)
            done.append(target)
    return done


class PullConfig(dg.Config):
    datasets: list[str] = Field([], description="Datasets to pull, e.g. dblp_unified; empty: all")


def pull_job(datasets: dict, env_name: str = "prod"):
    """Pulls the official versions of the datasets of this environment."""
    mine = {n: d for n, d in datasets.items() if n.startswith(f"{env_name}/")}
    where = "data/" if env_name == "prod" else f"data/{env_name}/"

    @dg.op
    def pull_official_op(context: dg.OpExecutionContext, config: PullConfig) -> None:
        n = pull(mine, [full_name(d, env_name) for d in config.datasets], context.log.info)
        context.log.info(f"{len(n)} files updated in data/")

    @dg.job(description=f"Download the official {env_name} versions into {where} (the notebooks read them there).",
            config=example("pull_official_op", {"datasets": []}))
    def pull_official():
        pull_official_op()

    return pull_official


def preview_job(datasets: dict, env_name: str = "prod"):
    """Adds the record preview to the official versions made before previews existed."""
    mine = {n: d for n, d in datasets.items() if n.startswith(f"{env_name}/")}

    @dg.op
    def fill_record_previews_op(context: dg.OpExecutionContext) -> None:
        store, reg = env()
        for name, d in mine.items():
            if not (vid := reg.official(name)):
                continue
            v = reg.get(vid)
            try:
                added = preview.fill(store, reg, v, d.outputs, d.records[0] if d.records else None)
            except Exception as e:
                context.log.warning(f"No record preview for {vid}: {e}")
                continue
            if added:  # shows the preview on the asset, like a registration of an existing version
                context.log.info(f"Record preview added to {vid}")
                context.log_event(dg.AssetMaterialization(asset_key(name), metadata=metadata(store, v, reused=True)))

    @dg.job(description=f"Add the record preview to the official {env_name} versions made before previews existed. "
                        f"Other versions get theirs when they are reused.")
    def fill_record_previews():
        fill_record_previews_op()

    return fill_record_previews


def pull_main() -> None:
    from wdi.pipeline.assets import DATASETS
    files = pull(DATASETS)
    print(f"{len(files)} files updated in data/")

