"""Robustness to newer source data: identity resolution and fusion once more on newer DBLP and ORCID data, with the
same OpenAlex seed, the same labels and the same code, and how much the result changes and why.

The baseline is one run of the pipeline (its gold_standard, combine_scores, decide_matches and data_fusion, and the
records, candidate pairs and similarity metrics they read). Per target:

1. the refreshed source in the integrated schema (dblp.convert, orcid.convert, with the config of the baseline's
   dblp_unified);
2. blocking and similarity metrics with the configs of the baseline's versions;
3. the labels of the baseline (train, validation, test) joined by pair_id to the new candidate pairs; a labelled pair
   is lost only if blocking no longer produces it;
4. control: the baseline's winner (matcher, feature set, hyperparameters of models.json) fitted on the old similarity
   values with the baseline labels, decided with the baseline's threshold and selection, must give exactly the
   baseline's correspondences (else ControlFailed);
5. (b) the control model scores the new similarity values, same threshold and selection: the effect of the data;
6. (a) combine_scores and decide_matches again on the new values with the same labels (winner and threshold chosen
   anew, as a rerun of the pipeline would): data and retraining; (a) - (b) is the effect of retraining;
7. the fusion of (a) (datafusion.run);
8. (a) and (b) on the test pairs that still exist.

A record changed if any attribute of the integrated schema differs; works compare as the set of (normalized title,
year), with the normalization of the fusion. A researcher's identification per target is same (the same target
record), new (matched now, not before), lost (matched before, not now), switched (another record) or none (matched
neither time). The cause of a change of a fused author: match_changed if the identification is not same (or none)
for a target, else source_changed if a matched record changed, else neither (which would mean the fusion itself is
unstable).

Outputs: robustness.json (every number and the versions read), profiles_changed.jsonl, identification.jsonl,
fused_changes.jsonl, correspondences.jsonl and fused_authors.jsonl (of (a)).
"""

import json
import math
import gc
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from wdi.core.schema import ATTRIBUTES, read
from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution import blocking, combine_scores as cs, decide_matches as dm, evaluation as ev
from wdi.identity_resolution import gold_standard as gs, similarity_metrics as sm
from wdi.identity_resolution.records import TARGETS
from wdi.translation import dblp, orcid

OUTPUTS = ("robustness.json", "profiles_changed.jsonl", "identification.jsonl", "fused_changes.jsonl",
           "correspondences.jsonl", datafusion.FUSED_AUTHORS)
STATUSES = ("same", "new", "lost", "switched", "none")
FUSED_ATTRIBUTES = [c for c in datafusion.COLUMN_ORDER if c != "openalex_id" and not c.startswith("_")]
EXAMPLES = 5  # works added or removed listed per record


class ControlFailed(RuntimeError):
    """The baseline's winner refitted on the old data does not reproduce the baseline's correspondences."""


@dataclass
class Baseline:
    """The files of the baseline run (old data)."""
    openalex: Path  # openalex_recent.jsonl (the seed, the same for old and new)
    records: dict[str, Path]  # target -> unified records
    similarities: dict[str, Path]  # target -> similarity table
    gold: dict[str, Path]  # the OUTPUTS of gold_standard
    models: Path  # models.json of combine_scores
    decision: Path  # decision.json of decide_matches
    correspondences: Path  # correspondences.jsonl of decide_matches
    fused: Path  # fused_authors.jsonl of data_fusion


@dataclass
class Configs:
    dblp_unified: dict
    blocking: dict
    similarity_metrics: dict
    combine_scores: dict
    decide_matches: dict


# --- comparing records ------------------------------------------------------------------------------------------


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
                out[a] = {"removed": len(before - after), "added": len(after - before),
                          "removed_examples": sorted(map(list, before - after), key=str)[:EXAMPLES],
                          "added_examples": sorted(map(list, after - before), key=str)[:EXAMPLES]}
            elif a == "name_variants":
                out[a] = {"removed": sorted(before - after), "added": sorted(after - before)}
            else:
                out[a] = {"old": old.get(a), "new": new.get(a)}
    return out


def by_id(path: Path, ids: set | None = None) -> dict[str, dict]:
    """The records of a unified file by source_id (the last of an id that occurs twice, as records.candidates)."""
    return {r["source_id"]: r for r in read(path) if ids is None or r["source_id"] in ids}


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
    return rows, {"records": len(rows), **{f"records.{k}": status[k] for k in ("unchanged", "changed", "added",
                                                                               "removed")},
                  "records_changed_pct": pct(len(rows) - status["unchanged"], len(rows)),
                  **{f"records_changed_pct.{a}": pct(per_attribute[a], both) for a in attributes}}


def pct(n: int, total: int) -> float:
    return round(100 * n / total, 3) if total else 0.0


# --- matching -----------------------------------------------------------------------------------------------------


def labelled_pairs(source: str, table: pd.DataFrame, gold: dict[str, Path]) -> tuple[pd.DataFrame, pd.DataFrame,
                                                                                         dict]:
    """The train/validation and test pairs of the baseline that are candidate pairs of table, and how many were
    lost (no longer candidate pairs)."""
    ids = set(gs.pair_ids(source, table))
    out, lost = [], {}
    for name, splits in ((gs.GOLD, ("train", "validation")), (gs.TEST, ("test",))):
        pairs = gs.read_gold(gold[name], source, splits)
        kept = pairs[pairs.pair_id.isin(ids)].reset_index(drop=True)
        for split in splits:
            lost[split] = int((pairs.split == split).sum() - (kept.split == split).sum())
        out.append(gs.labelled(source, table, kept))
    return out[0], out[1], lost


def fixed_model(winner: dict, train: pd.DataFrame, weights: dict, seed: int):
    """The baseline's winner with its hyperparameters, fitted on train (as GridSearchCV refits the best one)."""
    columns = sm.FEATURE_SETS[winner["features"]]
    if winner["matcher"] == "rule":
        return lambda frame: cs.rule_score(frame, columns, weights)
    model, _ = cs.learner(winner["matcher"], seed)
    model.set_params(**winner["params"])
    model.fit(train[columns].astype(float), train.label)
    return lambda frame: model.predict_proba(frame[columns].astype(float))[:, 1]


def decided(table: pd.DataFrame, scores, threshold: float, selection: str) -> pd.DataFrame:
    scored = table[cs.PAIR].assign(score=scores)
    return dm.select(scored[scored.score >= threshold], selection)


def as_correspondences(source: str, final: pd.DataFrame, matcher: str) -> list[dict]:
    """The lines of correspondences.jsonl of decide_matches."""
    return [{"pair_id": f"{source}|{b}|{a}", "openalex_id": a, "source": source, "source_id": b,
             "score": round(float(score), 4), "matcher": matcher}
            for a, b, score in zip(final.openalex_id, final.source_id, final.score)]


def control_differences(expected: list[dict], got: list[dict]) -> dict:
    """What differs between the baseline's correspondences and the control's (pairs, then scores)."""
    old, new = ({r["pair_id"]: r["score"] for r in rows} for rows in (expected, got))
    scores = [p for p in old.keys() & new.keys() if old[p] != new[p]]
    return {"baseline": len(old), "control": len(new), "only_baseline": sorted(old.keys() - new.keys())[:20],
            "only_control": sorted(new.keys() - old.keys())[:20], "missing": len(old.keys() - new.keys()),
            "extra": len(new.keys() - old.keys()), "other_score": len(scores),
            "other_score_examples": [(p, old[p], new[p]) for p in sorted(scores)[:20]]}


def test_scores(test: pd.DataFrame, final: pd.DataFrame, world: gs.AllPairs) -> dict:
    """The test-set measures of matching_evaluation (PyDI's evaluator) and the F1 on all pairs of the test people."""
    is_final = pd.Series(test.index.isin(final.index), index=test.index)
    return {"pairs": len(test), **ev.gold_test(test, is_final), "all_pairs": world.score(final, "test")}


def new_world(openalex: Path, records: Path, candidates: Path, split_seed: str) -> gs.AllPairs:
    """The iD labels of the new candidate pairs and the new known pairs (gold_standard.pair_labels/known_matches)."""
    seed, target = gs.orcids(openalex), gs.orcids(records)
    table = gs.candidate_table(seed, target, candidates)
    return gs.AllPairs(gs.pair_labels(seed, target, table, split_seed)[["label", "target_split", "known"]],
                       gs.known_matches(seed, target, table, split_seed))


def identification(old: dict, new: dict) -> str:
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
    return {**{s: n[s] for s in STATUSES},
            "identified_differently_pct": pct(n["new"] + n["lost"] + n["switched"], seed)}


# --- the experiment ---------------------------------------------------------------------------------------------


def translate(dump: Path | None, export: Path | None, base: Baseline, c: Configs, out_dir: Path, say
              ) -> dict[str, Path]:
    """The refreshed sources in the integrated schema; a source without a refresh keeps its old records."""
    folder = out_dir / "new"
    folder.mkdir(parents=True, exist_ok=True)
    records = dict(base.records)
    if dump is not None:
        d = c.dblp_unified
        dblp.convert(dump, d["min_ai_papers"], name="dblp", out_dir=folder, venues=list(d["ai_venues"]),
                     journals={cat: list(js) for cat, js in d["ai_journals"].items()})
        records["dblp"] = folder / "dblp.jsonl"
    if export is not None:
        orcid.convert(export, name="orcid", out_dir=folder)
        records["orcid"] = folder / "orcid.jsonl"
    say(f"records: {', '.join(f'{t} {sum(1 for _ in open(p)):,}' for t, p in records.items())}")
    return records


def run(base: Baseline, dump: Path | None, export: Path | None, c: Configs, out_dir: Path, versions: dict,
        say=lambda m: None) -> dict:
    """The experiment (module docstring). dump: the refreshed DBLP dump (dblp.dtd next to it), export: the refreshed
    ORCID export; None keeps a source as it was. versions: the version ids read, for robustness.json. Writes OUTPUTS
    into out_dir and returns robustness.json. Raises ControlFailed (after writing robustness.json with the control's
    differences) when the control does not reproduce the baseline."""
    records = translate(dump, export, base, c, out_dir, say)
    work = out_dir / "work"
    work.mkdir(exist_ok=True)
    blocked = blocking.run(base.openalex, records, work, c.blocking, say)
    candidates = {t: work / blocking.files(t)["candidates"] for t in TARGETS}
    sm.run(base.openalex, {t: (records[t], candidates[t]) for t in TARGETS}, work, c.similarity_metrics, say)

    models = json.loads(base.models.read_text(encoding="utf-8"))
    decision = json.loads(base.decision.read_text(encoding="utf-8"))
    baseline_correspondences = list(read(base.correspondences))
    seed_ids = [r["source_id"] for r in read(base.openalex)]
    result = {"versions": versions, "refreshed": {"dblp": dump is not None, "orcid": export is not None},
              "seed_researchers": len(seed_ids), "control": {"reproduced": True}, "targets": {}}
    targets, per_target = result["targets"], {}

    for source in TARGETS:
        say(f"{source}: control and matching")
        winner, chosen = models[source]["winner"], decision[source]
        old_table = pd.read_parquet(base.similarities[source])
        new_table = pd.read_parquet(work / sm.file(source))
        old_world = gs.AllPairs.read(*(base.gold[f] for f in gs.files(source).values()))
        world = new_world(base.openalex, records[source], candidates[source], c.blocking["split_seed"])
        old_pairs, old_test, _ = labelled_pairs(source, old_table, base.gold)
        pairs, test, lost = labelled_pairs(source, new_table, base.gold)
        matcher = f"{winner['matcher']}/{winner['features']}"

        # 4. control: the baseline's winner refitted on the old data must give the baseline's correspondences
        model = fixed_model(winner, old_pairs[old_pairs.split == "train"], c.combine_scores["rule_weights"],
                            c.combine_scores["seed"])
        control = decided(old_table, model(old_table), chosen["threshold"], chosen["selection"])
        expected = [r for r in baseline_correspondences if r["source"] == source]
        got = as_correspondences(source, control, matcher)
        if sorted((r["pair_id"], r["score"]) for r in got) != sorted((r["pair_id"], r["score"]) for r in expected):
            result["control"] = {"reproduced": False, source: control_differences(expected, got)}
            (out_dir / "robustness.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
            raise ControlFailed(f"{source}: the control does not reproduce the baseline: "
                                f"{json.dumps(result['control'][source], default=str)[:1500]}")
        result["control"][source] = {"correspondences": len(got)}

        # 5. (b) the same model on the new values
        final_b = decided(new_table, model(new_table), chosen["threshold"], chosen["selection"])
        # 6. (a) combine_scores and decide_matches again on the new values
        grid, won = cs.compare_models(new_table, pairs, world, c.combine_scores, lambda m: say(f"{source}: {m}"))
        row = won["row"]
        scored = new_table[cs.PAIR].assign(score=won["score"](new_table))
        decided_a, final_a = dm.decide(scored, row["threshold"], world, c.decide_matches)
        say(f"{source}: (a) {row['matcher']}/{row['features']}, threshold {decided_a['threshold']}, "
            f"{decided_a['selection']}: {len(final_a):,} correspondences; (b) {len(final_b):,}")

        # 8. the test pairs that still exist
        kept = gs.pair_ids(source, old_test).isin(set(gs.pair_ids(source, test)))  # the test pairs that still exist
        tests = {"baseline": test_scores(old_test[kept], control, old_world),
                 "baseline_all_test_pairs": test_scores(old_test, control, old_world),
                 "a": test_scores(test, final_a, world), "b": test_scores(test, final_b, world)}
        per_target[source] = {"old": {r["openalex_id"]: r for r in expected},
                              "a": {r["openalex_id"]: r for r in as_correspondences(
                                  source, final_a, f"{row['matcher']}/{row['features']}")},
                              "b": {r["openalex_id"]: r for r in as_correspondences(source, final_b, matcher)},
                              "candidate_ids": set(old_table.source_id) | set(new_table.source_id)}
        targets[source] = {
            "blocking": {"configuration": blocked["pairs"][source]["selected"],
                         "candidate_pairs": len(new_table), "candidate_pairs_before": len(old_table),
                         "held_out_test": blocked["pairs"][source]["held_out_test"]},
            "labelled_pairs_lost": sum(lost.values()), "labelled_pairs_lost_per_split": lost,
            "labelled_pairs": {"train_validation": len(pairs), "test": len(test)},
            "winner": {"baseline": {k: winner[k] for k in ("features", "matcher", "params", "threshold")},
                       "a": {k: row[k] for k in ("features", "matcher", "params", "threshold")}},
            "decision": {"baseline": {k: chosen[k] for k in ("threshold", "selection", "correspondences")},
                         "a": {k: decided_a[k] for k in ("threshold", "selection", "correspondences")},
                         "b": {"threshold": chosen["threshold"], "selection": chosen["selection"],
                               "correspondences": len(final_b)}},
            "winner_changed": (row["features"], row["matcher"]) != (winner["features"], winner["matcher"]),
            "params_changed": row["params"] != winner["params"],
            "threshold_changed": decided_a["threshold"] != chosen["threshold"],
            "selection_changed": decided_a["selection"] != chosen["selection"],
            "models_a": grid, "test": tests,
        }
        # the similarity tables and models of a target take gigabytes; the fusion needs the memory
        del old_table, new_table, world, old_world, old_pairs, old_test, pairs, test, model, control, won, scored
        del final_a, final_b
        gc.collect()

    # identification of every seed researcher per target, for (a) and (b)
    with open(out_dir / "identification.jsonl", "w", encoding="utf-8") as out:
        for source in TARGETS:
            m, statuses = per_target[source], {"a": [], "b": []}
            for oa in seed_ids:
                old = m["old"].get(oa)
                row = {"openalex_id": oa, "target": source, "old_id": old and old["source_id"],
                       "old_score": old and old["score"]}
                for variant in ("a", "b"):
                    new = m[variant].get(oa)
                    status = identification(row["old_id"], new and new["source_id"])
                    statuses[variant].append(status)
                    row |= {f"status_{variant}": status, f"new_id_{variant}": new and new["source_id"],
                            f"new_score_{variant}": new and new["score"]}
                if row["status_a"] != "none":
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
            for variant in ("a", "b"):
                targets[source][f"identified_{variant}"] = counted(statuses[variant], len(seed_ids))

    # the records of the candidate pairs, old and new
    changed_records = {}
    with open(out_dir / "profiles_changed.jsonl", "w", encoding="utf-8") as out:
        for source in TARGETS:
            ids = per_target[source]["candidate_ids"]
            rows, numbers = profiles(by_id(base.records[source], ids), by_id(records[source], ids), ids)
            targets[source]["profiles"] = numbers
            changed_records[source] = {r["source_id"] for r in rows if r["status"] != "unchanged"}
            out.writelines(json.dumps({"target": source, **r}, ensure_ascii=False, default=str) + "\n"
                           for r in rows if r["status"] != "unchanged")

    # 7. the fusion of (a)
    with open(out_dir / "correspondences.jsonl", "w", encoding="utf-8") as out:
        for source in TARGETS:
            out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in per_target[source]["a"].values())
    say("fusion of (a)")
    fusion = datafusion.run(base.openalex, records["dblp"], records["orcid"], out_dir / "correspondences.jsonl",
                            out_dir, say)
    result["fused"] = {"a": fusion, **fused_changes(base.fused, out_dir / datafusion.FUSED_AUTHORS, per_target,
                                                    changed_records, out_dir / "fused_changes.jsonl")}
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(out_dir / "new", ignore_errors=True)
    (out_dir / "robustness.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n",
                                             encoding="utf-8")
    return result


def cause(oa: str, per_target: dict, changed_records: dict) -> str:
    """match_changed, source_changed or neither (module docstring)."""
    if any(identification(m["old"].get(oa, {}).get("source_id"), m["a"].get(oa, {}).get("source_id"))
           not in ("same", "none") for m in per_target.values()):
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
    return {"authors_before": len(old), "authors_after": len(new),
            **{f"authors.{k}": status[k] for k in ("unchanged", "changed", "added", "removed")},
            "changed_pct": pct(total - status["unchanged"], total),
            **{f"changed_pct.{a}": pct(per_attribute[a], both) for a in FUSED_ATTRIBUTES},
            **{f"cause.{k}": causes[k] for k in ("match_changed", "source_changed", "neither")}}


def metrics(result: dict) -> dict:
    """The numbers of robustness.json that Dagster shows (and plots)."""
    m = {"control.reproduced": int(result["control"]["reproduced"])}
    for source, t in result["targets"].items():
        m |= {f"{source}.labelled_pairs_lost": t["labelled_pairs_lost"],
              f"{source}.candidate_pairs": t["blocking"]["candidate_pairs"],
              f"{source}.records_changed_pct": t["profiles"]["records_changed_pct"],
              **{f"{source}.{k}": v for k, v in t["profiles"].items() if k.startswith("records_changed_pct.") and v},
              f"{source}.winner_changed": int(t["winner_changed"]),
              f"{source}.threshold_changed": int(t["threshold_changed"]),
              f"{source}.selection_changed": int(t["selection_changed"])}
        for variant in ("a", "b"):
            ident = t[f"identified_{variant}"]
            m |= {f"{source}.identified.{s}{'' if variant == 'a' else '.b'}": ident[s] for s in STATUSES[:4]}
            m[f"{source}.identified_differently_pct.{variant}"] = ident["identified_differently_pct"]
        m |= {f"{source}.test_f1.{k}": v["f1"] for k, v in t["test"].items()}
    f = result["fused"]
    m |= {f"fused.{k}": v for k, v in f.items() if k != "a" and (not k.startswith("changed_pct.") or v)}
    return m
