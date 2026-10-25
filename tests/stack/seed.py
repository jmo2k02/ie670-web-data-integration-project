"""Seed the test stack like a teammate would: register the fixture sources and promote them. Then run the prod
stages once and make them official, so the dev lineage has prod data to sample. (Promoting computed versions
needs pushed code; the fixture writes them to the registry directly instead.)
Runs inside the dagster container (recorded in its run history):

    docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test \
        exec -T dagster python tests/stack/seed.py
"""

import dagster as dg

from wdi.pipeline.prod import defs as prod
from wdi.pipeline.stages import env

INPUTS = "tests/stack/inputs"


def run(job: str, config: dict) -> None:
    job_def = prod.resolve_job_def(job)
    op = job_def.graph.node_defs[0].name
    res = job_def.execute_in_process(run_config={"ops": {op: {"config": config}}}, instance=dg.DagsterInstance.get())
    assert res.success, job


reg = env()[1]
run("register_dataset", {"dataset": "dblp_dump", "origin": "test fixture",
                         "files": {"dblp.xml.gz": f"{INPUTS}/dblp.xml.gz", "dblp.dtd": f"{INPUTS}/dblp.dtd"}})
run("register_dataset", {"dataset": "openalex_export", "origin": "test fixture",
                         "files": {"authors.json": f"{INPUTS}/authors.json"}})
for source in ("prod/dblp_dump", "prod/openalex_export"):
    if reg.official(source) is None:
        run("promote_version", {"version": reg.versions(source)[0].id})
stages = ("prod/dblp_unified", "prod/openalex_unified", "prod/overlap")
if any(reg.official(a) is None for a in stages):
    assert prod.resolve_job_def("run_pipeline").execute_in_process(instance=dg.DagsterInstance.get()).success
    for asset in stages:
        reg.promote(asset, reg.versions(asset)[0].id, "e2e-seed")
print("official:", {a: r["version_id"] for a, r in reg.all_official().items()})
