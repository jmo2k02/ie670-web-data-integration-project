"""Source ingestion jobs: fetching external sources (`refresh_*`) and registering offline bundles (`register_dataset`)."""

import shutil
import time
from pathlib import Path

import dagster as dg
from pydantic import Field

from wdi.core.settings import get_runtime_settings, load_pipeline_config
from wdi.pipeline import preview
from wdi.pipeline.jobs.common import example
from wdi.pipeline.provenance import file_provenance, provenance
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import (
    Source,
    StageRun,
    asset_key,
    config_class,
    env,
    fingerprint,
    full_name,
    metadata,
    new_version_id,
    sha256_file,
    stage_code_hashes,
    upload_version,
)
from wdi.pipeline.store import Store


def add_source_version(
    store: Store,
    reg: Registry,
    src: Source,
    paths: dict[str, Path],
    origin: dict,
    inputs: dict | None = None,
    note: str = "",
    log=None,
    in_bucket: dict[str, str] | None = None,
    config: dict | None = None,
    metrics: dict | None = None,
    remote: dict[str, dict] | None = None,
) -> tuple[Version, bool]:
    """Record files as a version of a source; returns (version, reused). The same content made from the same
    inputs and config is not stored twice. remote: files only in the bucket ({name: {"key", "sha256", "size"}})."""
    s = get_runtime_settings()
    remote = remote or {}
    if missing := set(src.outputs) - set(paths) - set(remote):
        raise dg.Failure(
            f"'{src.name}' needs the files {', '.join(sorted(src.outputs))}; missing: {', '.join(sorted(missing))}"
        )
    checksums = {**{n: sha256_file(p) for n, p in paths.items()}, **{n: f["sha256"] for n, f in remote.items()}}
    fp = fingerprint({"sha256": checksums}, config or {}, inputs or {})
    if old := reg.find_reusable(src.name, fp):
        if log:
            log.info(f"Identical to {old.id}; no new version.")
        return old, True
    git, _ = provenance(s.repo)
    if src.kind == "external":
        git = origin.get("mapping") or git
    v = Version(
        id=new_version_id(src.name),
        asset=src.name,
        kind=src.kind,
        created_by=s.user,
        fingerprint=fp,
        reusable=True,
        git=git,
        inputs=inputs or {},
        note=note,
        config=config or {},
        origin={**origin, "sha256": checksums},
    )
    size = sum(p.stat().st_size for p in paths.values()) + sum(f["size"] for f in remote.values())
    v.metrics = {**(metrics or {}), "size_mb": round(size / 1e6, 1)}
    if "record_preview" not in v.metrics and (
        found := preview.preview(
            {n: paths[n] for n in src.outputs if n in paths}, src.records[0] if src.records else None
        )
    ):
        v.metrics["record_preview"] = found
    upload_version(store, v, paths, in_bucket=in_bucket, remote=remote)
    reg.add(v)
    return v, False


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
        code = stage_code_hashes(src.entrypoints)
        key = fingerprint(code, cfg, {a: v.id for a, v in inputs.items()})[:16]
        state = f"refresh-state/{src.name}/{key}"
        folder = get_runtime_settings().data / "work" / context.run.run_id / src.name
        folder.mkdir(parents=True, exist_ok=True)
        try:
            origin = src.refresh(StageRun(store, inputs, folder, cfg, context.log, state, src.env))
            metrics, remote = origin.pop("metrics", {}), origin.pop("remote_files", {})
            v, reused = add_source_version(
                store,
                reg,
                src,
                {n: folder / n for n in src.outputs if n not in remote},
                {**origin, "refresh_code": code},
                {a: iv.id for a, iv in inputs.items()},
                log=context.log,
                config=cfg,
                metrics=metrics,
                remote=remote,
            )
            store.delete_prefix(state)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        context.log.info(f"{'Existing' if reused else 'New'} version {v.id}. Promote it to make it official.")
        context.log_event(dg.AssetMaterialization(asset_key(src.name), metadata=metadata(store, v, reused)))

    @dg.job(
        name=f"refresh_{src.short}",
        description=f"Fetch a new version of {src.name}. It becomes official only when promoted.",
        config=example(
            f"refresh_{src.short}_op",
            load_pipeline_config().model_dump().get(src.config, {}) if src.config else {},
        ),
    )
    def job():
        refresh()

    return job


class RegisterConfig(dg.Config):
    dataset: str = Field(description="A source or external dataset, e.g. openalex_export (= prod/openalex_export)")
    files: dict[str, str] = Field(
        description="File name of the dataset -> local path (relative to the repo root) or s3://<bucket>/<key> "
        "of a file already in the bucket"
    )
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
            raise dg.Failure(
                f"'{config.dataset}' is not a source or external dataset "
                f"({', '.join(sorted(sources))}); stages are computed, not registered."
            )
        origin = {
            "description": config.origin,
            "registered_by": s.user,
            "registered_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        }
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
            v, reused = add_source_version(
                store,
                reg,
                src,
                paths,
                origin,
                config.inputs,
                config.note,
                context.log,
                in_bucket,
                config=validated.get("config"),
                metrics=validated.get("metrics"),
            )
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        context.log.info(f"{'Existing' if reused else 'New'} version {v.id}. Promote it to make it official.")
        context.log_event(dg.AssetMaterialization(asset_key(src.name), metadata=metadata(store, v, reused)))

    @dg.job(
        description="Upload files made outside the pipeline as a new version of a source or external dataset.",
        config=example(
            "register_dataset_op",
            {
                "dataset": "openalex_export",
                "files": {"authors.json": "data/openalex/<your export>.json"},
                "origin": "<what it is and who made it, e.g. OpenAlex API, works_count >= 50, by Leart>",
            },
        ),
    )
    def register_dataset():
        register_dataset_op()

    return register_dataset
