"""Version lifecycle and maintenance jobs: promote, compare, pull official, and fill record previews."""

import time
from pathlib import Path

import dagster as dg
from pydantic import Field

from wdi.core.settings import get_runtime_settings
from wdi.pipeline import preview
from wdi.pipeline.compare import compare
from wdi.pipeline.jobs.common import example, newest, published, version_in
from wdi.pipeline.provenance import on_origin
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import asset_key, env, full_name, metadata


class PromoteConfig(dg.Config):
    version: str = Field(
        description="A version id (prod/overlap@20261025-154517-b95a21c0), or a dataset name (overlap): "
        "its newest version"
    )
    with_inputs: bool = Field(True, description="Also promote its input versions that are not official yet")


def promotion_problems(reg: Registry, repo: Path, v: Version) -> list[str]:
    if v.kind == "computed" or v.kind == "external":
        what = "mapping" if v.kind == "external" else "code"
        if v.git.get("dirty") or not v.git.get("commit"):
            return [f"{v.id}: made from uncommitted {what}; commit it and run again"]
        if not on_origin(repo, v.git["commit"]):
            return [f"{v.id}: commit {v.git['commit'][:10]} is not on origin; push it (git push) and promote again"]
    return []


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
            context.log_event(
                dg.AssetObservation(
                    asset_key(cur.asset),
                    metadata={
                        "official version": dg.MetadataValue.text(cur.id),
                        "promoted by": dg.MetadataValue.text(s.user),
                        "replaced": dg.MetadataValue.text(prev or "none"),
                    },
                )
            )

    @dg.job(
        description="Make a version official (and its inputs): stages read it, data/ and the bucket's "
        "published paths get it.",
        config=example("promote_version_op", {"version": "overlap", "with_inputs": True}),
    )
    def promote_version():
        promote_version_op()

    return promote_version


class CompareConfig(dg.Config):
    versions: list[str] = Field(
        description="Two or more version ids of the same dataset, all compared with the first; "
        "or one dataset name (overlap): its two newest versions"
    )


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
            raise dg.Failure(
                f"Give two or more existing versions{'; unknown: ' + ', '.join(unknown) if unknown else ''}."
            )
        if len({v.asset for v in versions}) > 1:
            raise dg.Failure("All versions must belong to the same dataset.")
        text = compare(store, datasets[versions[0].asset], versions)
        key = f"reports/{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{versions[0].asset}.md"
        store.put_text(key, text, "text/markdown; charset=utf-8")
        context.log_event(
            dg.AssetMaterialization(
                asset_key(f"{env_name}/comparison_reports"),
                metadata={
                    "dataset": dg.MetadataValue.text(versions[0].asset),
                    "versions": dg.MetadataValue.text(", ".join(ids)),
                    "report": dg.MetadataValue.md(text),
                    "location": dg.MetadataValue.text(store.url(key)),
                },
            )
        )

    @dg.job(
        description="Compare versions of a dataset: config, input versions, metrics, records.",
        config=example("compare_versions_op", {"versions": ["overlap"]}),
    )
    def compare_versions():
        compare_versions_op()

    return compare_versions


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

    @dg.job(
        description=f"Download the official {env_name} versions into {where} (the notebooks read them there).",
        config=example("pull_official_op", {"datasets": []}),
    )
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

    @dg.job(
        description=f"Add the record preview to the official {env_name} versions made before previews existed. "
        f"Other versions get theirs when they are reused."
    )
    def fill_record_previews():
        fill_record_previews_op()

    return fill_record_previews


def pull_main() -> None:
    from wdi.pipeline.assets import DATASETS

    files = pull(DATASETS)
    print(f"{len(files)} files updated in data/")
