"""Evaluation of the data fusion against a small, hand-checked gold standard (20-30 researchers).

Three commands:

draft     Picks researchers of CSRankings for the gold standard and writes them to gold_standard.jsonl, with the
          CSRankings values as a first guess. CSRankings is linked to OpenAlex by the ORCID iD. Researchers whose
          sources disagree come first: if all sources agree, every conflict resolution function gives the same
          result and the gold standard cannot tell them apart. Next to every researcher the draft shows the values
          of OpenAlex, DBLP, ORCID and the current fusion, so checking is quick.
          Then check every value by hand (homepage, university page, ...), correct it and set "checked_by".
          Only researchers with "checked_by" are used by compare and evaluate.

compare   Tries several conflict resolution functions per attribute on the gold standard researchers and writes
          a table of their accuracies (fusion_comparison.md, .csv). "current" is the function in build_strategy()
          of datafusion.py. Put the best function of each attribute into build_strategy().

evaluate  Scores fused_authors.jsonl of datafusion.py against the gold standard: accuracy per attribute
          (evaluation.json) and every value that is still wrong (evaluation_errors.jsonl), for the error analysis.

The gold standard links to the fused records by the OpenAlex id, not the ORCID iD, so the orcid attribute can be
evaluated too.

Accuracy is correct / researchers with a gold value (a missing fused value counts as wrong);
accuracy_when_filled is correct / researchers with both a gold and a fused value. With 20-30 researchers one
researcher is 3-5 percentage points, so the counts are given too. Years must be equal; a paper count is correct
if it is off by at most PAPER_COUNT_TOLERANCE (5 %).

Run from the repo root (--no-sync while xgboost-cpu cannot be installed on macOS):
    uv run --no-sync python -m wdi.data_fusion.fusion_evaluation draft \\
        --fused FUSED_AUTHORS.jsonl --openalex OPENALEX.jsonl --dblp DBLP.jsonl --orcid ORCID.jsonl \\
        --correspondences CORRESPONDENCES.jsonl
    uv run --no-sync python -m wdi.data_fusion.fusion_evaluation compare \\
        --openalex OPENALEX.jsonl --dblp DBLP.jsonl --orcid ORCID.jsonl --correspondences CORRESPONDENCES.jsonl
    uv run --no-sync python -m wdi.data_fusion.fusion_evaluation evaluate --fused FUSED_AUTHORS.jsonl
OPENALEX.jsonl is openalex_recent.jsonl, the OpenAlex input of the fusion.
"""

import argparse
import itertools
import json
import re
import string
import sys
import unicodedata
from pathlib import Path

import pandas as pd
from PyDI.fusion import (
    DataFusionEngine,
    DataFusionEvaluator,
    DataFusionStrategy,
    longest_string,
    maximum,
    median,
    minimum,
    shortest_string,
    union,
    voting,
)

from wdi.data_fusion import datafusion

# The hand-checked gold standard. It is in git: data/ is not, and the labels are hand work.
GOLD_STANDARD = Path(__file__).with_name("gold_standard.jsonl")

# CSRankings AI researchers, the first guess for the gold standard. data/ is not in git.
CSRANKINGS = Path("data/csrankings_ai_researchers.csv")

# CSRankings writes this when a researcher has no ORCID iD.
NO_ORCID = "0000-0000-0000-0000"

# The attributes that are evaluated: every attribute of the integrated schema except works (and homepage,
# citation_count, h_index). Every gold standard researcher has a value for all of them.
EVALUATED = [
    "name",
    "name_variants",
    "orcid",
    "current_affiliation",
    "country",
    "first_publication_year",
    "last_publication_year",
    "paper_count",
]

NUMERIC = {"first_publication_year", "last_publication_year", "paper_count"}

# Size of the gold standard
MIN_SIZE, MAX_SIZE = 20, 30

# A paper count is correct if it is off by at most this share (sources count slightly different sets of papers)
PAPER_COUNT_TOLERANCE = 0.05

SOURCES = ["openalex", "dblp", "orcid"]

# Words that say nothing about which institution it is.
AFFILIATION_STOPWORDS = {"of", "the", "and", "at", "de", "da", "di", "der", "für", "fur"}

# CSRankings shortens institution names, OpenAlex does not.
AFFILIATION_ABBREVIATIONS = {"univ": "university", "inst": "institute", "tech": "technology"}

# Two affiliations are the same if this share of their words is the same (Jaccard).
AFFILIATION_THRESHOLD = 0.5


# ---------------------------------------------------------------------------------------------------------------
# Normalization: make two ways of writing the same thing look the same
# ---------------------------------------------------------------------------------------------------------------


def remove_accents(text):
    """'é' becomes 'e'."""
    decomposed = unicodedata.normalize("NFKD", text)
    result = ""
    for character in decomposed:
        if not unicodedata.combining(character):
            result += character
    return result


def normalize_name(name):
    """'Yi Yang 0001' -> 'yiyang'. DBLP adds a number to tell people with the same name apart; we have no number.
    Spaces, hyphens and dots are removed, so 'Ye-Jin Choi', 'Ye Jin Choi' and 'Yejin Choi' are the same.
    """
    if not isinstance(name, str):
        return None
    name = re.sub(r"\s+\d{4}$", "", name.strip())
    name = remove_accents(name).lower()
    for character in " -.":
        name = name.replace(character, "")
    return name


def affiliation_words(affiliation):
    """'Univ. of California - Berkeley' -> {'university', 'california', 'berkeley'}"""
    if not isinstance(affiliation, str):
        return set()
    text = remove_accents(affiliation).lower()
    for character in string.punctuation:
        text = text.replace(character, " ")
    words = set()
    for word in text.split():
        word = AFFILIATION_ABBREVIATIONS.get(word, word)
        if word not in AFFILIATION_STOPWORDS:
            words.add(word)
    return words


def as_list(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def has_value(value):
    if isinstance(value, (list, tuple)):
        return len(value) > 0
    if isinstance(value, str):
        return value.strip() != ""
    return value is not None and not pd.isna(value)


# ---------------------------------------------------------------------------------------------------------------
# Comparison functions: one per attribute. They get the fused value and the gold value and return True/False.
# ---------------------------------------------------------------------------------------------------------------


def same_name(fused, expected):
    return normalize_name(fused) == normalize_name(expected)


def all_variants_found(fused, expected):
    """Correct if every name variant of the gold standard is among the fused name variants."""
    fused_names = {normalize_name(name) for name in as_list(fused)}
    for name in as_list(expected):
        if normalize_name(name) not in fused_names:
            return False
    return True


def same_orcid(fused, expected):
    return str(fused).strip() == str(expected).strip()


def same_affiliation(fused, expected):
    """Correct if enough words of the two affiliations are the same.
    'University of California, Berkeley' and 'Univ. of California - Berkeley' have the same words.
    """
    fused_words = affiliation_words(fused)
    expected_words = affiliation_words(expected)
    if len(fused_words) == 0 or len(expected_words) == 0:
        return False
    jaccard = len(fused_words & expected_words) / len(fused_words | expected_words)
    return jaccard >= AFFILIATION_THRESHOLD


def same_country(fused, expected):
    return str(fused).strip().upper() == str(expected).strip().upper()


def as_int(value):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def same_year(fused, expected):
    return as_int(fused) is not None and as_int(fused) == as_int(expected)


def similar_paper_count(fused, expected):
    """Correct if the fused count is off by at most PAPER_COUNT_TOLERANCE of the gold count."""
    fused, expected = as_int(fused), as_int(expected)
    if fused is None or expected is None:
        return False
    return abs(fused - expected) <= PAPER_COUNT_TOLERANCE * expected


COMPARE = {
    "name": same_name,
    "name_variants": all_variants_found,
    "orcid": same_orcid,
    "current_affiliation": same_affiliation,
    "country": same_country,
    "first_publication_year": same_year,
    "last_publication_year": same_year,
    "paper_count": similar_paper_count,
}


def build_evaluation_strategy():
    """PyDI's DataFusionEvaluator takes the comparison functions from a strategy. The resolver is not used."""
    strategy = DataFusionStrategy("researchers-evaluation")
    for attribute in EVALUATED:
        strategy.add_attribute_fuser(attribute, voting, evaluation_function=COMPARE[attribute])
    return strategy


# ---------------------------------------------------------------------------------------------------------------
# Candidate conflict resolution functions for compare: (label, function, settings)
# ---------------------------------------------------------------------------------------------------------------


def favour(*order):
    """Take the value of the first source in order that has one."""
    return (" > ".join(order), datafusion.favour_datasets, {"source_preferences": list(order)})


# Every order of the three sources
SOURCE_ORDERS = [favour(*order) for order in itertools.permutations(SOURCES)]

TEXT_FUNCTIONS = [
    ("longest_string", longest_string, {}),
    ("shortest_string", shortest_string, {}),
    ("voting", voting, {}),
]

NUMBER_FUNCTIONS = [
    ("minimum", minimum, {}),
    ("maximum", maximum, {}),
    ("median", median, {}),
    ("voting", voting, {}),
]

# To try another function, add it here.
CANDIDATES = {
    "name": TEXT_FUNCTIONS + SOURCE_ORDERS,
    "name_variants": [("union", union, {})] + SOURCE_ORDERS,
    "orcid": [("voting", voting, {})] + SOURCE_ORDERS,
    "current_affiliation": TEXT_FUNCTIONS + SOURCE_ORDERS,
    "country": [("voting", voting, {})] + SOURCE_ORDERS,
    "first_publication_year": NUMBER_FUNCTIONS + SOURCE_ORDERS,
    "last_publication_year": NUMBER_FUNCTIONS + SOURCE_ORDERS,
    "paper_count": NUMBER_FUNCTIONS + SOURCE_ORDERS,
}


# ---------------------------------------------------------------------------------------------------------------
# Reading files
# ---------------------------------------------------------------------------------------------------------------


def read_jsonl(path, keep=lambda record: True):
    records = []
    with open(path, encoding="utf-8") as file:
        for line in file:
            if line.strip():
                record = json.loads(line)
                if keep(record):
                    records.append(record)
    return records


def openalex_id_of_fused(record):
    """Fused records of older runs have no openalex_id column yet; then it is taken from the provenance."""
    if record.get("openalex_id"):
        return str(record["openalex_id"])
    return datafusion.openalex_id_of(record.get("_fusion_sources", []), record.get("_fusion_source_datasets", []))


def read_fused(fused_path, openalex_ids):
    """The fused records of these OpenAlex authors, by OpenAlex id."""
    fused = {}
    for record in read_jsonl(fused_path):
        openalex_id = openalex_id_of_fused(record)
        if openalex_id in openalex_ids:
            fused[openalex_id] = record
    return fused


def read_correspondences(correspondences_path, openalex_ids, with_orcid=True):
    correspondences = pd.DataFrame(
        read_jsonl(correspondences_path, lambda record: str(record["openalex_id"]) in openalex_ids)
    )
    if correspondences.empty:
        return correspondences
    correspondences["openalex_id"] = correspondences["openalex_id"].astype(str)
    correspondences["source_id"] = correspondences["source_id"].astype(str)
    if not with_orcid:
        correspondences = correspondences[correspondences["source"] == "dblp"]
    return correspondences


def load_gold_standard(path):
    """The checked researchers of the gold standard, one row per researcher."""
    if not Path(path).exists():
        sys.exit(f"{path} does not exist. Create it with the draft command and check it by hand.")
    records = read_jsonl(path)
    checked = [record for record in records if record.get("checked_by")]
    print(f"gold standard: {len(checked)} of {len(records)} researchers checked (only those are used)")
    if not checked:
        sys.exit('No researcher is checked yet: set "checked_by" for every researcher you have checked.')
    gold = pd.DataFrame(checked)
    gold["openalex_id"] = gold["openalex_id"].astype(str)
    return gold[["openalex_id"] + EVALUATED + ["note"]] if "note" in gold else gold[["openalex_id"] + EVALUATED]


# ---------------------------------------------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------------------------------------------


def score_attribute(fused, gold, attribute):
    """Counts and accuracies of one attribute, and the wrong values. fused and gold are tables with openalex_id
    and the attribute; researchers without a gold value are not counted."""
    compare = COMPARE[attribute]
    fused_values = {}
    if attribute in fused:
        fused_values = dict(zip(fused["openalex_id"], fused[attribute]))

    with_gold = 0
    with_both = 0
    correct = 0
    errors = []
    for openalex_id, expected in zip(gold["openalex_id"], gold[attribute]):
        if not has_value(expected):
            continue
        with_gold += 1
        value = fused_values.get(openalex_id)
        if not has_value(value):
            errors.append({"openalex_id": openalex_id, "attribute": attribute, "fused": None, "gold": expected})
            continue
        with_both += 1
        if compare(value, expected):
            correct += 1
        else:
            errors.append({"openalex_id": openalex_id, "attribute": attribute, "fused": value, "gold": expected})

    score = {
        "correct": correct,
        "with_gold_value": with_gold,
        "with_fused_value": with_both,
        "accuracy": round(correct / with_gold, 3) if with_gold else None,
        "accuracy_when_filled": round(correct / with_both, 3) if with_both else None,
    }
    return score, errors


# ---------------------------------------------------------------------------------------------------------------
# draft: pick researchers for the gold standard
# ---------------------------------------------------------------------------------------------------------------


# Columns of the CSRankings CSV that are read
CSRANKINGS_COLUMNS = [
    "person_id",
    "name",
    "dblp_name_variants",
    "orcid",
    "affiliation",
    "countryabbrv",
    "first_ai_year",
    "last_ai_year",
    "papers_all_csr",
]


def load_csrankings(csv_path):
    """The CSRankings CSV in the integrated schema. Only researchers with a real ORCID iD (it is the link) and
    a value for every evaluated attribute.

    The years and the paper count of CSRankings only count papers at top AI venues; ours count all works.
    They are a first guess only and must be checked by hand (e.g. on the researcher's DBLP page).
    """
    csv = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
    missing = [column for column in CSRANKINGS_COLUMNS if column not in csv.columns]
    if missing:
        sys.exit(f"{csv_path} has no column {', '.join(missing)}")

    rows = []
    for record in csv.to_dict("records"):
        if record["orcid"] in ("", NO_ORCID):
            continue

        # dblp_name_variants: 'Alan L. Yuille | Alan Loddon Yuille'. The first one is the name itself.
        variants = []
        for variant in record["dblp_name_variants"].split("|"):
            variant = variant.strip()
            if variant and normalize_name(variant) != normalize_name(record["name"]):
                variants.append(variant)

        row = {
            "csrankings_id": record["person_id"],
            "name": record["name"],
            "name_variants": variants,
            "orcid": record["orcid"],
            "current_affiliation": record["affiliation"] or None,
            "country": record["countryabbrv"].upper() or None,
            "first_publication_year": as_int(record["first_ai_year"]),
            "last_publication_year": as_int(record["last_ai_year"]),
            "paper_count": as_int(record["papers_all_csr"]),
        }
        if all(has_value(row[attribute]) for attribute in EVALUATED):
            rows.append(row)
    return rows


def link_by_orcid(csrankings, openalex_records):
    """Pairs (CSRankings researcher, OpenAlex record) with the same ORCID iD. An ORCID iD that several OpenAlex
    records have is not a clear link, so it is skipped."""
    by_orcid = {}
    for record in openalex_records:
        if record.get("orcid"):
            by_orcid.setdefault(str(record["orcid"]).strip(), []).append(record)
    pairs = []
    for researcher in csrankings:
        records = by_orcid.get(researcher["orcid"].strip(), [])
        if len(records) == 1:
            pairs.append((researcher, records[0]))
    return pairs


def comparable(attribute, value):
    """A form of the value in which two ways of writing the same thing are equal, to find conflicts."""
    if attribute == "name":
        return normalize_name(value)
    if attribute == "name_variants":
        return frozenset(normalize_name(name) for name in as_list(value))
    if attribute == "current_affiliation":
        return frozenset(affiliation_words(value))
    if attribute in NUMERIC:
        return as_int(value)
    return str(value).strip().upper()


def conflicting_attributes(source_values):
    """The attributes for which the sources have different values."""
    conflicts = []
    for attribute in EVALUATED:
        values = set()
        for values_of_source in source_values.values():
            value = values_of_source.get(attribute)
            if has_value(value):
                values.add(comparable(attribute, value))
        if len(values) > 1:
            conflicts.append(attribute)
    return conflicts


def draft(args):
    if args.out.exists() and not args.force:
        sys.exit(f"{args.out} exists and may contain hand labels. Use --force to overwrite it.")

    csrankings = load_csrankings(args.csrankings)
    openalex_orcids = {researcher["orcid"].strip() for researcher in csrankings}
    openalex_records = read_jsonl(args.openalex, lambda record: str(record.get("orcid") or "").strip() in openalex_orcids)
    pairs = link_by_orcid(csrankings, openalex_records)

    openalex_ids = {str(record["source_id"]) for _, record in pairs}
    fused = read_fused(args.fused, openalex_ids)
    correspondences = read_correspondences(args.correspondences, openalex_ids, with_orcid=args.orcid is not None)
    print(
        f"CSRankings: {len(csrankings)} with ORCID iD, {len(pairs)} linked to OpenAlex, "
        f"{len(fused)} of them in the fusion"
    )

    # The DBLP and ORCID records of the linked researchers
    records_by_source = {}
    for source, path in (("dblp", args.dblp), ("orcid", args.orcid)):
        if path is None or correspondences.empty:
            continue
        ids = set(correspondences.loc[correspondences["source"] == source, "source_id"])
        for record in read_jsonl(path, lambda record: str(record["source_id"]) in ids):
            records_by_source[(source, str(record["source_id"]))] = record

    candidates = []
    for researcher, openalex_record in pairs:
        openalex_id = str(openalex_record["source_id"])
        if openalex_id not in fused:
            continue  # only matched authors are fused

        sources = {"openalex": {attribute: openalex_record.get(attribute) for attribute in EVALUATED}}
        matches = correspondences[correspondences["openalex_id"] == openalex_id]
        for source, source_id in zip(matches["source"], matches["source_id"]):
            record = records_by_source.get((source, source_id))
            if record is not None:
                sources[source] = {attribute: record.get(attribute) for attribute in EVALUATED}

        gold_values = {attribute: researcher[attribute] for attribute in EVALUATED}
        candidates.append(
            {
                "openalex_id": openalex_id,
                "csrankings_id": researcher["csrankings_id"],
                **gold_values,
                "checked_by": None,
                "note": "",
                "conflicts": conflicting_attributes(sources),
                "sources": sources,
                "fused": {attribute: fused[openalex_id].get(attribute) for attribute in EVALUATED},
            }
        )

    # Researchers with the most conflicts first; the ids keep the order the same in every run
    candidates.sort(key=lambda candidate: (-len(candidate["conflicts"]), candidate["openalex_id"]))
    chosen = candidates[: args.size]
    if len(chosen) < MIN_SIZE:
        print(f"WARNING: only {len(chosen)} researchers qualify, fewer than {MIN_SIZE}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as file:
        for candidate in chosen:
            file.write(json.dumps(candidate, ensure_ascii=False) + "\n")

    conflict_counts = {attribute: sum(attribute in c["conflicts"] for c in chosen) for attribute in EVALUATED}
    print(f"written: {args.out} ({len(chosen)} researchers)")
    print(f"researchers with a conflict per attribute: {conflict_counts}")
    print('Now check every value by hand, correct it and set "checked_by". "sources" and "fused" are only help.')


# ---------------------------------------------------------------------------------------------------------------
# compare: try the candidate functions on the gold standard researchers
# ---------------------------------------------------------------------------------------------------------------


def load_fusion_input(args, openalex_ids):
    """The prepared datasets and correspondences of datafusion.py, only for the gold standard researchers."""
    correspondences = read_correspondences(args.correspondences, openalex_ids, with_orcid=args.orcid is not None)
    if correspondences.empty:
        sys.exit("None of the gold standard researchers has a correspondence, so none of them is fused.")

    datasets = [datafusion.prepare_records(args.openalex, "openalex", datafusion.TRUST_SCORES["openalex"], openalex_ids)]
    for source, path in (("dblp", args.dblp), ("orcid", args.orcid)):
        ids = set(correspondences.loc[correspondences["source"] == source, "source_id"])
        if path is not None and ids:
            datasets.append(datafusion.prepare_records(path, source, datafusion.TRUST_SCORES[source], ids))

    print(
        "fusion input: "
        + ", ".join(f"{len(dataset)} {dataset.attrs['dataset_name']}" for dataset in datasets)
        + f", {len(correspondences)} correspondences"
    )
    return datasets, datafusion.prepare_correspondences(correspondences)


def fuse_one_attribute(datasets, correspondences, attribute, function, settings):
    """Fuse only this attribute, the way datafusion.run() does. Returns openalex_id and the fused value.
    function None: no rule, PyDI takes the first value that is not empty."""
    strategy = DataFusionStrategy(f"compare-{attribute}")
    if function is not None:
        strategy.add_attribute_fuser(attribute, function, **settings)

    small_datasets = []
    for dataset in datasets:
        columns = [column for column in ("source_id", "trust_score", attribute) if column in dataset]
        small = dataset[columns].copy()
        small.attrs = dict(dataset.attrs)
        small_datasets.append(small)

    fused = DataFusionEngine(strategy).run(
        datasets=small_datasets, correspondences=correspondences, id_column="source_id"
    )
    fused = datafusion.add_openalex_id(fused)
    return fused.reindex(columns=["openalex_id", attribute])


def compare(args):
    gold = load_gold_standard(args.gold)
    datasets, correspondences = load_fusion_input(args, set(gold["openalex_id"]))
    current_strategy = datafusion.build_strategy()

    rows = []
    for attribute in EVALUATED:
        current = current_strategy.get_attribute_fuser(attribute)
        current_label = "current: " + (current.resolver.__name__ if current is not None else "first non-empty")
        candidates = [(current_label, current, {})] + CANDIDATES[attribute]

        attribute_rows = []
        for label, function, settings in candidates:
            fused = fuse_one_attribute(datasets, correspondences, attribute, function, settings)
            score, _ = score_attribute(fused, gold, attribute)
            attribute_rows.append({"attribute": attribute, "function": label, **score})

        current_accuracy = attribute_rows[0]["accuracy"]
        for row in attribute_rows:
            if row["accuracy"] is None or current_accuracy is None:
                row["vs_current"] = None
            else:
                row["vs_current"] = round(row["accuracy"] - current_accuracy, 3)
        rows += attribute_rows

    table = pd.DataFrame(rows)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.out_dir / "fusion_comparison.csv", index=False)
    markdown = comparison_markdown(table)
    (args.out_dir / "fusion_comparison.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"written: {args.out_dir / 'fusion_comparison.csv'}, {args.out_dir / 'fusion_comparison.md'}")


def comparison_markdown(table):
    """One table per attribute, the best function first and in bold."""
    lines = []
    for attribute, rows in table.groupby("attribute", sort=False):
        rows = rows.sort_values(["accuracy", "accuracy_when_filled"], ascending=False, na_position="last")
        best = rows["accuracy"].max()
        lines += [
            f"### {attribute}",
            "",
            "| function | correct | accuracy | accuracy when filled | vs current |",
            "|---|---|---|---|---|",
        ]
        for row in rows.itertuples():
            name = f"**{row.function}**" if row.accuracy == best else row.function
            vs_current = "" if pd.isna(row.vs_current) else f"{row.vs_current:+.3f}"
            lines.append(
                f"| {name} | {row.correct}/{row.with_gold_value} | {row.accuracy} | "
                f"{row.accuracy_when_filled} | {vs_current} |"
            )
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------------
# evaluate: score the result of datafusion.py
# ---------------------------------------------------------------------------------------------------------------


def evaluate(args):
    gold = load_gold_standard(args.gold)
    fused_records = read_fused(args.fused, set(gold["openalex_id"]))
    print(f"gold standard researchers in the fusion: {len(fused_records)} of {len(gold)}")

    fused = pd.DataFrame(
        [{"openalex_id": openalex_id, **{a: record.get(a) for a in EVALUATED}} for openalex_id, record in fused_records.items()],
        columns=["openalex_id"] + EVALUATED,
    )

    per_attribute = {}
    errors = []
    for attribute in EVALUATED:
        per_attribute[attribute], attribute_errors = score_attribute(fused, gold, attribute)
        errors += attribute_errors

    # The note of the gold standard explains many errors, so it goes along
    notes = dict(zip(gold["openalex_id"], gold["note"])) if "note" in gold else {}
    names = dict(zip(gold["openalex_id"], gold["name"]))
    for error in errors:
        error["name"] = names.get(error["openalex_id"])
        error["note"] = notes.get(error["openalex_id"], "")

    # The same with PyDI's evaluator (it counts a missing fused value as wrong, like accuracy above)
    pydi_result = DataFusionEvaluator(build_evaluation_strategy()).evaluate(
        fused, "openalex_id", gold[["openalex_id"] + EVALUATED], "openalex_id"
    )

    result = {
        "gold_standard_researchers": len(gold),
        "in_the_fusion": len(fused_records),
        "per_attribute": per_attribute,
        "pydi": {key: (round(value, 3) if isinstance(value, float) else value) for key, value in pydi_result.items()},
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    with open(args.out_dir / "evaluation.json", "w", encoding="utf-8") as file:
        file.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    with open(args.out_dir / "evaluation_errors.jsonl", "w", encoding="utf-8") as file:
        for error in errors:
            file.write(json.dumps(error, ensure_ascii=False, default=str) + "\n")

    for attribute, score in per_attribute.items():
        print(f"  {attribute:<20} {score['correct']:>3}/{score['with_gold_value']:<3} accuracy {score['accuracy']}")
    print(f"written: {args.out_dir / 'evaluation.json'}, {args.out_dir / 'evaluation_errors.jsonl'} ({len(errors)} errors)")


# ---------------------------------------------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="Gold standard and evaluation of the data fusion.")
    commands = parser.add_subparsers(dest="command", required=True)

    def fusion_input(command, fused=False):
        if fused:
            command.add_argument("--fused", type=Path, required=True, help="fused_authors.jsonl of datafusion.py")
        command.add_argument("--openalex", type=Path, required=True, help="openalex_recent.jsonl")
        command.add_argument("--dblp", type=Path, required=True, help="dblp.jsonl")
        command.add_argument("--orcid", type=Path, help="orcid.jsonl (optional, like in datafusion.py)")
        command.add_argument("--correspondences", type=Path, required=True, help="correspondences.jsonl of decide_matches")

    draft_command = commands.add_parser("draft", help="pick researchers for the gold standard")
    fusion_input(draft_command, fused=True)
    draft_command.add_argument("--csrankings", type=Path, default=CSRANKINGS, help=f"default: {CSRANKINGS}")
    draft_command.add_argument(
        "--size",
        type=int,
        default=25,
        choices=range(MIN_SIZE, MAX_SIZE + 1),
        metavar=f"{MIN_SIZE}-{MAX_SIZE}",
        help="number of researchers (default 25)",
    )
    draft_command.add_argument("--out", type=Path, default=GOLD_STANDARD, help=f"default: {GOLD_STANDARD}")
    draft_command.add_argument("--force", action="store_true", help="overwrite an existing gold standard")
    draft_command.set_defaults(run=draft)

    compare_command = commands.add_parser("compare", help="try conflict resolution functions per attribute")
    fusion_input(compare_command)
    compare_command.set_defaults(run=compare)

    evaluate_command = commands.add_parser("evaluate", help="score fused_authors.jsonl")
    evaluate_command.add_argument("--fused", type=Path, required=True, help="fused_authors.jsonl of datafusion.py")
    evaluate_command.set_defaults(run=evaluate)

    for command in (compare_command, evaluate_command):
        command.add_argument("--gold", type=Path, default=GOLD_STANDARD, help=f"default: {GOLD_STANDARD}")
        command.add_argument("--out-dir", type=Path, default=Path("data/fusion"))

    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
