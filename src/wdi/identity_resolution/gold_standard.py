"""Gold standard (WDI05, section 4): the labelled pairs that matchers learn from (train) and are tuned on (validation),
the shared test set that grades them (slide 34), and the known pairs to evaluate them on all pairs (slide 36).

Every labelled pair comes from the labelling pool of probing; this stage picks no pairs. It reads the pool, the labels
(llm_labels, label_checks) and the records (the ORCID iD: for the splits, the iD labels of id_rule, and the pair labels
and known pairs of the evaluation on all pairs), and blocking's candidate pairs (the rows of the similarity table).
It does not read the similarity metrics, so a gold standard changes only with the pool or the labels.

The label of a pair (CONTEXT.md: label), label_of():
- A person's answer (label_checks) wins over the LLM's (llm_labels). If people give different answers, same against
  different, the pair is unsure.
- unsure pairs, and pairs nobody answered, are left out and counted.
- Pairs only today's iD rule picked (label_by "id") keep their iD label.

strategy (config) chooses the train and validation pairs: the random part of the pool and the corner cases of one
strategy of probing:
- metric: the metric extremes (strategy A), labelled by the people and the LLM;
- boundary: the borderline pairs of the probes (strategy B), labelled by the people and the LLM;
- id_rule: today's rule, with iD labels only, the random part too: slide 34's steps 1 and 2 without the check by hand
  (the gold standard before the probes).

The test set is every labelled test pair of the pool (its random part and the corner cases of both strategies),
labelled by the people and the LLM whatever the strategy, so every run is graded on the same pairs. Only
matching_evaluation reads it.

Every person is in train, validation or test by blocking.split_for(), the split of blocking, so a person is never in
two splits, in blocking or in matching. This module, blocking and probing are the only readers of the iD.

Outputs:
- gold_standard.jsonl: the train and validation pairs of the strategy (pair_id, ids, label 1/0, kind random or
  corner, the strategies that picked it, split, label_by person/llm/id, the iD label, names, shared titles).
- test_set.jsonl: the test pairs, in the same form.
- <target>_pair_labels.parquet: per candidate pair (in the order of the similarity table) its iD label, its split,
  the split of the target record's iD (target_split, none without one) and whether it is a known pair.
- <target>_known_matches.csv: every known pair (an iD that occurs once in the seed and once in the target), with
  the split of its target record and whether blocking kept it (compared).
- gold_standard.json: per target the pairs per split, label and source of the label, and what was left out.
AllPairs reads the pair labels and known matches and scores predictions on all pairs of a split.
"""

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import blocking
from wdi.identity_resolution import labels as lb
from wdi.identity_resolution.records import TARGETS, NotEnoughData
from wdi.core.schema import read

SPLITS = ("train", "validation", "test")
STRATEGIES = ("metric", "boundary", "id_rule")
GOLD, TEST = "gold_standard.jsonl", "test_set.jsonl"
KNOWN_COLUMNS = ["openalex_id", "source_id", "openalex_name", "target_name", "s", "t", "target_split", "compared"]
LABEL_COLUMNS = ["openalex_id", "source_id", "label", "split", "target_split", "known"]
GOLD_COLUMNS = ["pair_id", "source", "openalex_id", "source_id", "label", "kind", "strategies", "split", "label_by",
                "id_label", "openalex_name", "target_name", "shared_titles"]


def orcids(path: Path) -> pd.DataFrame:
    """id, name and checked iD (None without one) of every record of a unified file, by position."""
    return pd.DataFrame([(r["source_id"], r["name"] or "", blocking.checked_orcid(r["orcid"])) for r in read(path)],
                        columns=["id", "name", "orcid"], dtype=object)


def labels(seed: list, target: list, table: pd.DataFrame) -> pd.Series:
    """1 same iD, 0 different iDs, NaN without an iD on either side (seed, target: the iD of every record)."""
    a = pd.Series([seed[i] for i in table.s], index=table.index)
    b = pd.Series([target[i] for i in table.t], index=table.index)
    return (a == b).astype(float).where(a.notna() & b.notna())


def split_of(orcid: str | None, split_seed: str) -> str | None:
    return blocking.split_for(orcid, split_seed) if orcid else None


def splits(seed: list, target: list, table: pd.DataFrame, split_seed: str) -> pd.Series:
    """The split of a pair: that of both of its people, None if they are in different splits or one has no iD."""
    s_split = [split_of(o, split_seed) for o in seed]
    t_split = [split_of(o, split_seed) for o in target]
    return pd.Series([a if a == b else None for a, b in ((s_split[s], t_split[t]) for s, t in zip(table.s, table.t))],
                     index=table.index, dtype=object)


def known_pairs(seed: list, target: list) -> set[tuple[int, int]]:
    """(s, t) of every iD that occurs once in the seed and once in the target."""
    by_orcid, targets = defaultdict(list), defaultdict(list)
    for s, o in enumerate(seed):
        if o:
            by_orcid[o].append(s)
    for t, o in enumerate(target):
        if o:
            targets[o].append(t)
    return {(by_orcid[o][0], ts[0]) for o, ts in targets.items() if len(ts) == 1 and len(by_orcid[o]) == 1}


def candidate_table(seed: pd.DataFrame, target: pd.DataFrame, path: Path) -> pd.DataFrame:
    """blocking's candidate pairs as record positions s and t, in its order: the rows of the similarity table
    (records.candidates; a record id that occurs twice names its last record, as there)."""
    pairs = blocking.candidate_pairs(path)
    s_of = {k: i for i, k in enumerate(seed.id)}
    t_of = {k: i for i, k in enumerate(target.id)}
    table = pd.DataFrame({"s": pairs.id1.map(s_of), "t": pairs.id2.map(t_of)})
    if table.isna().any().any():
        raise NotEnoughData(f"{int(table.isna().any(axis=1).sum())} candidate pairs name records the inputs do not "
                            "have: blocking read other input versions")
    return table.astype(np.int64)


# --- labels -----------------------------------------------------------------------------------------


def people(path: Path | None) -> dict[str, list[str]]:
    """The labels people gave each pair (label_checks), one per person."""
    out = defaultdict(list)
    for r in read(path) if path else ():
        out[r["pair_id"]].append(r["label"])
    return dict(out)


def llm(path: Path | None) -> dict[str, str]:
    return {r["pair_id"]: r["label"] for r in read(path)} if path else {}


def label_of(pair: dict, llm_labels: dict[str, str], checks: dict[str, list[str]], by_id: bool) -> tuple[str, str]:
    """(label, label_by) of a pair of the pool: same, different or unsure, and who said so: person, llm, id, or none
    (nobody answered; then the label is unsure). by_id: the iD label (id_rule)."""
    if by_id or pair.get("label_by") == "id":
        return ("same" if pair["id_label"] else "different"), "id"
    if pair["pair_id"] in checks:
        said = {label for label in checks[pair["pair_id"]] if label != "unsure"}
        return (said.pop() if len(said) == 1 else "unsure"), "person"
    if pair["pair_id"] in llm_labels:
        return llm_labels[pair["pair_id"]], "llm"
    return "unsure", "none"


def picked_by(pair: dict, strategy: str) -> bool:
    """Whether a train or validation pair of the pool is in the gold standard of the strategy."""
    return pair["part"] == "random" or strategy in pair["strategies"]


def labelled_rows(pairs: list[dict], llm_labels: dict[str, str], checks: dict[str, list[str]], by_id: bool
                  ) -> tuple[list[dict], Counter]:
    """The rows of GOLD_COLUMNS of the pairs whose label is same or different, and what was left out (unsure, by
    who said it, or none: unanswered)."""
    rows, left_out = [], Counter()
    for p in pairs:
        label, by = label_of(p, llm_labels, checks, by_id)
        if label == "unsure":
            left_out[by if by == "none" else f"unsure_{by}"] += 1
            continue
        rows.append({"pair_id": p["pair_id"], "source": p["source"], "openalex_id": p["openalex_id"],
                     "source_id": p["source_id"], "label": int(label == "same"), "kind": p["part"],
                     "strategies": p["strategies"], "split": p["split"], "label_by": by, "id_label": p["id_label"],
                     "openalex_name": p["openalex"]["name"], "target_name": p["target"]["name"],
                     "shared_titles": p["openalex"]["shared_titles"]})
    return rows, left_out


def gold_and_test(pool: list[dict], llm_labels: dict[str, str], checks: dict[str, list[str]], strategy: str
                  ) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """The gold standard of the strategy and the test set of one target's pool, and how they were labelled."""
    train_validation = [p for p in pool if p["split"] != "test" and picked_by(p, strategy)]
    gold, gold_out = labelled_rows(train_validation, llm_labels, checks, strategy == "id_rule")
    test, test_out = labelled_rows([p for p in pool if p["split"] == "test"], llm_labels, checks, False)
    gold, test = pd.DataFrame(gold, columns=GOLD_COLUMNS), pd.DataFrame(test, columns=GOLD_COLUMNS)
    if not {"train", "validation"} <= set(gold.split) or gold.label.nunique() < 2:
        raise NotEnoughData(f"Too few labelled pairs for a gold standard: {len(gold)} "
                            f"({dict(gold.groupby('split').size()) if len(gold) else 'none'}; left out "
                            f"{dict(gold_out)})")
    if test.label.nunique() < 2:
        raise NotEnoughData(f"Too few labelled test pairs: {len(test)} (left out {dict(test_out)})")
    return gold, test, {"gold_left_out": dict(gold_out), "test_left_out": dict(test_out)}


# --- reading the outputs ----------------------------------------------------------------------------


def pair_ids(source: str, table: pd.DataFrame) -> pd.Series:
    return source + "|" + table.source_id + "|" + table.openalex_id


def labelled(source: str, table: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    """The rows of the similarity table of the gold pairs (from read_gold), in their order, with label, kind, split."""
    row = pd.Series(table.index, index=pair_ids(source, table))
    found = table.loc[row.loc[pairs.pair_id].to_numpy()]
    return found.assign(label=pairs.label.to_numpy(dtype=float), kind=pairs.kind.to_numpy(),
                        split=pairs.split.to_numpy())


def read_gold(path: Path, source: str, splits: tuple[str, ...]) -> pd.DataFrame:
    """The pairs of a target in these splits of GOLD or TEST, in their order."""
    rows = [r for r in read(path) if r["source"] == source and r["split"] in splits]
    return pd.DataFrame(rows, columns=GOLD_COLUMNS)


def read_known(path: Path) -> pd.DataFrame:
    text = {c: str for c in ("openalex_id", "source_id", "openalex_name", "target_name", "target_split")}
    return pd.read_csv(path, dtype={**text, "s": np.int64, "t": np.int64, "compared": bool}, keep_default_na=False)


def f1_of(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def on_gold(y: np.ndarray, predicted: np.ndarray) -> dict:
    return f1_of(int((predicted & (y == 1)).sum()), int((predicted & (y == 0)).sum()), int((~predicted & (y == 1)).sum()))


class AllPairs:
    """Evaluation on all pairs (slide 36): every prediction against every known pair. pairs: the pair labels (label,
    target_split, known by row of the similarity table); known: the known pairs. The target records with an iD are
    grouped by the split of their iD."""

    def __init__(self, pairs: pd.DataFrame, known: pd.DataFrame):
        self.pairs, self.known = pairs, known

    @classmethod
    def read(cls, pair_labels: Path, known_matches: Path) -> "AllPairs":
        """From the files of this stage."""
        return cls(pd.read_parquet(pair_labels, columns=["label", "target_split", "known"]), read_known(known_matches))

    def score(self, pairs: pd.DataFrame, split: str | None = None) -> dict:
        """Precision, recall, F1 of the predicted pairs (rows of the similarity table) whose target record is in the
        split (all: every record). A pair with the same iD that is no known pair (the iD is on several records)
        counts as neither; a pair without an iD on one side is unverified."""
        found, known = self.pairs.loc[pairs.index], self.known
        if split is not None:
            found, known = found[found.target_split == split], known[known.target_split == split]
        tp = int(found.known.sum())
        fp = int((found.label == 0).sum())
        return {**f1_of(tp, fp, len(known) - tp), "true_positives": tp, "false_positives": fp,
                "unverified": int(found.label.isna().sum()), "known_pairs": len(known)}


def files(target: str) -> dict[str, str]:
    return {"pair_labels": f"{target}_pair_labels.parquet", "known_matches": f"{target}_known_matches.csv"}


OUTPUTS = (GOLD, TEST, *(name for t in TARGETS for name in files(t).values()), "gold_standard.json")


# --- the stage --------------------------------------------------------------------------------------


def pair_labels(seed: pd.DataFrame, target: pd.DataFrame, table: pd.DataFrame, split_seed: str) -> pd.DataFrame:
    """LABEL_COLUMNS of every candidate pair; seed, target: orcids() of the records; table: the candidate pairs (s, t)
    in the order of the similarity table."""
    a, b = seed.orcid.tolist(), target.orcid.tolist()
    truth = known_pairs(a, b)
    return table.assign(openalex_id=seed.id.to_numpy()[table.s], source_id=target.id.to_numpy()[table.t],
                        label=labels(a, b, table), split=splits(a, b, table, split_seed),
                        target_split=[split_of(b[t], split_seed) for t in table.t],
                        known=[p in truth for p in zip(table.s, table.t)])[LABEL_COLUMNS]


def known_matches(seed: pd.DataFrame, target: pd.DataFrame, table: pd.DataFrame, split_seed: str) -> pd.DataFrame:
    """KNOWN_COLUMNS of every known pair, by position; compared: blocking kept it (it is in the table)."""
    b = target.orcid.tolist()
    compared = set(zip(table.s, table.t))
    known = pd.DataFrame(sorted(known_pairs(seed.orcid.tolist(), b)), columns=["s", "t"], dtype=np.int64)
    return known.assign(openalex_id=seed.id.to_numpy()[known.s], source_id=target.id.to_numpy()[known.t],
                        openalex_name=seed.name.to_numpy()[known.s], target_name=target.name.to_numpy()[known.t],
                        target_split=[split_of(b[t], split_seed) for t in known.t],
                        compared=[p in compared for p in zip(known.s, known.t)])[KNOWN_COLUMNS]


def build_world(openalex: Path, records: Path, candidates: Path, split_seed: str) -> AllPairs:
    """Build an AllPairs evaluator from unified records and blocking candidate pairs."""
    seed, target = orcids(openalex), orcids(records)
    table = candidate_table(seed, target, candidates)
    return AllPairs(
        pair_labels(seed, target, table, split_seed)[["label", "target_split", "known"]],
        known_matches(seed, target, table, split_seed),
    )


def counts(pairs: pd.DataFrame) -> dict:
    return {"pairs": len(pairs),
            "split": {s: {"matches": int((g.label == 1).sum()), "non_matches": int((g.label == 0).sum())}
                      for s, g in pairs.groupby("split")},
            "kind": pairs.kind.value_counts().to_dict(), "label_by": pairs.label_by.value_counts().to_dict(),
            "label_not_id": int((pairs.label != pairs.id_label).sum())}


def write_rows(out, pairs: pd.DataFrame) -> None:
    for r in pairs.to_dict("records"):
        out.write(json.dumps({**r, "label": int(r["label"]), "id_label": int(r["id_label"]),
                              "shared_titles": int(r["shared_titles"])}, ensure_ascii=False) + "\n")


def run(openalex: Path, targets: dict[str, tuple[Path, Path] | None], pool: dict[str, Path], llm_labels: Path,
        label_checks: Path | None, out_dir: Path, c: dict, split_seed: str, say=lambda m: None) -> dict:
    """The gold standard of the strategy c["strategy"] and the test set of every target ({'dblp': (records, blocking's
    candidate pairs), 'orcid': ... or None}), from the files of probing (pool) and the labels. Writes OUTPUTS into
    out_dir (empty files for a skipped target); gold_standard.json and the result: per target its numbers of gold
    pairs, test pairs and known pairs, or why it was skipped."""
    if c["strategy"] not in STRATEGIES:
        raise ValueError(f"strategy {c['strategy']!r} is none of {', '.join(STRATEGIES)}")
    probed = json.loads(pool["probing.json"].read_text(encoding="utf-8"))
    pairs = lb.pool_of(pool)
    llm_said, people_said = llm(llm_labels), people(label_checks)
    seed = orcids(openalex)
    summary = {"strategy": c["strategy"], "llm_labels": len(llm_said), "people_checked": len(people_said)}
    with open(out_dir / GOLD, "w", encoding="utf-8") as gold_out, open(out_dir / TEST, "w", encoding="utf-8") as test_out:
        for source, paths in targets.items():
            labelled_pairs, known = pd.DataFrame(columns=LABEL_COLUMNS), pd.DataFrame(columns=KNOWN_COLUMNS)
            try:
                if paths is None:
                    raise NotEnoughData(f"no {source} version")
                if skipped := probed.get(source, {}).get("skipped"):
                    raise NotEnoughData(f"probing: {skipped}")
                target = orcids(paths[0])
                table = candidate_table(seed, target, paths[1])
                mine = [p for p in pairs.values() if p["source"] == source]
                gold, test, left_out = gold_and_test(mine, llm_said, people_said, c["strategy"])
            except NotEnoughData as e:
                say(f"{source}: skipped: {e}")
                summary[source] = {"skipped": str(e)}
            else:
                labelled_pairs = pair_labels(seed, target, table, split_seed)
                known = known_matches(seed, target, table, split_seed)
                write_rows(gold_out, gold)
                write_rows(test_out, test)
                summary[source] = {**counts(gold), "test_set": counts(test), **left_out, "known_pairs": len(known),
                                   "known_pairs_compared": int(known.compared.sum())}
                say(f"{source}: {c['strategy']} gold standard {gold.groupby('split').label.agg(['size', 'sum']).to_dict()}"
                    f", test set {len(test)} pairs; left out {left_out}")
            labelled_pairs.to_parquet(out_dir / files(source)["pair_labels"], index=False)
            known.to_csv(out_dir / files(source)["known_matches"], index=False)
    (out_dir / "gold_standard.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return {k: v for k, v in summary.items() if k in TARGETS}
