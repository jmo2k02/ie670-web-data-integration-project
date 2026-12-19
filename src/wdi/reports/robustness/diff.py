"""Record diffing, identification comparison, fused-author attribution, and Dagster metrics for robustness."""

import json
import math
from collections import Counter
from pathlib import Path

from wdi.core.schema import ATTRIBUTES, read
from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution.records import TARGETS

STATUSES = ("same", "new", "lost", "switched", "none")
FUSED_ATTRIBUTES = [c for c in datafusion.COLUMN_ORDER if c != "openalex_id" and not c.startswith("_")]
EXAMPLES = 5  # works added or removed listed per record


def work_keys(works) -> set:
    """The works as the set of (normalized title, year), with the normalization of the fusion."""
    out = set()
    for w in works or []:
        title, year = (w.get("title"), w.get("year")) if isinstance(w, dict) else (w[0], w[2])
        out.add((datafusion.normalize_fusion_title(title), number(year)))
    return out


def number(value):
    """Numbers compared as numbers (the fusion writes 1108.0 for 1108), missing values as None."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def comparable(attribute: str, value):
    if attribute == "works":
        return work_keys(value)
    if attribute == "name_variants":
        return frozenset(value or [])
    return number(value)


def differences(old: dict, new: dict, attributes) -> dict:
    """{attribute: (old, new)} of the attributes that differ; works as the works removed and added."""
    out = {}
    for a in attributes:
        before, after = comparable(a, old.get(a)), comparable(a, new.get(a))
        if before != after:
            if a == "works":
                out[a] = {
                    "removed": len(before - after),
                    "added": len(after - before),
                    "removed_examples": sorted(map(list, before - after), key=str)[:EXAMPLES],
                    "added_examples": sorted(map(list, after - before), key=str)[:EXAMPLES],
                }
            elif a == "name_variants":
                out[a] = {"removed": sorted(before - after), "added": sorted(after - before)}
            else:
                out[a] = {"old": old.get(a), "new": new.get(a)}
    return out


def by_id(path: Path, ids: set | None = None) -> dict[str, dict]:
    """The records of a unified file by source_id (the last of an id that occurs twice, as records.candidates)."""
    return {r["source_id"]: r for r in read(path) if ids is None or r["source_id"] in ids}


def pct(n: int, total: int) -> float:
    return round(100 * n / total, 3) if total else 0.0


def profiles(old: dict[str, dict], new: dict[str, dict], ids: set) -> tuple[list[dict], dict]:
    """Per target record of a candidate pair: added, removed, changed (with its differences) or unchanged."""
    rows, attributes = [], list(ATTRIBUTES)
    for i in sorted(ids):
        if i not in old:
            rows.append({"source_id": i, "status": "added"})
        elif i not in new:
            rows.append({"source_id": i, "status": "removed"})
        else:
            diff = differences(old[i], new[i], attributes)
            rows.append({"source_id": i, "status": "changed" if diff else "unchanged", "changes": diff})
    status = Counter(r["status"] for r in rows)
    both = status["changed"] + status["unchanged"]
    per_attribute = Counter(a for r in rows for a in r.get("changes", {}))
    return rows, {
        "records": len(rows),
        **{f"records.{k}": status[k] for k in ("unchanged", "changed", "added", "removed")},
        "records_changed_pct": pct(len(rows) - status["unchanged"], len(rows)),
        **{f"records_changed_pct.{a}": pct(per_attribute[a], both) for a in attributes},
    }


def identification(old: dict | str | None, new: dict | str | None) -> str:
    """The status of one researcher and target from the target record matched before and now (None: none)."""
    if old is None and new is None:
        return "none"
    if old is None:
        return "new"
    if new is None:
        return "lost"
    return "same" if old == new else "switched"


def counted(statuses: list[str], seed: int) -> dict:
    n = Counter(statuses)
    return {
        **{s: n[s] for s in STATUSES},
        "identified_differently_pct": pct(n["new"] + n["lost"] + n["switched"], seed),
    }


def write_identification(seed_ids: list[str], per_target: dict, targets: dict, out_path: Path) -> None:
    """Write identification.jsonl for every seed researcher per target and populate targets[source][identified_*]."""
    with open(out_path, "w", encoding="utf-8") as out:
        for source in TARGETS:
            m, statuses = per_target[source], {"a": [], "b": []}
            for oa in seed_ids:
                old = m["old"].get(oa)
                row = {
                    "openalex_id": oa,
                    "target": source,
                    "old_id": old and old["source_id"],
                    "old_score": old and old["score"],
                }
                for variant in ("a", "b"):
                    new = m[variant].get(oa)
                    status = identification(row["old_id"], new and new["source_id"])
                    statuses[variant].append(status)
                    row |= {
                        f"status_{variant}": status,
                        f"new_id_{variant}": new and new["source_id"],
                        f"new_score_{variant}": new and new["score"],
                    }
                if row["status_a"] != "none":
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
            for variant in ("a", "b"):
                targets[source][f"identified_{variant}"] = counted(statuses[variant], len(seed_ids))


def write_profile_changes(
    base_records: dict[str, Path],
    new_records: dict[str, Path],
    per_target: dict,
    targets: dict,
    out_path: Path,
) -> dict[str, set[str]]:
    """Compare candidate-pair target records, write profiles_changed.jsonl, and return changed record ids."""
    changed_records = {}
    with open(out_path, "w", encoding="utf-8") as out:
        for source in TARGETS:
            ids = per_target[source]["candidate_ids"]
            rows, numbers = profiles(by_id(base_records[source], ids), by_id(new_records[source], ids), ids)
            targets[source]["profiles"] = numbers
            changed_records[source] = {r["source_id"] for r in rows if r["status"] != "unchanged"}
            out.writelines(
                json.dumps({"target": source, **r}, ensure_ascii=False, default=str) + "\n"
                for r in rows
                if r["status"] != "unchanged"
            )
    return changed_records


def cause(oa: str, per_target: dict, changed_records: dict) -> str:
    """match_changed, source_changed or neither."""
    if any(
        identification(m["old"].get(oa, {}).get("source_id"), m["a"].get(oa, {}).get("source_id"))
        not in ("same", "none")
        for m in per_target.values()
    ):
        return "match_changed"
    if any(m["old"][oa]["source_id"] in changed_records[t] for t, m in per_target.items() if oa in m["old"]):
        return "source_changed"
    return "neither"


def fused_changes(old_path: Path, new_path: Path, per_target: dict, changed_records: dict, out: Path) -> dict:
    """Per fused author (by OpenAlex id) of either fusion: added, removed or changed, its differences and cause."""
    old, new = ({r["openalex_id"]: r for r in read(p)} for p in (old_path, new_path))
    status, causes, per_attribute, both = Counter(), Counter(), Counter(), 0
    with open(out, "w", encoding="utf-8") as f:
        for oa in sorted(old.keys() | new.keys()):
            if oa not in new:
                row = {"openalex_id": oa, "status": "removed"}
            elif oa not in old:
                row = {"openalex_id": oa, "status": "added"}
            else:
                both += 1
                diff = differences(old[oa], new[oa], FUSED_ATTRIBUTES)
                per_attribute.update(diff.keys())
                row = {"openalex_id": oa, "status": "changed" if diff else "unchanged", "changes": diff}
            status[row["status"]] += 1
            if row["status"] != "unchanged":
                row["cause"] = cause(oa, per_target, changed_records)
                causes[row["cause"]] += 1
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    total = len(old.keys() | new.keys())
    return {
        "authors_before": len(old),
        "authors_after": len(new),
        **{f"authors.{k}": status[k] for k in ("unchanged", "changed", "added", "removed")},
        "changed_pct": pct(total - status["unchanged"], total),
        **{f"changed_pct.{a}": pct(per_attribute[a], both) for a in FUSED_ATTRIBUTES},
        **{f"cause.{k}": causes[k] for k in ("match_changed", "source_changed", "neither")},
    }


def metrics(result: dict) -> dict:
    """The numbers of robustness.json that Dagster shows (and plots)."""
    m = {"control.reproduced": int(result["control"]["reproduced"])}
    for source, t in result["targets"].items():
        m |= {
            f"{source}.labelled_pairs_lost": t["labelled_pairs_lost"],
            f"{source}.candidate_pairs": t["blocking"]["candidate_pairs"],
            f"{source}.records_changed_pct": t["profiles"]["records_changed_pct"],
            **{f"{source}.{k}": v for k, v in t["profiles"].items() if k.startswith("records_changed_pct.") and v},
            f"{source}.winner_changed": int(t["winner_changed"]),
            f"{source}.threshold_changed": int(t["threshold_changed"]),
            f"{source}.selection_changed": int(t["selection_changed"]),
        }
        for variant in ("a", "b"):
            ident = t[f"identified_{variant}"]
            m |= {f"{source}.identified.{s}{'' if variant == 'a' else '.b'}": ident[s] for s in STATUSES[:4]}
            m[f"{source}.identified_differently_pct.{variant}"] = ident["identified_differently_pct"]
        m |= {f"{source}.test_f1.{k}": v["f1"] for k, v in t["test"].items()}
    f = result["fused"]
    m |= {f"fused.{k}": v for k, v in f.items() if k != "a" and (not k.startswith("changed_pct.") or v)}
    return m
