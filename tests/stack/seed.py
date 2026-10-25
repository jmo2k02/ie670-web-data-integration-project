"""Seed the test stack like a teammate would: register the fixture sources and promote them.
Runs inside the dagster container (recorded in its run history):

    docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test \
        exec -T dagster python tests/stack/seed.py
"""

import dagster as dg

from wdi.pipeline.definitions import defs
from wdi.pipeline.stages import env

INPUTS = "tests/stack/inputs"


def run(job: str, config: dict) -> None:
    job_def = defs.resolve_job_def(job)
    op = job_def.graph.node_defs[0].name
    res = job_def.execute_in_process(run_config={"ops": {op: {"config": config}}}, instance=dg.DagsterInstance.get())
    assert res.success, job


reg = env()[1]
run("register_dataset", {"dataset": "dblp_dump", "origin": "test fixture",
                         "files": {"dblp.xml.gz": f"{INPUTS}/dblp.xml.gz", "dblp.dtd": f"{INPUTS}/dblp.dtd"}})
run("register_dataset", {"dataset": "openalex_export", "origin": "test fixture",
                         "files": {"authors.json": f"{INPUTS}/authors.json"}})
for source in ("dblp_dump", "openalex_export"):
    if reg.official(source) is None:
        run("promote_version", {"version": reg.versions(source)[0].id})
print("official:", {a: r["version_id"] for a, r in reg.all_official().items()})
