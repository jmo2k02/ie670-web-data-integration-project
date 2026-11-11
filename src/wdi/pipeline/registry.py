"""The shared history in Postgres (next to Dagster's own tables, prefixed wdi_).

  wdi_versions      every version of every dataset, with the context it was made in
  wdi_run_outputs   which version each Dagster run produced or reused per dataset
  wdi_official      the official version per dataset
  wdi_promotions    every promotion: who made which version official, when, and what it replaced
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

SCHEMA = """
create table if not exists wdi_versions (
    id text primary key,
    asset text not null,
    kind text not null,               -- computed | source | external
    run_id text,
    created_at timestamptz not null,
    created_by text not null,
    fingerprint text,
    reusable boolean not null,
    git jsonb not null,
    config jsonb not null,
    inputs jsonb not null,            -- {asset: version id}
    files jsonb not null,             -- {file name: {"key", "size"}}
    metrics jsonb not null,
    origin jsonb not null,
    note text not null default ''
);
create index if not exists wdi_versions_asset on wdi_versions (asset, created_at desc);
create index if not exists wdi_versions_fingerprint on wdi_versions (asset, fingerprint) where reusable;
create table if not exists wdi_run_outputs (
    run_id text not null,
    asset text not null,
    version_id text not null references wdi_versions (id),
    reused boolean not null,
    primary key (run_id, asset)
);
create table if not exists wdi_official (
    asset text primary key,
    version_id text not null references wdi_versions (id),
    promoted_by text not null,
    promoted_at timestamptz not null
);
create table if not exists wdi_promotions (
    id bigserial primary key,
    asset text not null,
    version_id text not null references wdi_versions (id),
    previous_version_id text,
    promoted_by text not null,
    promoted_at timestamptz not null
);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Version:
    id: str
    asset: str
    kind: str
    created_by: str
    run_id: str | None = None
    created_at: datetime = field(default_factory=now)
    fingerprint: str | None = None
    reusable: bool = False
    git: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    origin: dict = field(default_factory=dict)
    note: str = ""

    @property
    def dir(self) -> str:
        """The folder of the version below versions/<asset>/ (the id without the dataset name)."""
        return self.id.split("@", 1)[1]

    def record(self) -> dict:
        return asdict(self)


JSON_FIELDS = ("git", "config", "inputs", "files", "metrics", "origin")


class Registry:
    def __init__(self, conninfo: str):
        self.conninfo = conninfo
        self._ready = False

    def connect(self):
        conn = psycopg.connect(self.conninfo, row_factory=dict_row, autocommit=False)
        if not self._ready:
            with conn.transaction():
                conn.execute(SCHEMA)
            self._ready = True
        return conn

    def add(self, v: Version) -> None:
        row = {k: Jsonb(val) if k in JSON_FIELDS else val for k, val in v.record().items()}
        cols = ", ".join(row)
        with self.connect() as conn:
            conn.execute(f"insert into wdi_versions ({cols}) values ({', '.join('%(' + c + ')s' for c in row)})", row)

    def update_metrics(self, version_id: str, metrics: dict) -> None:
        """Replace the metrics of a version, e.g. to add a record preview it was made without."""
        with self.connect() as conn:
            conn.execute("update wdi_versions set metrics = %s where id = %s", (Jsonb(metrics), version_id))

    def get(self, version_id: str) -> Version | None:
        with self.connect() as conn:
            row = conn.execute("select * from wdi_versions where id = %s", (version_id,)).fetchone()
        return Version(**row) if row else None

    def versions(self, asset: str, limit: int = 100) -> list[Version]:
        with self.connect() as conn:
            rows = conn.execute("select * from wdi_versions where asset = %s order by created_at desc limit %s",
                                (asset, limit)).fetchall()
        return [Version(**r) for r in rows]

    def find_reusable(self, asset: str, fingerprint: str) -> Version | None:
        """The newest reusable version of the asset with this fingerprint, made by anyone."""
        with self.connect() as conn:
            row = conn.execute("select * from wdi_versions where asset = %s and fingerprint = %s and reusable "
                               "order by created_at desc limit 1", (asset, fingerprint)).fetchone()
        return Version(**row) if row else None

    def set_run_output(self, run_id: str, asset: str, version_id: str, reused: bool) -> None:
        with self.connect() as conn:
            conn.execute("insert into wdi_run_outputs values (%s, %s, %s, %s) on conflict (run_id, asset) "
                         "do update set version_id = excluded.version_id, reused = excluded.reused",
                         (run_id, asset, version_id, reused))

    def run_output(self, run_id: str, asset: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("select version_id from wdi_run_outputs where run_id = %s and asset = %s",
                               (run_id, asset)).fetchone()
        return row["version_id"] if row else None

    def official(self, asset: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("select version_id from wdi_official where asset = %s", (asset,)).fetchone()
        return row["version_id"] if row else None

    def all_official(self) -> dict[str, dict]:
        with self.connect() as conn:
            rows = conn.execute("select * from wdi_official order by asset").fetchall()
        return {r["asset"]: r for r in rows}

    def promote(self, asset: str, version_id: str, user: str) -> str | None:
        """Make the version official; returns the version it replaced."""
        with self.connect() as conn, conn.transaction():
            prev = conn.execute("select version_id from wdi_official where asset = %s for update", (asset,)).fetchone()
            t = now()
            conn.execute("insert into wdi_promotions (asset, version_id, previous_version_id, promoted_by, promoted_at) "
                         "values (%s, %s, %s, %s, %s)", (asset, version_id, prev and prev["version_id"], user, t))
            conn.execute("insert into wdi_official values (%s, %s, %s, %s) on conflict (asset) do update set "
                         "version_id = excluded.version_id, promoted_by = excluded.promoted_by, "
                         "promoted_at = excluded.promoted_at", (asset, version_id, user, t))
        return prev and prev["version_id"]

    def promotions(self, asset: str) -> list[dict]:
        with self.connect() as conn:
            return conn.execute("select * from wdi_promotions where asset = %s order by promoted_at desc",
                                (asset,)).fetchall()
