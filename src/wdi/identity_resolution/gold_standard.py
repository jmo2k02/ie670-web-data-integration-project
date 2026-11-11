"""Gold standard (WDI05, section 4): labelled candidate pairs to learn and evaluate matching on (slide 34), and the
known pairs to evaluate it on all pairs (slide 36).

The label is the ORCID iD: 1 if both records of a pair have the same checksum-valid iD, 0 if they have different
ones, none if one has none. Every person is in train, validation or test by blocking.split_for(), the split of
blocking, so a person is never in two splits, in blocking or in matching. This module and blocking are the only
readers of the iD.

Outputs:
- gold_standard.jsonl: the labelled pairs of gold(), about gold_pairs per target, 20 % random matches, 50 % corner
  cases, 30 % random non-matches; a pair belongs to a split if both of its records do. Models are trained on train,
  compared on validation; test is read once, by the evaluation of the final matcher.
- <target>_pair_labels.parquet: per candidate pair (in the order of the similarity table) its label, its split, the
  split of the target record's iD (target_split, none without one) and whether it is a known pair.
- <target>_known_matches.csv: every known pair (an iD that occurs once in the seed and once in the target), with
  the split of its target record and whether blocking kept it (compared).
AllPairs reads the last two and scores predictions on all pairs of a split.

The gold standard is open for hand labels (WEB-30). The iD labels are noisy: in DBLP one person may have two
records, or two iDs, so a correct pair can be labelled 0. Hand labels, or a test set made by hand, would be an
optional input of this stage whose labels override the iD labels in labels(), and whose pairs gold() adds to the
gold standard (a pair labelled by hand belongs to the split of its people like any other).
"""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from wdi.identity_resolution import blocking, similarity_metrics
from wdi.identity_resolution.records import TARGETS, NotEnoughData
from wdi.schema import read

SPLITS = ("train", "validation", "test")
GOLD = "gold_standard.jsonl"
KNOWN_COLUMNS = ["openalex_id", "source_id", "openalex_name", "target_name", "s", "t", "target_split", "compared"]
LABEL_COLUMNS = ["openalex_id", "source_id", "label", "split", "target_split", "known"]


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


def gold(table: pd.DataFrame, size: int, seed: int) -> pd.DataFrame:
    """Labelled pairs in the mix of slide 34, each in the split of its people. Pairs a simple method gets wrong are
    the corner cases: matches with few shared titles or a different name, non-matches with the same name or many
    shared titles."""
    rng = np.random.default_rng(seed)
    labelled = table[table.label.notna() & table.split.notna()]
    pos, neg = labelled[labelled.label == 1], labelled[labelled.label == 0]
    parts, used = [], pd.Index([])

    def take(pool: pd.DataFrame, n: int, kind: str) -> None:
        nonlocal used
        pool = pool[~pool.index.isin(used)]
        picked = pool.loc[rng.choice(pool.index, min(n, len(pool)), replace=False)]
        used = used.union(picked.index)
        parts.append(picked.assign(kind=kind))

    corner = size // 2
    take(pos[(pos.shared_titles < 5) | (pos.name_jaro_winkler < 0.85)], corner // 3, "corner_match")
    take(neg[neg.name_jaro_winkler >= 0.9], corner // 3, "corner_same_name")
    take(neg[neg.shared_titles >= 5], corner - 2 * (corner // 3), "corner_shared_titles")
    take(pos, size // 5, "random_match")
    take(neg, size - corner - size // 5, "random_non_match")
    return pd.concat(parts)


def pair_ids(source: str, table: pd.DataFrame) -> pd.Series:
    return source + "|" + table.source_id + "|" + table.openalex_id


def labelled(source: str, table: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    """The rows of the similarity table of the gold pairs (from read_gold), in their order, with label, kind, split."""
    row = pd.Series(table.index, index=pair_ids(source, table))
    found = table.loc[row.loc[pairs.pair_id].to_numpy()]
    return found.assign(label=pairs.label.to_numpy(dtype=float), kind=pairs.kind.to_numpy(),
                        split=pairs.split.to_numpy())


def read_gold(path: Path, source: str, splits: tuple[str, ...]) -> pd.DataFrame:
    """The gold pairs of a target in these splits, in their order."""
    rows = [r for r in read(path) if r["source"] == source and r["split"] in splits]
    return pd.DataFrame(rows, columns=["pair_id", "source", "openalex_id", "source_id", "label", "kind", "split",
                                       "openalex_name", "target_name", "shared_titles"])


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


OUTPUTS = (GOLD, *(name for t in TARGETS for name in files(t).values()), "gold_standard.json")


def pair_labels(seed: pd.DataFrame, target: pd.DataFrame, table: pd.DataFrame, split_seed: str) -> pd.DataFrame:
    """LABEL_COLUMNS of every candidate pair; seed, target: orcids() of the records; table: the similarity table."""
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


def gold_pairs(source: str, table: pd.DataFrame, labelled_pairs: pd.DataFrame, c: dict) -> pd.DataFrame:
    """The gold pairs of one target with pair_id and source; labelled_pairs: its pair_labels()."""
    pairs = gold(table.assign(label=labelled_pairs.label, split=labelled_pairs.split), c["gold_pairs"], c["seed"])
    if not set(SPLITS) <= set(pairs.split) or pairs.label.nunique() < 2:
        raise NotEnoughData(f"Too few labelled pairs for a gold standard: {len(pairs)}")
    return pairs.assign(pair_id=pair_ids(source, pairs), source=source)


def gold_rows(pairs: pd.DataFrame):
    for p in pairs.itertuples():
        yield {"pair_id": p.pair_id, "source": p.source, "openalex_id": p.openalex_id, "source_id": p.source_id,
               "label": int(p.label), "kind": p.kind, "split": p.split, "openalex_name": p.openalex_name,
               "target_name": p.target_name, "shared_titles": int(p.shared_titles)}


def run(openalex: Path, targets: dict[str, Path | None], similarities: dict[str, Path], out_dir: Path, c: dict,
        split_seed: str, say=lambda m: None) -> dict:
    """The gold standard of every target ({'dblp': records, 'orcid': records or None}) from the records (for the iD)
    and the files of similarity_metrics. Writes OUTPUTS into out_dir (empty files for a skipped target);
    gold_standard.json and the result: per target its numbers of gold pairs and known pairs, or why it was
    skipped."""
    before = json.loads(similarities["similarity_metrics.json"].read_text(encoding="utf-8"))
    seed = orcids(openalex)
    summary = {}
    with open(out_dir / GOLD, "w", encoding="utf-8") as out:
        for source, path in targets.items():
            labelled_pairs, known = pd.DataFrame(columns=LABEL_COLUMNS), pd.DataFrame(columns=KNOWN_COLUMNS)
            if skipped := before[source].get("skipped") or (path is None and f"no {source} version"):
                summary[source] = {"skipped": skipped}
            else:
                table = pd.read_parquet(similarities[similarity_metrics.file(source)],
                                        columns=["openalex_id", "source_id", "openalex_name", "target_name", "s", "t",
                                                 "shared_titles", "name_jaro_winkler"])
                target = orcids(path)
                labelled = pair_labels(seed, target, table, split_seed)
                try:
                    pairs = gold_pairs(source, table, labelled, c)
                except NotEnoughData as e:
                    say(f"{source}: skipped: {e}")
                    summary[source] = {"skipped": str(e)}
                else:
                    labelled_pairs = labelled
                    known = known_matches(seed, target, table, split_seed)
                    out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in gold_rows(pairs))
                    summary[source] = {
                        "pairs": len(pairs),
                        "split": {s: {"matches": int((g.label == 1).sum()), "non_matches": int((g.label == 0).sum())}
                                  for s, g in pairs.groupby("split")},
                        "kind": pairs.kind.value_counts().to_dict(), "known_pairs": len(known),
                        "known_pairs_compared": int(known.compared.sum())}
                    say(f"{source}: gold standard: {pairs.groupby(['split', 'kind']).size().to_dict()}")
            labelled_pairs.to_parquet(out_dir / files(source)["pair_labels"], index=False)
            known.to_csv(out_dir / files(source)["known_matches"], index=False)
    (out_dir / "gold_standard.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
