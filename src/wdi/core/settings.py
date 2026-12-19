"""Typed runtime connection settings and pipeline configuration via pydantic-settings."""

from __future__ import annotations

import os
from contextvars import ContextVar
from functools import cache
from pathlib import Path
from typing import Literal

from psycopg.conninfo import make_conninfo
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from wdi import DATA, ROOT

CONFIG_EXAMPLE_PATH = ROOT / "config.example.yaml"
_CONFIG_PATH_OVERRIDE: ContextVar[Path | None] = ContextVar("_CONFIG_PATH_OVERRIDE", default=None)


def endpoint_url(endpoint: str) -> str:
    return endpoint if endpoint.startswith(("http://", "https://")) else f"https://{endpoint}"


class RuntimeSettings(BaseSettings):
    """Connection settings loaded from environment variables and `.env` (or `WDI_ENV_FILE`)."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        frozen=True,
    )

    s3_bucket: str = Field(validation_alias="S3_BUCKET_NAME")
    s3_prefix: str = Field(default="ie670-wdi", validation_alias="S3_PREFIX")
    s3_endpoint: str = Field(validation_alias="S3_ENDPOINT")
    s3_region: str | None = Field(default=None, validation_alias="S3_REGION")
    s3_access_key: str = Field(validation_alias="S3_ACCESS_KEY_ID")
    s3_secret_key: str = Field(validation_alias="S3_SECRET_ACCESS_KEY")

    postgres_host: str = Field(validation_alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, validation_alias="POSTGRES_PORT")
    postgres_db: str = Field(default="postgres", validation_alias="POSTGRES_DB")
    postgres_user: str = Field(validation_alias="POSTGRES_USER")
    postgres_password: str = Field(validation_alias="POSTGRES_PASSWORD")
    postgres_sslmode: str = Field(default="require", validation_alias="POSTGRES_SSLMODE")

    user: str = Field(default="unknown", validation_alias="WDI_USER")
    data: Path = Field(default=DATA, validation_alias="WDI_DATA")
    repo: Path = Field(default=ROOT, validation_alias="WDI_REPO")

    @field_validator(
        "s3_bucket",
        "s3_endpoint",
        "s3_access_key",
        "s3_secret_key",
        "postgres_host",
        "postgres_user",
        "postgres_password",
        mode="after",
    )
    @classmethod
    def _non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("setting must not be empty (copy .env.example to .env and fill it in)")
        return cleaned

    @field_validator("s3_prefix", mode="after")
    @classmethod
    def _clean_prefix(cls, value: str) -> str:
        return value.strip("/")

    @field_validator("s3_endpoint", mode="after")
    @classmethod
    def _normalize_endpoint(cls, value: str) -> str:
        return endpoint_url(value)

    @field_validator("s3_region", mode="after")
    @classmethod
    def _clean_region(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("user", mode="after")
    @classmethod
    def _default_user(cls, value: str) -> str:
        return value.strip() or "unknown"

    @property
    def pg_conninfo(self) -> str:
        return make_conninfo(
            host=self.postgres_host,
            port=str(self.postgres_port),
            dbname=self.postgres_db,
            user=self.postgres_user,
            password=self.postgres_password,
            sslmode=self.postgres_sslmode,
        )


@cache
def get_runtime_settings() -> RuntimeSettings:
    """Return cached runtime connection settings, honoring `WDI_ENV_FILE` when set."""
    env_file = os.environ.get("WDI_ENV_FILE")
    if env_file is not None:
        return RuntimeSettings(_env_file=Path(env_file) if env_file else None)
    return RuntimeSettings()


# --- pipeline stage configuration ------------------------------------------------------------------


class DblpConfig(BaseModel):
    min_ai_papers: int = 3
    ai_venues: dict[str, str] = Field(default_factory=dict)
    ai_journals: dict[str, dict[str, str]] = Field(default_factory=dict)


class OpenAlexConfig(BaseModel):
    min_ai_share: float = 0.0
    ai_subfields: list[str] = Field(default_factory=list)


class OpenAlexWorksConfig(BaseModel):
    seed_min_ai_share: float = 0.0
    seed_ai_subfields: list[str] = Field(default_factory=list)
    max_works_per_author: int = 200
    sort: str = "publication_date:desc"
    authors_per_request: int = 100
    max_authors: int = 0
    requests_per_second: float = 8.0
    parallel_requests: int = 4


class OrcidRecordsConfig(BaseModel):
    max_ids: int = 0
    requests_per_second: float = 12.0
    parallel_requests: int = 8


class OrcidExportConfig(BaseModel):
    work_types: list[str] = Field(default_factory=list)


class OverlapConfig(BaseModel):
    affiliation_stopwords: list[str] = Field(default_factory=list)
    min_shared_dois: int = 5
    sample_size: int = 50
    seed: int = 42


class BlockingConfig(BaseModel):
    target_pair_completeness: float = 0.97
    min_title_tokens: int = 4
    title_cap: int = 30
    token_cap: int = 180
    split_seed: str = "ie670-blocking-v1"


class SimilarityMetricsConfig(BaseModel):
    min_title_tokens: int = 4
    affiliation_stopwords: list[str] = Field(default_factory=list)


class ProbingConfig(BaseModel):
    random_test: list[int] = Field(default_factory=lambda: [100, 150])
    random_train_validation: list[int] = Field(default_factory=lambda: [100, 150])
    corner_test: int = 125
    corner_train_validation: int = 250
    seed: int = 42
    base_probe: dict[str, str] = Field(default_factory=dict)
    non_linear_name_gate: float = 0.8
    band_f1: float = 0.9
    display_titles: int = 20
    min_title_tokens: int = 4


class GoldStandardConfig(BaseModel):
    strategy: Literal["metric", "boundary", "id_rule"] = "metric"


class CombineScoresConfig(BaseModel):
    feature_sets: list[str] = Field(default_factory=lambda: ["name", "name_works", "all"])
    matchers: list[str] = Field(default_factory=lambda: ["rule", "logreg", "random_forest", "xgboost"])
    rule_weights: dict[str, float] = Field(default_factory=dict)
    seed: int = 42


class DecideMatchesConfig(BaseModel):
    thresholds: list[float] = Field(default_factory=list)
    selections: list[str] = Field(default_factory=list)


class MatchingEvaluationConfig(BaseModel):
    baseline_min_shared_titles: int = 5
    hand_check_pairs: int = 50
    seed: int = 42


class DataFusionConfig(BaseModel):
    last_valid_year: int = 2027
    debug: bool = False


class RobustnessConfig(BaseModel):
    decide_matches: str = ""
    gold_standard: str = ""
    combine_scores: str = ""
    data_fusion: str = ""
    dblp_dump: str = ""
    orcid_export: str = ""


class DevSampleConfig(BaseModel):
    dblp_persons: int = 300
    openalex_random_authors: int = 300
    seed: int = 42


class PipelineConfig(BaseSettings):
    """Typed pipeline parameters layered across init, environment, `config.yaml`, and `config.example.yaml`."""

    model_config = SettingsConfigDict(
        env_prefix="WDI_",
        env_nested_delimiter="__",
        nested_model_default_partial_update=True,
        extra="ignore",
    )

    dblp: DblpConfig = Field(default_factory=DblpConfig)
    openalex: OpenAlexConfig = Field(default_factory=OpenAlexConfig)
    openalex_works: OpenAlexWorksConfig = Field(default_factory=OpenAlexWorksConfig)
    orcid_records: OrcidRecordsConfig = Field(default_factory=OrcidRecordsConfig)
    orcid_export: OrcidExportConfig = Field(default_factory=OrcidExportConfig)
    overlap: OverlapConfig = Field(default_factory=OverlapConfig)
    blocking: BlockingConfig = Field(default_factory=BlockingConfig)
    similarity_metrics: SimilarityMetricsConfig = Field(default_factory=SimilarityMetricsConfig)
    probing: ProbingConfig = Field(default_factory=ProbingConfig)
    gold_standard: GoldStandardConfig = Field(default_factory=GoldStandardConfig)
    combine_scores: CombineScoresConfig = Field(default_factory=CombineScoresConfig)
    decide_matches: DecideMatchesConfig = Field(default_factory=DecideMatchesConfig)
    matching_evaluation: MatchingEvaluationConfig = Field(default_factory=MatchingEvaluationConfig)
    data_fusion: DataFusionConfig = Field(default_factory=DataFusionConfig)
    robustness: RobustnessConfig = Field(default_factory=RobustnessConfig)
    dev_sample: DevSampleConfig = Field(default_factory=DevSampleConfig)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        user_yaml = _CONFIG_PATH_OVERRIDE.get() or Path(os.environ.get("WDI_CONFIG", ROOT / "config.yaml"))
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(settings_cls, yaml_file=user_yaml),
            YamlConfigSettingsSource(settings_cls, yaml_file=CONFIG_EXAMPLE_PATH),
        )


def load_pipeline_config(config_path: Path | None = None) -> PipelineConfig:
    """Load the typed pipeline configuration, optionally overriding the user YAML path."""
    token = _CONFIG_PATH_OVERRIDE.set(config_path)
    try:
        return PipelineConfig()
    finally:
        _CONFIG_PATH_OVERRIDE.reset(token)
