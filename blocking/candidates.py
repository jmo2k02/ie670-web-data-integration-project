"""Generate, evaluate, and export PyDI candidate pairs."""

import csv
import json
import sqlite3
import time
import unicodedata
from collections import defaultdict
from functools import lru_cache
from operator import attrgetter
from pathlib import Path

import pandas as pd
from PyDI.entitymatching.blocking import StandardBlocker

from overlap_analysis.normalization import normalize_title

from .records import Record


CONFIGS = {"surname_initial": 1, "names_and_titles": 3, "names_titles_and_rare_tokens": 7}
ROUTES = {1: "surname_initial", 2: "shared_title", 4: "rare_name_token"}
TITLE_CAP = 30
TOKEN_CAP = 180
TARGET = 0.97


@lru_cache(maxsize=250_000)
def name_tokens(name: str) -> tuple[str, ...]:
    decomposed = unicodedata.normalize("NFKD", name)
    return tuple(normalize_title("".join(c for c in decomposed if not unicodedata.combining(c))).split())


def surname_initial(record: Record) -> set[str]:
    keys = set()
    for name in record.names:
        tokens = name_tokens(name)
        if len(tokens) > 1:
            if len(tokens[-1]) > 1:
                keys.add(tokens[-1] + "|" + tokens[0][0])
            if len(tokens[0]) > 1:
                keys.add(tokens[0] + "|" + tokens[-1][0])
    return keys


def rare_name_tokens(record: Record) -> set[str]:
    return {token for name in record.names for token in name_tokens(name)
            if len(token) >= 2 and token not in {"de", "da", "di", "van", "von", "al", "jr", "sr"}}


BLOCKING_SPECS = (
    (1, surname_initial, None),
    (2, attrgetter("titles"), TITLE_CAP),
    (4, rare_name_tokens, TOKEN_CAP),
)


def key_index(records: dict[str, Record], keys) -> dict[str, list[str]]:
    index = defaultdict(list)
    for source_id, record in records.items():
        for key in sorted(keys(record)):
            index[key].append(source_id)
    return index


def init_db(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE candidates (id1 TEXT, id2 TEXT, routes INTEGER,
                                 PRIMARY KEY (id1, id2)) WITHOUT ROWID;
        CREATE TABLE reference (id1 TEXT, id2 TEXT, split TEXT,
                                PRIMARY KEY (id1, id2)) WITHOUT ROWID;
    """)


def build_candidates(db: sqlite3.Connection, left, right, scratch: Path) -> tuple[dict, dict[int, set[str]]]:
    diagnostics, retained_by_route = {}, {}
    for bit, keys, cap in BLOCKING_SPECS:
        started = time.perf_counter()
        left_index, right_index = key_index(left, keys), key_index(right, keys)
        common = sorted(left_index.keys() & right_index.keys())
        retained = [key for key in common if cap is None or len(left_index[key]) + len(right_index[key]) <= cap]
        retained_by_route[bit] = set(retained)
        candidate_rows = 0
        largest = max((len(left_index[key]) * len(right_index[key]) for key in retained), default=0)
        route = ROUTES[bit]
        if retained:
            frames = [
                pd.DataFrame(((source_id, key) for key in retained for source_id in index[key]),
                             columns=["source_id", "key"])
                for index in (left_index, right_index)
            ]
            blocker = StandardBlocker(*frames, on=["key"], id_column="source_id",
                                      output_dir=str(scratch / route))
            for batch in blocker:
                db.executemany("""
                    INSERT INTO candidates VALUES (?, ?, ?)
                    ON CONFLICT(id1, id2) DO UPDATE SET routes = routes | excluded.routes
                    """, ((a, b, bit) for a, b in batch[["id1", "id2"]].itertuples(index=False, name=None)))
                candidate_rows += len(batch)
            db.commit()
            del blocker, frames
        diagnostics[route] = {
            "common_keys": len(common), "retained_keys": len(retained),
            "largest_block_pairs": largest, "candidate_rows_before_deduplication": candidate_rows,
            "seconds": round(time.perf_counter() - started, 3),
        }
        print(f"  {route}: {candidate_rows:,} emitted pair rows", flush=True)
    return diagnostics, retained_by_route


def blocking_metrics(db: sqlite3.Connection, mask: int, split: str, all_pairs: int) -> dict:
    candidates = db.execute("SELECT count(*) FROM candidates WHERE routes & ?", (mask,)).fetchone()[0]
    known, kept = db.execute("""
        SELECT count(*), coalesce(sum(CASE WHEN c.routes & ? THEN 1 ELSE 0 END), 0)
        FROM reference r LEFT JOIN candidates c USING (id1, id2) WHERE r.split = ?
        """, (mask, split)).fetchone()
    return {
        "candidate_pairs": candidates, "all_pairs": all_pairs,
        "reduction_ratio": 1 - candidates / all_pairs,
        "reference_matches": known, "retained_reference_matches": kept,
        "missed_reference_matches": known - kept, "pair_completeness": kept / known if known else None,
    }


def choose_configuration(validation: dict) -> str:
    eligible = {key: m for key, m in validation.items() if (m["pair_completeness"] or 0) > TARGET}
    if eligible:
        return min(eligible, key=lambda key: eligible[key]["candidate_pairs"])
    return min(validation, key=lambda key: (
        -(validation[key]["pair_completeness"] or 0), validation[key]["candidate_pairs"]
    ))


def write_candidates(
    db: sqlite3.Connection, mask: int, path: Path,
    left: dict[str, Record], right: dict[str, Record], retained_by_route: dict[int, set[str]],
) -> None:
    route_names = {bits: "|".join(name for bit, name in ROUTES.items() if bits & bit)
                   for bits in range(1, 8)}
    selected_keys = {}
    for bit, make_keys, _ in BLOCKING_SPECS:
        if mask & bit:
            retained = retained_by_route[bit]
            left_keys = {identifier: make_keys(record) & retained for identifier, record in left.items()}
            right_keys = {identifier: make_keys(record) & retained for identifier, record in right.items()}
            selected_keys[bit] = left_keys, right_keys

    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["id1", "id2", "blocking_routes", "blocking_keys"])
        for a, b, routes in db.execute(
            "SELECT id1, id2, routes FROM candidates WHERE routes & ? ORDER BY id1, id2", (mask,)
        ):
            shared = set()
            for bit, (left_keys, right_keys) in selected_keys.items():
                if routes & bit:
                    shared.update(left_keys[a] & right_keys[b])
            writer.writerow([a, b, route_names[routes & mask], json.dumps(sorted(shared), ensure_ascii=False)])
