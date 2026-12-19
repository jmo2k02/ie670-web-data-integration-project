"""Stage preparation for the robustness experiment: data contracts, source translation, and pair joining."""

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution import blocking
from wdi.identity_resolution import gold_standard as gs
from wdi.identity_resolution import similarity_metrics as sm
from wdi.identity_resolution.records import TARGETS
from wdi.translation import dblp, orcid

OUTPUTS = (
    "robustness.json",
    "profiles_changed.jsonl",
    "identification.jsonl",
    "fused_changes.jsonl",
    "correspondences.jsonl",
    datafusion.FUSED_AUTHORS,
)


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


def translate(
    dump: Path | None,
    export: Path | None,
    base: Baseline,
    c: Configs,
    out_dir: Path,
    say,
) -> dict[str, Path]:
    """The refreshed sources in the integrated schema; a source without a refresh keeps its old records."""
    folder = out_dir / "new"
    folder.mkdir(parents=True, exist_ok=True)
    records = dict(base.records)
    if dump is not None:
        d = c.dblp_unified
        dblp.convert(
            dump,
            d["min_ai_papers"],
            name="dblp",
            out_dir=folder,
            venues=list(d["ai_venues"]),
            journals={cat: list(js) for cat, js in d["ai_journals"].items()},
        )
        records["dblp"] = folder / "dblp.jsonl"
    if export is not None:
        orcid.convert(export, name="orcid", out_dir=folder)
        records["orcid"] = folder / "orcid.jsonl"
    say(f"records: {', '.join(f'{t} {sum(1 for _ in open(p)):,}' for t, p in records.items())}")
    return records


def prepare_inputs(
    base: Baseline,
    dump: Path | None,
    export: Path | None,
    c: Configs,
    out_dir: Path,
    say,
) -> tuple[dict[str, Path], dict, dict[str, Path], Path]:
    """Translate refreshed sources, run blocking, and compute similarity tables in a temporary work dir."""
    records = translate(dump, export, base, c, out_dir, say)
    work = out_dir / "work"
    work.mkdir(exist_ok=True)
    blocked = blocking.run(base.openalex, records, work, c.blocking, say)
    candidates = {t: work / blocking.files(t)["candidates"] for t in TARGETS}
    sm.run(base.openalex, {t: (records[t], candidates[t]) for t in TARGETS}, work, c.similarity_metrics, say)
    return records, blocked, candidates, work


def labelled_pairs(source: str, table: pd.DataFrame, gold: dict[str, Path]) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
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
