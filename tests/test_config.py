"""Tests for typed configuration (RuntimeSettings and PipelineConfig) in wdi.core.settings."""

import pytest
import yaml
from pydantic import ValidationError

from wdi import ROOT
from wdi.core.settings import (
    CONFIG_EXAMPLE_PATH,
    PipelineConfig,
    RuntimeSettings,
    endpoint_url,
    get_runtime_settings,
    load_pipeline_config,
)


def test_pipeline_config_matches_config_example_yaml():
    template = yaml.safe_load(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
    cfg = load_pipeline_config(ROOT / "nonexistent-config.yaml")
    dumped = cfg.model_dump()
    assert dumped == template
    assert cfg.data_fusion.last_valid_year == 2027
    assert cfg.data_fusion.debug is False


def test_partial_nested_yaml_overrides_preserve_sibling_defaults(tmp_path, monkeypatch):
    template = yaml.safe_load(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
    override = tmp_path / "config.yaml"
    override.write_text(
        yaml.safe_dump({"dblp": {"min_ai_papers": 7}, "data_fusion": {"debug": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("WDI_CONFIG", str(override))
    cfg = load_pipeline_config()
    assert cfg.dblp.min_ai_papers == 7
    assert cfg.dblp.ai_venues == template["dblp"]["ai_venues"]
    assert cfg.dblp.ai_journals == template["dblp"]["ai_journals"]
    assert cfg.data_fusion.debug is True
    assert cfg.data_fusion.last_valid_year == 2027
    assert cfg.gold_standard.model_dump() == template["gold_standard"]


def test_env_overrides_take_precedence_over_yaml(tmp_path, monkeypatch):
    override = tmp_path / "config.yaml"
    override.write_text(yaml.safe_dump({"dblp": {"min_ai_papers": 7}}), encoding="utf-8")
    monkeypatch.setenv("WDI_CONFIG", str(override))
    monkeypatch.setenv("WDI_DBLP__MIN_AI_PAPERS", "11")
    monkeypatch.setenv("WDI_DATA_FUSION__LAST_VALID_YEAR", "2028")
    cfg = load_pipeline_config()
    assert cfg.dblp.min_ai_papers == 11
    assert cfg.data_fusion.last_valid_year == 2028
    # Init arguments still take highest precedence
    direct = PipelineConfig(dblp={"min_ai_papers": 2})
    assert direct.dblp.min_ai_papers == 2


def test_runtime_settings_loads_env_file_and_normalizes_values(tmp_path, monkeypatch):
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "\n".join([
            "S3_BUCKET_NAME=my-bucket",
            "S3_ACCESS_KEY_ID=ak",
            "S3_SECRET_ACCESS_KEY=sk",
            "S3_ENDPOINT=s3.example.com",
            "S3_PREFIX=/team/project/",
            "POSTGRES_HOST=db.example.com",
            "POSTGRES_PORT=6432",
            "POSTGRES_USER=alice",
            "POSTGRES_PASSWORD=secret",
            "WDI_USER=Alice",
            "EXTRA_UNRELATED_VAR=ignored",
        ]) + "\n",
        encoding="utf-8",
    )
    for var in (
        "S3_BUCKET_NAME", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_ENDPOINT",
        "S3_PREFIX", "S3_REGION", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_SSLMODE", "WDI_USER",
        "WDI_DATA", "WDI_REPO",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("WDI_ENV_FILE", str(env_file))
    get_runtime_settings.cache_clear()
    try:
        s = get_runtime_settings()
        assert s.s3_bucket == "my-bucket"
        assert s.s3_prefix == "team/project"
        assert s.s3_endpoint == "https://s3.example.com"
        assert s.user == "Alice"
        assert "host=db.example.com" in s.pg_conninfo
        assert "port=6432" in s.pg_conninfo
        assert endpoint_url("http://localhost:9000") == "http://localhost:9000"
    finally:
        get_runtime_settings.cache_clear()


def test_runtime_settings_rejects_empty_required_values():
    with pytest.raises(ValidationError):
        RuntimeSettings(
            _env_file=None,
            S3_BUCKET_NAME=" ",
            S3_ACCESS_KEY_ID="ak",
            S3_SECRET_ACCESS_KEY="sk",
            S3_ENDPOINT="s3.example.com",
            POSTGRES_HOST="localhost",
            POSTGRES_USER="u",
            POSTGRES_PASSWORD="p",
        )
