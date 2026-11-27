import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "src/wdi/reports/cluster_sizes.py"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class ClusterSizesTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.seed = root / "openalex_recent.jsonl"
        self.matches = root / "correspondences.jsonl"
        self.output = root / "report"

    def run_script(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.seed), str(self.matches), "--out-dir", str(self.output)],
            capture_output=True, text=True,
        )

    def test_reports_connected_components_and_singletons(self) -> None:
        write_jsonl(self.seed, [{"source": "openalex", "source_id": seed_id}
                               for seed_id in ("A3", "A1", "A4", "A2", "A1")])
        write_jsonl(self.matches, [
            {"openalex_id": "A4", "source": "dblp", "source_id": "d2"},
            {"openalex_id": "A4", "source": "dblp", "source_id": "d1"},
            {"openalex_id": "A4", "source": "dblp", "source_id": "d1"},
            {"openalex_id": "A4", "source": "orcid", "source_id": "d1"},
            {"openalex_id": "A3", "source": "dblp", "source_id": "d1"},
            {"openalex_id": "A3", "source": "orcid", "source_id": "o3"},
            {"openalex_id": "A2", "source": "dblp", "source_id": "d3"},
        ])

        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        membership = (self.output / "clusters.jsonl").read_text(encoding="utf-8")
        clusters = {tuple(row["openalex_ids"]): row for row in map(json.loads, membership.splitlines())}
        self.assertEqual({key: row["cluster_size"] for key, row in clusters.items()},
                         {("A1",): 1, ("A2",): 2, ("A3", "A4"): 6})
        self.assertEqual(len(membership.splitlines()), 3)
        merged = clusters["A3", "A4"]
        self.assertEqual(merged["counts_by_source"], {"openalex": 2, "dblp": 2, "orcid": 2})
        self.assertEqual(merged["members"], [
            {"source": "openalex", "source_id": "A3"},
            {"source": "openalex", "source_id": "A4"},
            {"source": "dblp", "source_id": "d1"},
            {"source": "dblp", "source_id": "d2"},
            {"source": "orcid", "source_id": "d1"},
            {"source": "orcid", "source_id": "o3"},
        ])
        self.assertEqual(merged["shared_targets"], [{"source": "dblp", "source_id": "d1"}])
        self.assertEqual(clusters[("A1",)]["shared_targets"], [])
        with (self.output / "cluster_size_distribution.csv").open(newline="", encoding="utf-8") as stream:
            self.assertEqual(list(csv.reader(stream)), [
                ["cluster_size", "cluster_count", "percentage"],
                ["1", "1", "33.33"], ["2", "1", "33.33"], ["6", "1", "33.33"],
            ])

    def test_rejects_correspondences_for_another_seed_version(self) -> None:
        write_jsonl(self.seed, [{"source": "openalex", "source_id": "A1"}])
        write_jsonl(self.matches, [{"openalex_id": "A2", "source": "dblp", "source_id": "d1"}])

        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown OpenAlex seed 'A2'", result.stderr)
        self.assertFalse(self.output.exists())

    def test_dagster_asset_is_available_for_manual_materialization(self) -> None:
        import dagster as dg

        from wdi.pipeline.definitions import definitions

        for env in ("dev", "prod"):
            with self.subTest(env=env):
                defs = definitions(env)
                key = dg.AssetKey([env, "cluster_sizes"])
                deps = defs.resolve_asset_graph().get(key).parent_keys
                self.assertEqual(deps, {dg.AssetKey([env, "openalex_recent_unified"]),
                                        dg.AssetKey([env, "decide_matches"])})
                pipeline = defs.resolve_job_def("run_pipeline")
                self.assertNotIn(f"{env}__cluster_sizes", {node.name for node in pipeline.graph.node_defs})

    def test_dagster_asset_checks_seed_lineage_and_reports_distribution(self) -> None:
        import dagster as dg

        from wdi.pipeline import assets
        from wdi.pipeline.assets import fusion as assets_fusion

        seed_asset = "dev/openalex_recent_unified"
        seed = SimpleNamespace(asset=seed_asset, id=f"{seed_asset}@1")
        decision = SimpleNamespace(id="dev/decide_matches@1", inputs={"dev/gold_standard": "dev/gold_standard@1"})
        gold = SimpleNamespace(inputs={seed_asset: seed.id})
        registry = SimpleNamespace(get={"dev/gold_standard@1": gold}.get)
        versions = {"openalex_recent_unified": seed, "decide_matches": decision}
        files = {"openalex_recent.jsonl": self.seed, "correspondences.jsonl": self.matches}
        run = SimpleNamespace(env="dev", version=versions.get, input=lambda asset, name: files[name], out_dir=self.output)
        write_jsonl(self.seed, [{"source": "openalex", "source_id": key} for key in ("A1", "A2", "A3")])
        write_jsonl(self.matches, [{"openalex_id": key, "source": "dblp", "source_id": "d1"} for key in ("A1", "A2")])

        with patch.object(assets_fusion, "env", return_value=(None, registry)):
            seed.id = f"{seed_asset}@2"
            with self.assertRaisesRegex(dg.Failure, "OpenAlex seed version"):
                assets.cluster_sizes_stage(run)
            self.assertFalse(self.output.exists())
            seed.id = f"{seed_asset}@1"
            metrics = assets.cluster_sizes_stage(run)

        self.assertEqual(metrics["clusters"], 2)
        self.assertEqual(metrics["largest_cluster"], 3)
        self.assertEqual(metrics["multi_seed_clusters"], 1)
        self.assertEqual(metrics["record_preview"], [
            {"cluster_size": 1, "cluster_count": 1, "percentage": 50.0},
            {"cluster_size": 3, "cluster_count": 1, "percentage": 50.0},
        ])
        self.assertEqual({file.name for file in self.output.iterdir()},
                         {"clusters.jsonl", "cluster_size_distribution.csv"})

    def test_materializes_from_a_saved_decision_without_official_inputs(self) -> None:
        import dagster as dg

        from wdi.pipeline import stages
        from wdi.pipeline.assets import fusion as assets_fusion
        from wdi.pipeline.definitions import definitions
        from wdi.pipeline.registry import Version

        seed = Version("prod/openalex_recent_unified@seed", "prod/openalex_recent_unified", "computed", "test")
        gold = Version("prod/gold_standard@labels", "prod/gold_standard", "computed", "test",
                       inputs={seed.asset: seed.id})
        decision = Version("prod/decide_matches@saved", "prod/decide_matches", "computed", "test",
                           inputs={gold.asset: gold.id})
        versions = {v.id: v for v in (seed, gold, decision)}
        recorded = []
        registry = SimpleNamespace(get=versions.get, run_output=lambda *_: None, official=lambda _: None,
                                   add=recorded.append, set_run_output=lambda *args, **kwargs: None)
        files = {(seed.id, "openalex_recent.jsonl"): self.seed,
                 (decision.id, "correspondences.jsonl"): self.matches}
        uploaded = set()
        store = SimpleNamespace(fetch=lambda v, name: files[v.id, name],
                                upload=lambda path, key: uploaded.add(path.name),
                                put_text=lambda *_: None, put_json=lambda *_: None, url=lambda key: key)
        write_jsonl(self.seed, [{"source": "openalex", "source_id": "A1"}])
        write_jsonl(self.matches, [{"openalex_id": "A1", "source": "dblp", "source_id": "d1"}])

        key = dg.AssetKey(["prod", "cluster_sizes"])
        asset = definitions("prod").get_assets_def(key)
        config = {"ops": {"prod__cluster_sizes": {"config": {"decision_version": decision.id}}}}
        with patch.object(stages, "env", return_value=(store, registry)), \
                patch.object(assets_fusion, "env", return_value=(store, registry)), \
                patch.object(stages, "get_runtime_settings", return_value=SimpleNamespace(
                    data=self.output, repo=self.output, user="test")), \
                patch.object(stages, "provenance", return_value=({"dirty": True, "changed_files": []}, "")):
            result = dg.materialize([asset], run_config=config)

        self.assertTrue(result.success)
        version, = recorded
        self.assertEqual(version.inputs, {seed.asset: seed.id, decision.asset: decision.id})
        self.assertEqual(version.metrics["largest_cluster"], 2)
        self.assertEqual(uploaded, {"clusters.jsonl", "cluster_size_distribution.csv"})
