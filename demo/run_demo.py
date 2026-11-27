"""Seed tiny committed demo fixtures into the running local dev stack and run all 5 pipeline groups end to end.

Runs inside the `dagster` container of compose.dev.yaml (invoked by `make run-demo`):

    docker compose -p wdi-dev -f compose.dev.yaml --env-file .env.dev exec -T dagster python demo/run_demo.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import dagster as dg

from wdi.identity_resolution import labels, probing
from wdi.pipeline.prod import defs as prod
from wdi.pipeline.stages import env

FIXTURES = "demo/fixtures"

PASS_1_STAGES = (
    "dblp_unified",
    "openalex_unified",
    "orcid_unified",
    "openalex_recent_unified",
    "blocking",
    "similarity_metrics",
    "probing",
)

PASS_2_STAGES = (
    "gold_standard",
    "combine_scores",
    "decide_matches",
    "matching_evaluation",
    "data_fusion",
    "overlap",
)


def run_job(instance: dg.DagsterInstance, job_name: str, config: dict) -> None:
    job_def = prod.resolve_job_def(job_name)
    op_name = job_def.graph.node_defs[0].name
    result = job_def.execute_in_process(
        run_config={"ops": {op_name: {"config": config}}},
        instance=instance,
    )
    assert result.success, f"Job {job_name} failed"


def promote_source(instance: dg.DagsterInstance, reg, asset: str) -> str:
    newest = reg.versions(asset, 1)[0].id
    if reg.official(asset) != newest:
        run_job(instance, "promote_version", {"version": newest})
    return newest


def run_stages(instance: dg.DagsterInstance, reg, short_names: tuple[str, ...]) -> dict[str, str]:
    job_def = prod.resolve_job_def("run_pipeline")
    keys = [dg.AssetKey(["prod", name]) for name in short_names]
    result = job_def.execute_in_process(asset_selection=keys, instance=instance)
    assert result.success, f"run_pipeline failed for {short_names}"
    promoted = {}
    for name in short_names:
        asset = f"prod/{name}"
        versions = reg.versions(asset, 1)
        assert versions, f"Expected materialized version for {asset}, but none was recorded (stage may have skipped)"
        vid = versions[0].id
        if reg.official(asset) != vid:
            reg.promote(asset, vid, "demo")
        promoted[asset] = vid
    return promoted


def main() -> None:
    store, reg = env()
    instance = dg.DagsterInstance.get()

    print("1/4 Registering and promoting demo source fixtures (Group 1)...", flush=True)
    run_job(instance, "register_dataset", {
        "dataset": "dblp_dump",
        "origin": "demo synthetic fixture (42 AI researchers)",
        "files": {
            "dblp.xml.gz": f"{FIXTURES}/dblp.xml.gz",
            "dblp.dtd": f"{FIXTURES}/dblp.dtd",
        },
    })
    promote_source(instance, reg, "prod/dblp_dump")

    run_job(instance, "register_dataset", {
        "dataset": "openalex_export",
        "origin": "demo synthetic fixture (42 AI researchers)",
        "files": {"authors.json": f"{FIXTURES}/authors.json"},
    })
    oa_export_vid = promote_source(instance, reg, "prod/openalex_export")

    run_job(instance, "register_dataset", {
        "dataset": "openalex_recent_works",
        "origin": "demo synthetic fixture (10-year recent works)",
        "inputs": {"prod/openalex_export": oa_export_vid},
        "files": {
            "works.jsonl": f"{FIXTURES}/recent_works.jsonl",
            "manifest.json": f"{FIXTURES}/recent_works_manifest.json",
        },
    })
    promote_source(instance, reg, "prod/openalex_recent_works")

    run_job(instance, "register_dataset", {
        "dataset": "orcid_export",
        "origin": "demo synthetic fixture (41 ORCID researchers)",
        "files": {"orcid.json": f"{FIXTURES}/orcid.json"},
    })
    promote_source(instance, reg, "prod/orcid_export")

    print("2/4 Materializing translation, blocking, similarity metrics, and probing (Groups 2-3)...", flush=True)
    run_stages(instance, reg, PASS_1_STAGES)

    print("3/4 Generating and registering demo labels for the probing pool...", flush=True)
    probing_ver = reg.get(reg.official("prod/probing"))
    pool_paths = [store.fetch(probing_ver, probing.file(target)) for target in ("dblp", "orcid")]
    pool_pairs = labels.pool(pool_paths)
    label_rows = [
        {
            "pair_id": pair["pair_id"],
            "label": "same" if pair["id_label"] else "different",
            "evidence": "records",
            "reason": "demo fixture label from ORCID agreement",
        }
        for pair in pool_pairs.values()
        if pair.get("label_by", "llm") == "llm"
    ]
    assert label_rows, "Probing pool produced no pairs to label"

    with tempfile.TemporaryDirectory(prefix="wdi-demo-labels-") as tmp:
        llm_file = Path(tmp) / labels.LLM_FILE
        llm_file.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in label_rows),
            encoding="utf-8",
        )
        run_job(instance, "register_dataset", {
            "dataset": "llm_labels",
            "origin": "demo fixture labels derived from ORCID agreement",
            "inputs": {"prod/probing": probing_ver.id},
            "files": {labels.LLM_FILE: str(llm_file)},
        })
    promote_source(instance, reg, "prod/llm_labels")

    print("4/4 Materializing gold standard, matching, evaluation, data fusion, and overlap report (Groups 3-5)...",
          flush=True)
    run_stages(instance, reg, PASS_2_STAGES)

    # Verify every stage across all 5 groups computed real results (none skipped)
    summary_assets = (
        "prod/dblp_dump",
        "prod/openalex_export",
        "prod/openalex_recent_works",
        "prod/orcid_export",
        *("prod/" + s for s in PASS_1_STAGES),
        "prod/llm_labels",
        *("prod/" + s for s in PASS_2_STAGES),
    )
    print("\nMaterialized official demo versions across all 5 pipeline groups:")
    for asset in summary_assets:
        vid = reg.official(asset)
        assert vid is not None, f"Missing official version for {asset}"
        ver = reg.get(vid)
        metrics = ver.metrics or {}
        for target in ("dblp", "orcid"):
            assert f"{target}.skipped" not in metrics, f"{asset} skipped {target}: {metrics[f'{target}.skipped']}"
        print(f"  {asset:30s} -> {vid}")

    fusion = reg.get(reg.official("prod/data_fusion"))
    assert fusion.metrics.get("authors", 0) > 0, f"data_fusion produced no authors: {fusion.metrics}"
    overlap = reg.get(reg.official("prod/overlap"))
    assert overlap.metrics.get("confirmed_by_orcid", 0) > 0, f"overlap produced no matches: {overlap.metrics}"
    print(f"\nFused authors: {fusion.metrics['authors']} (works: {fusion.metrics['works']})")
    print(f"Overlap confirmed by ORCID: {overlap.metrics['confirmed_by_orcid']}")


if __name__ == "__main__":
    main()
