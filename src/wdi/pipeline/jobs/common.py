"""Shared helpers for Dagster operational jobs."""

import dagster as dg

from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import full_name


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


def version_in(reg: Registry, vid: str, env_name: str) -> Version:
    """The version, if it belongs to a dataset of this environment (code location)."""
    v = reg.get(vid)
    if v is None:
        raise dg.Failure(f"Version {vid} does not exist.")
    if not v.asset.startswith(f"{env_name}/"):
        other = v.asset.split("/", 1)[0]
        raise dg.Failure(f"{vid} is a {other} version; use this job in the {other} code location.")
    return v
