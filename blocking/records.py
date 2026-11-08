"""Read translated records and derive ORCID reference splits."""

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from overlap_analysis.normalization import normalize_orcid, normalize_title


MIN_TITLE_TOKENS = 4
SPLIT_SEED = "ie670-blocking-v1"


@dataclass(frozen=True, slots=True)
class Record:
    orcid: str | None
    names: tuple[str, ...]
    titles: frozenset[str]


def checked_orcid(value: object) -> str | None:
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
def clean_title(value: str) -> str:
    return normalize_title(value)


def read_records(path: Path, title_vocabulary: set[str] | None = None):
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
            names = tuple(
                name for name in (raw.get("name"), *(raw.get("name_variants") or []))
                if isinstance(name, str) and name.strip()
            )
            titles = set()
            for work in raw.get("works") or []:
                title = work.get("title")
                if not isinstance(title, str):
                    continue
                key = clean_title(title)
                if len(key.split()) >= MIN_TITLE_TOKENS and (
                    title_vocabulary is None or key in title_vocabulary
                ):
                    titles.add(key)
            records[source_id] = Record(checked_orcid(raw.get("orcid")), names, frozenset(titles))
    audit["conflicting_source_ids"] = len(conflicts)
    audit["accepted_records"] = len(records)
    audit["records_without_name_or_alias"] = sum(not r.names for r in records.values())
    audit["records_without_valid_orcid"] = sum(not r.orcid for r in records.values())
    audit["records_with_title_keys"] = sum(bool(r.titles) for r in records.values())
    if not records:
        raise ValueError(f"No usable source IDs in {path}")
    return records, {**audit, "sha256": digest.hexdigest()}


def split_for(orcid: str) -> str:
    value = int.from_bytes(hashlib.sha256(f"{SPLIT_SEED}:{orcid}".encode()).digest()[:8], "big") % 100
    return "train" if value < 60 else "validation" if value < 80 else "test"


def orcid_groups(records: dict[str, Record]):
    groups = defaultdict(list)
    for source_id, record in records.items():
        if record.orcid:
            groups[record.orcid].append(source_id)
    return groups


def reference_pairs(left: dict[str, Record], right: dict[str, Record]):
    a, b = orcid_groups(left), orcid_groups(right)
    common = a.keys() & b.keys()
    pairs = [
        (a[identifier][0], b[identifier][0], split_for(identifier))
        for identifier in sorted(common)
        if len(a[identifier]) == len(b[identifier]) == 1
    ]
    return pairs, len(common) - len(pairs)
