"""Made-up researchers for the tests of identity resolution: unified records of OpenAlex, DBLP and ORCID and the
candidate pairs of blocking on them."""

import hashlib
import json
import random

from wdi.core.schema import FIELDS
from wdi.core.settings import load_pipeline_config
from wdi.identity_resolution import blocking

CONFIG = load_pipeline_config().model_dump()

B = CONFIG["blocking"]
SPLIT = B["split_seed"]
FIRST_NAMES = [("Anna", "Alex"), ("Bruno", "Bea"), ("Chen", "Carla"), ("Dana", "Dirk"), ("Emil", "Eva")]
AFFILIATIONS = ["University of Mannheim", "Massachusetts Institute of Technology", "Stanford University",
                "ETH Zurich", "Tsinghua University", "Max Planck Institute for Informatics", None]


def orcid(i) -> str:
    """A checksum-valid ORCID iD for a number (blocking.checked_orcid drops invalid ones)."""
    digits = f"{int(hashlib.md5(str(i).encode()).hexdigest(), 16) % 10**15:015d}"
    total = 0
    for d in digits:
        total = (total + int(d)) * 2
    check = (12 - total % 11) % 11
    full = digits + ("X" if check == 10 else str(check))
    return "-".join(full[i:i + 4] for i in range(0, 16, 4))


def rec(source, id_, name, works=(), titles=(), orcid=None, variants=(), affiliation=None, first=2010, last=2020):
    """works: ids of works with a DOI and a title derived from the id; titles: works with a title only."""
    works = [{"title": f"A study of the topic {w} and other things", "doi": f"10.9/{w}", "year": 2015, "venue": None}
             for w in works] + [{"title": t, "doi": None, "year": 2015, "venue": None} for t in titles]
    values = {"source": source, "source_id": id_, "name": name, "name_variants": list(variants), "orcid": orcid,
              "current_affiliation": affiliation, "country": None, "homepage": None, "paper_count": len(works),
              "first_publication_year": first, "last_publication_year": last, "citation_count": None, "h_index": None,
              "works": works}
    assert set(values) == set(FIELDS)
    return values


def researchers(n: int = 150, with_orcid: bool = True) -> dict[str, list[dict]]:
    """The seed and the target records: every seed author in DBLP (and every second one in ORCID), with what makes
    matching hard: namesakes, co-authors of the same surname and initial with shared titles, other name forms,
    target records without an iD, an iD on two target records, seed authors without an iD, and people with
    another name and other works in the target, whom blocking cannot find."""
    rng = random.Random(1)
    seed, dblp, orc = [], [], []
    for i in range(n):
        family = f"{chr(97 + i % 6)}family{chr(97 + i // 6 % 26)}{chr(97 + i // 156)}"
        first_name, coauthor = FIRST_NAMES[i // 3 % len(FIRST_NAMES)]
        name = f"{first_name} {family}"
        works = [f"{i} {k}" for k in range(rng.randint(2, 30))]
        first = 2000 + rng.randint(0, 15)
        affiliation = AFFILIATIONS[i % len(AFFILIATIONS)]
        seed.append(rec("openalex", f"A{i}", name, works=works[:-1], orcid=orcid(i) if i % 37 else None,
                        variants=[f"{first_name[0]}. {family}"] if i % 4 == 0 else (), affiliation=affiliation, first=first,
                        last=first + rng.randint(3, 12)))
        if i % 23 == 0:  # another name, other works: blocking does not find the pair
            dblp.append(rec("dblp", f"d{i}", f"Zed Other {chr(97 + i % 26)}", works=[f"z{i} {k}" for k in range(3)],
                            orcid=orcid(i)))
        else:
            dblp.append(rec("dblp", f"d{i}", name if i % 7 else f"{family}, {first_name[0]}.", works=works,
                            orcid=orcid(i) if i % 5 else None, first=first + rng.randint(-2, 2),
                            last=first + rng.randint(3, 12), affiliation=affiliation if i % 2 else None))
        if i % 3 == 0:  # another person with the same name
            dblp.append(rec("dblp", f"n{i}", name, works=[f"other {i} {k}" for k in range(6)], orcid=orcid(f"n{i}"),
                            affiliation=AFFILIATIONS[(i + 1) % len(AFFILIATIONS)]))
        if i % 4 == 1:  # a co-author with the same surname and initial
            dblp.append(rec("dblp", f"c{i}", f"{coauthor} {family}", works=works[:6] + [f"c{i} {k}" for k in range(4)],
                            orcid=orcid(f"c{i}")))
        if i == 10:  # the iD on two records: no known pair
            dblp.append(rec("dblp", "twin10", name, works=works[:3], orcid=orcid(i)))
        if with_orcid and i % 2 == 0:
            orc.append(rec("orcid", f"o{i}", name if i % 3 else f"{first_name[0]} {family}", works=works[:rng.randint(0, len(works))],
                           orcid=orcid(i) if i % 6 else None, affiliation=affiliation, first=None, last=None))
            if i % 8 == 0:
                orc.append(rec("orcid", f"on{i}", name, titles=[f"Something else entirely number {i}"],
                               orcid=orcid(f"on{i}")))
    return {"openalex": seed, "dblp": dblp, "orcid": orc if with_orcid else None}


def world_of_researchers(tmp_path, n: int = 150, with_orcid: bool = True) -> dict:
    """The unified files and blocking's candidate pairs in tmp_path: {'openalex_recent.jsonl', 'dblp.jsonl',
    'orcid.jsonl' (if with_orcid), 'dblp_candidates', 'orcid_candidates'}."""
    paths = {}
    for source, records in researchers(n, with_orcid).items():
        if records is not None:
            name = "openalex_recent.jsonl" if source == "openalex" else f"{source}.jsonl"
            paths[name] = tmp_path / name
            paths[name].write_text("".join(json.dumps(r) + "\n" for r in records))
    blocked = tmp_path / "blocking"
    blocked.mkdir()
    blocking.run(paths["openalex_recent.jsonl"], {"dblp": paths["dblp.jsonl"], "orcid": paths.get("orcid.jsonl")},
                 blocked, B)
    for source in ("dblp", "orcid"):
        paths[f"{source}_candidates"] = blocked / blocking.files(source)["candidates"]
    return paths


STAGES = ("similarity_metrics", "probing", "gold_standard", "combine_scores", "decide_matches", "matching_evaluation")


def config(**changes) -> dict:
    """The config.yaml sections of the matching stages, with changes to any of their values."""
    return {stage: {k: changes.get(k, v) for k, v in CONFIG[stage].items()} for stage in STAGES}


def llm_labels(pool_files, path, flip=(), unsure=()) -> dict:
    """An LLM that labels every pair of the pool it is asked (label_by llm) by its iD label, except the pairs of flip
    (the other label) and unsure; written to path as llm_labels.jsonl. Returns {pair_id: label}."""
    from wdi.identity_resolution import labels

    said = {}
    for p in labels.pool(pool_files).values():
        if p["label_by"] == "llm":
            same = bool(p["id_label"]) != (p["pair_id"] in flip)
            said[p["pair_id"]] = "unsure" if p["pair_id"] in unsure else ("same" if same else "different")
    path.write_text("".join(json.dumps({"pair_id": k, "label": v, "evidence": "records", "reason": "made up"}) + "\n"
                            for k, v in said.items()))
    return said


def match(paths: dict, out_dir, c: dict) -> dict:
    """The chain of the matching stages on world_of_researchers(), with an LLM that gives every pair of the pool its
    iD label: {stage: {file name: path}} in out_dir/<stage> (and {"llm_labels.jsonl": path} as "llm_labels")."""
    from wdi.identity_resolution import (combine_scores, decide_matches, evaluation, gold_standard, labels, probing,
                                         similarity_metrics)

    out = {stage: out_dir / stage for stage in (*STAGES, "llm_labels")}
    for d in out.values():
        d.mkdir(parents=True)
    files = {stage: {name: out[stage] / name for name in module.OUTPUTS} for stage, module in zip(
        STAGES, (similarity_metrics, probing, gold_standard, combine_scores, decide_matches, evaluation))}
    orcid = paths.get("orcid.jsonl")
    targets = {"dblp": (paths["dblp.jsonl"], paths["dblp_candidates"]),
               "orcid": (orcid, paths["orcid_candidates"]) if orcid else None}
    similarity_metrics.run(paths["openalex_recent.jsonl"], targets, out["similarity_metrics"], c["similarity_metrics"])
    probing.run(paths["openalex_recent.jsonl"],
                {s: (t[0], files["similarity_metrics"][similarity_metrics.file(s)]) if t else None
                 for s, t in targets.items()}, out["probing"], c["probing"], SPLIT)
    files["llm_labels"] = {labels.LLM_FILE: out["llm_labels"] / labels.LLM_FILE}
    llm_labels([files["probing"][probing.file(s)] for s in ("dblp", "orcid")], files["llm_labels"][labels.LLM_FILE])
    gold_standard.run(paths["openalex_recent.jsonl"], targets, files["probing"], files["llm_labels"][labels.LLM_FILE],
                      None, out["gold_standard"], c["gold_standard"], SPLIT)
    combine_scores.run(files["similarity_metrics"], files["gold_standard"], out["combine_scores"], c["combine_scores"])
    decide_matches.run(files["gold_standard"], files["combine_scores"], out["decide_matches"], c["decide_matches"])
    evaluation.run(files["similarity_metrics"], files["gold_standard"], files["decide_matches"],
                   out["matching_evaluation"], c["matching_evaluation"])
    return files
