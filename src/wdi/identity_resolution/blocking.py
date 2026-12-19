"""Blocking (WEB-12): which OpenAlex seed authors are compared with which DBLP or ORCID records.

Comparing every seed author with every record would mean about a billion pairs per source. Blocking keeps only
the pairs that share a key of one of three routes; PyDI's StandardBlocker builds the pairs of each route:

1. surname_initial: surname + first initial, in both name orders, from the name and every alias, with Unicode
   case and accent folding ('Wei Wang' -> wang|w and wei|w).
2. shared_title: an exact normalized publication title of at least min_title_tokens words that occurs for at
   most title_cap records of both sources together.
3. rare_name_token: one name token that occurs for at most token_cap records of both sources together.

Configuration 1 is route 1, configuration 2 adds route 2, configuration 3 adds route 3. The configuration with the
fewest candidate pairs that keeps more than target_pair_completeness of the validation references is chosen; the
test references are read once, for the chosen configuration only.

References are weak positive labels: a checksum-valid ORCID iD that occurs once in each source. The iD and DOIs are
never blocking keys. split_for() puts every iD into train, validation or test (60/20/20) by a fixed hash, so the
same person is in the same split in every comparison and in matching.

A temporary SQLite database deduplicates the pairs of the PyDI batches, so memory stays small.
"""

import csv
import hashlib
import html
import json
import random
import re
import sqlite3
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from operator import attrgetter
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

CONFIGS = {"surname_initial": 1, "names_and_titles": 3, "names_titles_and_rare_tokens": 7}
ROUTES = {1: "surname_initial", 2: "shared_title", 4: "rare_name_token"}
PARTICLES = {"de", "da", "di", "van", "von", "al", "jr", "sr"}
CANDIDATE_COLUMNS = ["id1", "id2", "blocking_routes", "blocking_keys"]
REFERENCE_COLUMNS = ["id1", "id2", "split", "reference", "candidate_retained"]
REVIEW_COLUMNS = ["split", "id1", "id2", "sample_reason", "openalex_name", "target_name", "shared_title_count",
                  "manual_label"]


# --- records ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Record:
    orcid: str | None
    names: tuple[str, ...]
    titles: frozenset[str]


def normalize_orcid(value: object) -> str | None:
    """Parse a bare ORCID iD or strict orcid.org URL into uppercase hyphenated form.

    Unlike `wdi.core.schema.bare_orcid` (regex search anywhere in a string for schema translation)
    and `wdi.sources.orcid_records.extract_orcid_id` (permissive API seed extraction), this rejects
    URLs from non-ORCID hosts and non-full-match strings so IR ground truth stays strict.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.lower().startswith(("https://", "http://")):
        parsed = urlsplit(text)
        if parsed.hostname not in {"orcid.org", "www.orcid.org"}:
            return None
        text = parsed.path.strip("/")
    text = text.upper()
    return text if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", text) else None


def checked_orcid(value: object) -> str | None:
    """Return the normalized ORCID iD only if its ISO 7064 (MOD 11-2) checksum is valid and non-placeholder.

    Intentionally stricter than `wdi.core.schema.bare_orcid` and `wdi.sources.orcid_records.extract_orcid_id`:
    IR evaluation and splitting require checksum-verified identifiers from strict ORCID URLs or bare strings.
    """
    identifier = normalize_orcid(value)
    if not identifier or identifier.startswith("0000-0000-0000"):
        return None
    digits = identifier.replace("-", "")
    total = 0
    for digit in digits[:-1]:
        total = (total + int(digit)) * 2
    check = (12 - total % 11) % 11
    return identifier if digits[-1] == ("X" if check == 10 else str(check)) else None


@lru_cache(maxsize=150_000)
def normalize_blocking_title(value: str) -> str:
    """Normalize a work title for IR blocking and matching (NFKC + HTML unescape + Unicode alnum + casefold).

    Example: `'Deep  Learning: A Survey'` -> `'deep learning a survey'`.
    Intentionally distinct from `wdi.data_fusion.fusion.normalize_fusion_title`, which applies NFKD and
    an ASCII-only regex without HTML entity decoding.
    """
    text = unicodedata.normalize("NFKC", html.unescape(value)).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def title_keys(works, min_tokens: int, vocabulary: set[str] | None = None) -> frozenset[str]:
    """The normalized titles of at least min_tokens words; only those in vocabulary, if given."""
    keys = set()
    for work in works or []:
        title = work.get("title")
        if isinstance(title, str):
            key = normalize_blocking_title(title)
            if len(key.split()) >= min_tokens and (vocabulary is None or key in vocabulary):
                keys.add(key)
    return frozenset(keys)


def read_records(path: Path, min_title_tokens: int, title_vocabulary: set[str] | None = None):
    """{source_id: Record} and an audit. Identical repeated rows count once; IDs with conflicting rows and rows
    without an ID are left out."""
    records, hashes, conflicts = {}, {}, set()
    audit = Counter()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for line_number, line in enumerate(stream, 1):
            digest.update(line)
            audit["input_rows"] += 1
            try:
                raw = json.loads(line)
                source_id = raw.get("source_id")
            except (ValueError, AttributeError) as error:
                raise ValueError(f"Invalid JSONL record in {path} at line {line_number}") from error
            if not isinstance(source_id, str) or not source_id.strip():
                audit["missing_source_id_rows"] += 1
                continue
            row_hash = hashlib.blake2b(line, digest_size=16).digest()
            if source_id in hashes:
                if row_hash == hashes[source_id]:
                    audit["exact_duplicate_rows"] += 1
                else:
                    conflicts.add(source_id)
                    records.pop(source_id, None)
                continue
            hashes[source_id] = row_hash
            names = tuple(name for name in (raw.get("name"), *(raw.get("name_variants") or []))
                          if isinstance(name, str) and name.strip())
            records[source_id] = Record(checked_orcid(raw.get("orcid")), names,
                                        title_keys(raw.get("works"), min_title_tokens, title_vocabulary))
    audit["conflicting_source_ids"] = len(conflicts)
    audit["accepted_records"] = len(records)
    audit["records_without_name_or_alias"] = sum(not r.names for r in records.values())
    audit["records_without_valid_orcid"] = sum(not r.orcid for r in records.values())
    audit["records_with_title_keys"] = sum(bool(r.titles) for r in records.values())
    if not records:
        raise ValueError(f"No usable source IDs in {path}")
    return records, {**audit, "sha256": digest.hexdigest()}


def split_for(orcid: str, seed: str) -> str:
    """train, validation or test (60/20/20) of a person, the same in every comparison."""
    value = int.from_bytes(hashlib.sha256(f"{seed}:{orcid}".encode()).digest()[:8], "big") % 100
    return "train" if value < 60 else "validation" if value < 80 else "test"


def orcid_groups(records: dict[str, Record]):
    groups = defaultdict(list)
    for source_id, record in records.items():
        if record.orcid:
            groups[record.orcid].append(source_id)
    return groups


def reference_pairs(left: dict[str, Record], right: dict[str, Record], seed: str):
    """(left id, right id, split) of every iD that occurs once on each side, and the number of shared iDs
    left out because they occur more than once."""
    a, b = orcid_groups(left), orcid_groups(right)
    common = a.keys() & b.keys()
    pairs = [(a[identifier][0], b[identifier][0], split_for(identifier, seed))
             for identifier in sorted(common) if len(a[identifier]) == len(b[identifier]) == 1]
    return pairs, len(common) - len(pairs)


# --- blocking keys ----------------------------------------------------------------------------------


@lru_cache(maxsize=250_000)
def name_tokens(name: str) -> tuple[str, ...]:
    decomposed = unicodedata.normalize("NFKD", name)
    return tuple(normalize_blocking_title("".join(c for c in decomposed if not unicodedata.combining(c))).split())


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
            if len(token) >= 2 and token not in PARTICLES}


def blocking_specs(c: dict):
    """(route bit, key function, cap on the records per key of both sources together, None: no cap)."""
    return ((1, surname_initial, None), (2, attrgetter("titles"), c["title_cap"]),
            (4, rare_name_tokens, c["token_cap"]))


# --- candidates -------------------------------------------------------------------------------------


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


def build_candidates(db: sqlite3.Connection, left, right, scratch: Path, c: dict) -> tuple[dict, dict[int, set[str]]]:
    """The pairs of every route into the candidates table, with the routes that found them as bits."""
    from PyDI.entitymatching.blocking import StandardBlocker

    diagnostics, retained_by_route = {}, {}
    for bit, keys, cap in blocking_specs(c):
        started = time.perf_counter()
        left_index, right_index = key_index(left, keys), key_index(right, keys)
        common = sorted(left_index.keys() & right_index.keys())
        retained = [key for key in common if cap is None or len(left_index[key]) + len(right_index[key]) <= cap]
        retained_by_route[bit] = set(retained)
        candidate_rows = 0
        largest = max((len(left_index[key]) * len(right_index[key]) for key in retained), default=0)
        route = ROUTES[bit]
        if retained:
            frames = [pd.DataFrame(((source_id, key) for key in retained for source_id in index[key]),
                                   columns=["source_id", "key"])
                      for index in (left_index, right_index)]
            blocker = StandardBlocker(*frames, on=["key"], id_column="source_id", output_dir=str(scratch / route))
            for batch in blocker:
                db.executemany("""
                    INSERT INTO candidates VALUES (?, ?, ?)
                    ON CONFLICT(id1, id2) DO UPDATE SET routes = routes | excluded.routes
                    """, ((a, b, bit) for a, b in batch[["id1", "id2"]].itertuples(index=False, name=None)))
                candidate_rows += len(batch)
            db.commit()
            del blocker, frames
        diagnostics[route] = {"common_keys": len(common), "retained_keys": len(retained),
                              "largest_block_pairs": largest, "candidate_rows_before_deduplication": candidate_rows,
                              "seconds": round(time.perf_counter() - started, 3)}
    return diagnostics, retained_by_route


def blocking_metrics(db: sqlite3.Connection, mask: int, split: str, all_pairs: int) -> dict:
    """Reduction ratio and pair completeness (WDI05, slide 37) of a configuration on the references of a split.
    References missed by every route count as missed."""
    candidates = db.execute("SELECT count(*) FROM candidates WHERE routes & ?", (mask,)).fetchone()[0]
    known, kept = db.execute("""
        SELECT count(*), coalesce(sum(CASE WHEN c.routes & ? THEN 1 ELSE 0 END), 0)
        FROM reference r LEFT JOIN candidates c USING (id1, id2) WHERE r.split = ?
        """, (mask, split)).fetchone()
    return {"candidate_pairs": candidates, "all_pairs": all_pairs, "reduction_ratio": 1 - candidates / all_pairs,
            "reference_matches": known, "retained_reference_matches": kept,
            "missed_reference_matches": known - kept, "pair_completeness": kept / known if known else None}


def choose_configuration(validation: dict, target: float) -> str:
    """The configuration with the fewest pairs above the target completeness; else the most complete one."""
    eligible = {key: m for key, m in validation.items() if (m["pair_completeness"] or 0) > target}
    if eligible:
        return min(eligible, key=lambda key: eligible[key]["candidate_pairs"])
    return min(validation, key=lambda key: (-(validation[key]["pair_completeness"] or 0),
                                            validation[key]["candidate_pairs"]))


def write_candidates(db: sqlite3.Connection, mask: int, path: Path, left: dict[str, Record],
                     right: dict[str, Record], retained_by_route: dict[int, set[str]], c: dict) -> None:
    """One row per pair of the configuration: id1 the OpenAlex source_id, id2 that of the other source, the
    routes that found it and the keys both share (JSON array)."""
    route_names = {bits: "|".join(name for bit, name in ROUTES.items() if bits & bit) for bits in range(1, 8)}
    selected_keys = {}
    for bit, make_keys, _ in blocking_specs(c):
        if mask & bit:
            retained = retained_by_route[bit]
            selected_keys[bit] = ({identifier: make_keys(record) & retained for identifier, record in left.items()},
                                  {identifier: make_keys(record) & retained for identifier, record in right.items()})
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(CANDIDATE_COLUMNS)
        for a, b, routes in db.execute(
                "SELECT id1, id2, routes FROM candidates WHERE routes & ? ORDER BY id1, id2", (mask,)):
            shared = set()
            for bit, (left_keys, right_keys) in selected_keys.items():
                if routes & bit:
                    shared.update(left_keys[a] & right_keys[b])
            writer.writerow([a, b, route_names[routes & mask], json.dumps(sorted(shared), ensure_ascii=False)])


def review_candidates(db, left, right, mask: int, path: Path, seed: str) -> None:
    """A queue for manual labels per split: reference pairs, missed references, similar names with another iD,
    random pairs. A different iD is a cue to inspect a pair, not a label."""
    rng = random.Random(seed)
    left_groups, right_groups = orcid_groups(left), orcid_groups(right)
    right_by_split = defaultdict(list)
    for identifier, ids in right_groups.items():
        if len(ids) == 1:
            right_by_split[split_for(identifier, seed)].append(ids[0])
    cases = []
    for split in ("train", "validation", "test"):
        positives = db.execute("""
            SELECT r.id1, r.id2, coalesce(c.routes & ?, 0)
            FROM reference r LEFT JOIN candidates c USING (id1, id2)
            WHERE r.split = ? ORDER BY r.id1
        """, (mask, split)).fetchall()
        selected = rng.sample(positives, min(60, len(positives)))
        cases.extend((split, a, b, "same_orcid_reference") for a, b, _ in selected)
        selected_pairs = {(a, b) for a, b, _ in selected}
        misses = [(a, b) for a, b, kept in positives if not kept and (a, b) not in selected_pairs]
        cases.extend((split, a, b, "missed_reference") for a, b in rng.sample(misses, min(50, len(misses))))
        anchors = [ids[0] for identifier, ids in left_groups.items()
                   if len(ids) == 1 and split_for(identifier, seed) == split]
        rng.shuffle(anchors)
        hard = []
        for a in anchors:
            options = [b for (b,) in db.execute(
                "SELECT id2 FROM candidates WHERE id1 = ? AND routes & ? AND routes & 1 ORDER BY id2", (a, mask))
                if right[b].orcid and right[b].orcid != left[a].orcid
                and len(right_groups[right[b].orcid]) == 1 and split_for(right[b].orcid, seed) == split]
            if options:
                hard.append((a, rng.choice(options)))
            if len(hard) >= 150:
                break
        cases.extend((split, a, b, "similar_name_needs_review") for a, b in hard)
        negatives = set()
        forbidden = {(a, b) for s, a, b, _ in cases if s == split}
        for _ in range(900):
            if not anchors or not right_by_split[split] or len(negatives) >= 90:
                break
            a, b = rng.choice(anchors), rng.choice(right_by_split[split])
            if left[a].orcid != right[b].orcid and (a, b) not in forbidden:
                negatives.add((a, b))
        cases.extend((split, a, b, "random_needs_review") for a, b in sorted(negatives))
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(REVIEW_COLUMNS)
        for split, a, b, reason in cases:
            writer.writerow([split, a, b, reason, next(iter(left[a].names), ""), next(iter(right[b].names), ""),
                             len(left[a].titles & right[b].titles), ""])


# --- the whole run ----------------------------------------------------------------------------------


def files(target: str) -> dict[str, str]:
    """The output files of one comparison of OpenAlex with target (dblp, orcid)."""
    return {"candidates": f"openalex_{target}_candidate_pairs.csv",
            "references": f"openalex_{target}_reference_pairs.csv",
            "review": f"openalex_{target}_review_queue.csv"}


def run_pair(out_dir: Path, left, right, target: str, c: dict) -> dict:
    """Blocking of OpenAlex (left) against one target source (right): writes its files() into out_dir."""
    seed = c["split_seed"]
    pairs, ambiguous = reference_pairs(left, right, seed)
    total = len(left) * len(right)
    names = files(target)
    with tempfile.TemporaryDirectory(prefix="blocking-", dir=out_dir) as temporary:
        scratch = Path(temporary)
        with sqlite3.connect(scratch / "pairs.sqlite3") as db:
            init_db(db)
            db.executemany("INSERT INTO reference VALUES (?, ?, ?)", pairs)
            routes, retained_by_route = build_candidates(db, left, right, scratch, c)
            validation = {key: blocking_metrics(db, mask, "validation", total) for key, mask in CONFIGS.items()}
            chosen = choose_configuration(validation, c["target_pair_completeness"])
            mask = CONFIGS[chosen]
            test = blocking_metrics(db, mask, "test", total)
            with (out_dir / names["references"]).open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(REFERENCE_COLUMNS)
                writer.writerows((a, b, split, "same_unambiguous_orcid", bool(kept)) for a, b, split, kept in
                                 db.execute("""SELECT r.id1, r.id2, r.split, coalesce(c.routes & ?, 0)
                                              FROM reference r LEFT JOIN candidates c USING (id1, id2)
                                              ORDER BY r.split, r.id1, r.id2""", (mask,)))
            write_candidates(db, mask, out_dir / names["candidates"], left, right, retained_by_route, c)
            review_candidates(db, left, right, mask, out_dir / names["review"], seed)
    return {"left_records": len(left), "right_records": len(right), "ambiguous_shared_orcids_excluded": ambiguous,
            "reference_split_counts": dict(Counter(split for _, _, split in pairs)), "route_diagnostics": routes,
            "validation": validation, "selected": chosen, "held_out_test": test}


def write_empty(out_dir: Path, target: str) -> None:
    """The files of a comparison whose target source has no version: headers only."""
    for name, header in zip(files(target).values(), (CANDIDATE_COLUMNS, REFERENCE_COLUMNS, REVIEW_COLUMNS)):
        with (out_dir / name).open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerow(header)


def run(openalex: Path, targets: dict[str, Path | None], out_dir: Path, c: dict, say=lambda m: None) -> dict:
    """Blocking of the OpenAlex seed against every target ({'dblp': path, 'orcid': path or None}). Writes the
    files() of each target and blocking.json into out_dir and returns the summary."""
    started = time.perf_counter()
    left, audit = read_records(openalex, c["min_title_tokens"])
    say(f"OpenAlex: {len(left):,} usable IDs")
    titles = {title for record in left.values() for title in record.titles}
    summary = {"input_audit": {"openalex": audit}, "pairs": {},
               "policy": {"target_pair_completeness_strictly_above": c["target_pair_completeness"],
                          "split_seed": c["split_seed"],
                          "reference": "unambiguous checksum-valid ORCID agreement; weak positive labels",
                          "split_percent": {"train": 60, "validation": 20, "test": 20},
                          "min_title_tokens": c["min_title_tokens"], "title_key_combined_cap": c["title_cap"],
                          "rare_name_key_combined_cap": c["token_cap"], "configuration_masks": CONFIGS}}
    for target, path in targets.items():
        if path is None:
            write_empty(out_dir, target)
            summary["pairs"][target] = {"skipped": f"no {target} version"}
            continue
        right, audit = read_records(path, c["min_title_tokens"], titles)
        summary["input_audit"][target] = audit
        say(f"OpenAlex -> {target}: {len(right):,} usable target IDs")
        summary["pairs"][target] = run_pair(out_dir, left, right, target, c)
        say(f"{target}: {json.dumps(summary['pairs'][target]['held_out_test'])}")
        del right
    summary["wall_seconds"] = round(time.perf_counter() - started, 3)
    (out_dir / "blocking.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def candidate_pairs(path: Path) -> pd.DataFrame:
    """The candidate pairs of a comparison: id1 (OpenAlex) and id2 (target) as strings."""
    return pd.read_csv(path, usecols=["id1", "id2"], dtype=str)
