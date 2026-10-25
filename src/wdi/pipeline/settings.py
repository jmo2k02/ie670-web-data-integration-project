"""Connection settings from the environment (.env; see .env.example)."""

import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

from wdi import DATA, ROOT


def endpoint_url(endpoint: str) -> str:
    return endpoint if endpoint.startswith(("http://", "https://")) else f"https://{endpoint}"


@dataclass(frozen=True)
class Settings:
    s3_bucket: str
    s3_prefix: str
    s3_endpoint: str
    s3_region: str | None
    s3_access_key: str
    s3_secret_key: str
    pg_conninfo: str
    user: str
    data: Path = DATA
    repo: Path = ROOT

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(ROOT / ".env")  # for `uv run`; in Docker, compose passes the variables
        env = os.environ
        required = ["S3_BUCKET_NAME", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_ENDPOINT",
                    "POSTGRES_HOST", "POSTGRES_USER", "POSTGRES_PASSWORD"]
        if missing := [v for v in required if not env.get(v)]:
            raise RuntimeError(f"missing settings: {', '.join(missing)} (copy .env.example to .env and fill it in)")
        pg = make_conninfo(host=env["POSTGRES_HOST"], port=env.get("POSTGRES_PORT", "5432"),
                           dbname=env.get("POSTGRES_DB", "postgres"), user=env["POSTGRES_USER"],
                           password=env["POSTGRES_PASSWORD"], sslmode=env.get("POSTGRES_SSLMODE", "require"))
        return cls(
            s3_bucket=env["S3_BUCKET_NAME"], s3_prefix=env.get("S3_PREFIX", "ie670-wdi").strip("/"),
            s3_endpoint=endpoint_url(env["S3_ENDPOINT"]), s3_region=env.get("S3_REGION"),
            s3_access_key=env["S3_ACCESS_KEY_ID"], s3_secret_key=env["S3_SECRET_ACCESS_KEY"],
            pg_conninfo=pg, user=env.get("WDI_USER") or "unknown",
            data=Path(env.get("WDI_DATA", DATA)), repo=Path(env.get("WDI_REPO", ROOT)))


@cache
def settings() -> Settings:
    return Settings.from_env()
