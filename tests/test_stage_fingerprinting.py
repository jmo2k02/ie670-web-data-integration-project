"""Tests for automatic AST-based stage code fingerprinting in wdi.pipeline.stages."""

from pathlib import Path

import pytest

from wdi.pipeline.assets import DATASETS, SOURCES, STAGES
from wdi.pipeline.stages import CODE, resolve_stage_code, stage_code_hashes


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_resolve_stage_code_handles_transitive_relative_local_and_cyclic_imports(tmp_path):
    _write(tmp_path, "__init__.py", "DATA = 'data'\n")
    _write(tmp_path, "core/__init__.py", "")
    _write(tmp_path, "core/schema.py", "from wdi import DATA\n")
    _write(tmp_path, "pipeline/__init__.py", "")
    _write(tmp_path, "pipeline/stages.py", "def env(): ...\n")
    _write(
        tmp_path,
        "domain/__init__.py",
        "from .entry import run\n",
    )
    _write(
        tmp_path,
        "domain/entry.py",
        "\n".join([
            "import json",
            "import wdi.domain.helper",
            "from ..core import schema",
            "from wdi.pipeline import stages  # must be excluded",
            "def run():",
            "    from . import lazy_dep",
            "    return (schema, lazy_dep, stages)",
        ]) + "\n",
    )
    _write(tmp_path, "domain/helper.py", "from . import entry  # cycle\n")
    _write(tmp_path, "domain/lazy_dep.py", "VALUE = 1\n")

    resolved = resolve_stage_code(["wdi.domain"], code_root=tmp_path)
    assert resolved == sorted(resolved)
    assert resolved == [
        "__init__.py",
        "core/__init__.py",
        "core/schema.py",
        "domain/__init__.py",
        "domain/entry.py",
        "domain/helper.py",
        "domain/lazy_dep.py",
    ]
    assert not any(f.startswith("pipeline/") for f in resolved)

    hashes = stage_code_hashes(["wdi.domain"], code_root=tmp_path)
    assert list(hashes) == resolved
    assert all(len(h) == 64 for h in hashes.values())

    # Modifying a transitive dependency changes its hash
    _write(tmp_path, "domain/lazy_dep.py", "VALUE = 2\n")
    updated = stage_code_hashes(["wdi.domain"], code_root=tmp_path)
    assert updated["domain/lazy_dep.py"] != hashes["domain/lazy_dep.py"]


def test_resolve_stage_code_rejects_unknown_or_pipeline_entrypoints(tmp_path):
    _write(tmp_path, "pipeline/stages.py", "")
    with pytest.raises(ValueError, match="Unknown or excluded"):
        resolve_stage_code(["wdi.does_not_exist"], code_root=tmp_path)
    with pytest.raises(ValueError, match="Unknown or excluded"):
        resolve_stage_code(["wdi.pipeline.stages"], code_root=tmp_path)


def test_all_declared_stages_and_refreshable_sources_resolve_cleanly():
    for stage in STAGES:
        files = stage.code
        assert files, f"stage {stage.name} has no resolved code files"
        assert files == sorted(files)
        assert not any(f.startswith("pipeline/") for f in files), f"{stage.name}: {files}"
        assert all((CODE / f).is_file() for f in files)

    for source in SOURCES:
        if source.refresh is not None:
            files = source.code
            assert files, f"refreshable source {source.name} has no resolved code files"
            assert not any(f.startswith("pipeline/") for f in files)

    # Key sanity checks on transitive coverage
    assert "core/schema.py" in DATASETS["prod/dblp_unified"].code
    assert "translation/dblp.py" in DATASETS["prod/dblp_unified"].code
    assert "sources/dblp.py" in DATASETS["prod/dblp_unified"].code

    robustness_files = set(DATASETS["prod/robustness"].code)
    assert {
        "reports/robustness/__init__.py",
        "reports/robustness/prepare.py",
        "reports/robustness/counterfactual.py",
        "reports/robustness/diff.py",
        "data_fusion/fusion.py",
        "identity_resolution/blocking.py",
        "identity_resolution/combine_scores.py",
        "identity_resolution/decide_matches.py",
        "identity_resolution/evaluation.py",
        "identity_resolution/gold_standard.py",
        "identity_resolution/similarity_metrics.py",
        "translation/dblp.py",
        "translation/orcid.py",
        "core/schema.py",
    } <= robustness_files
