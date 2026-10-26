"""The code locations load, and their jobs store nothing in DAGSTER_HOME (mounted read-only in Docker)."""

import pytest


@pytest.mark.parametrize("env", ["prod", "dev"])
def test_job_steps_have_no_outputs_to_store(env):
    import importlib
    defs = importlib.import_module(f"wdi.pipeline.{env}").defs
    for job in defs.resolve_all_job_defs():
        for node in job.graph.node_defs:
            if not node.name.startswith(f"{env}__"):  # assets return MaterializeResult, also nothing to store
                assert all(o.dagster_type.is_nothing for o in node.output_defs), f"{job.name}: {node.name}"
