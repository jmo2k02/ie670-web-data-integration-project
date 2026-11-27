"""Building blocks of the fusion experiments in notebooks/05_data_fusion_experiments.ipynb.

The test set (TEST_SET, in git): 20 researchers with their expected values, one per line, identified by their
OpenAlex id. It was drawn once from CSRankings and is now maintained by hand. Only the test researchers are fused,
with the input of the newest data_fusion run, and evaluated with PyDI's DataFusionEvaluator, both with debug=True
(fuse_and_evaluate).

COMPARE holds our comparison function per attribute: they ignore differences in writing (accents, DBLP numbers,
abbreviations in affiliations) that PyDI's exact_match would count as errors.

The gold standard commands draft, compare and evaluate and the code that drew the test set from CSRankings were
removed; they are in git history (commit 934cd1c).
"""

import json
import re
import string
import sys
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from PyDI.fusion import DataFusionEngine, DataFusionEvaluator

from wdi.data_fusion import fusion as datafusion

# The test set with the expected values, maintained by hand. It is in git: data/ is not.
TEST_SET = Path(__file__).with_name("fusion_test_set.jsonl")

# The attributes of the test set (not works, homepage, citation_count, h_index).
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

# A paper count is correct if it is off by at most this share (sources count slightly different sets of papers)
PAPER_COUNT_TOLERANCE = 0.05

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


def as_int(value):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------------------------------
# Comparison functions: one per attribute. They get the fused value and the expected value and return True/False.
# ---------------------------------------------------------------------------------------------------------------


def same_name(fused, expected):
    return normalize_name(fused) == normalize_name(expected)


def all_variants_found(fused, expected):
    """Correct if every expected name variant is among the fused name variants."""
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


def same_year(fused, expected):
    return as_int(fused) is not None and as_int(fused) == as_int(expected)


def similar_paper_count(fused, expected):
    """Correct if the fused count is off by at most PAPER_COUNT_TOLERANCE of the expected count."""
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


def add_evaluation_functions(strategy):
    """Adds our comparison function (COMPARE) to every evaluated attribute that has no evaluation function yet.
    Without one, PyDI's evaluator uses exact_match."""
    for attribute in EVALUATED:
        if strategy.get_evaluation_function(attribute) is None:
            strategy.add_evaluation_function(attribute, COMPARE[attribute])
    return strategy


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


def inputs_of_fusion_run(env):
    """The input files of the newest data_fusion run, so the test fuses exactly what that run fused."""
    from wdi.core import datasets as ds

    newest = ds.versions("data_fusion", env=env, limit=1)
    if newest.empty:
        sys.exit(f"{env}/data_fusion has no versions yet: run the data_fusion stage in Dagster first.")
    inputs = newest["inputs"].iloc[0]
    print(f"inputs of {newest.index[0]}")

    def input_file(dataset, file):
        version = inputs.get(f"{env}/{dataset}")
        if version is None:
            return None
        return ds.path(version, file)

    return SimpleNamespace(
        fusion_version=newest.index[0],
        openalex=input_file("openalex_recent_unified", "openalex_recent.jsonl"),
        dblp=input_file("dblp_unified", "dblp.jsonl"),
        orcid=input_file("orcid_unified", "orcid.jsonl"),
        correspondences=input_file("decide_matches", "correspondences.jsonl"),
    )


def load_fusion_input(inputs, openalex_ids):
    """The prepared datasets and correspondences of datafusion.py, only for these OpenAlex authors."""
    correspondences = read_correspondences(inputs.correspondences, openalex_ids, with_orcid=inputs.orcid is not None)
    if correspondences.empty:
        sys.exit("None of the test researchers has a correspondence, so none of them is fused.")

    datasets = [datafusion.prepare_records(inputs.openalex, "openalex", datafusion.TRUST_SCORES["openalex"], openalex_ids)]
    for source, path in (("dblp", inputs.dblp), ("orcid", inputs.orcid)):
        ids = set(correspondences.loc[correspondences["source"] == source, "source_id"])
        if path is not None and ids:
            datasets.append(datafusion.prepare_records(path, source, datafusion.TRUST_SCORES[source], ids))

    print(
        "fusion input: "
        + ", ".join(f"{len(dataset)} {dataset.attrs['dataset_name']}" for dataset in datasets)
        + f", {len(correspondences)} correspondences"
    )
    return datasets, datafusion.prepare_correspondences(correspondences)


# ---------------------------------------------------------------------------------------------------------------
# The test set
# ---------------------------------------------------------------------------------------------------------------


def load_test_set(path=TEST_SET):
    """The test researchers with their expected values, one row per researcher."""
    test_set = pd.read_json(path, lines=True, dtype={"openalex_id": str, "orcid": str, "csrankings_id": str})
    print(f"test set: {path} ({len(test_set)} researchers)")
    return test_set


# ---------------------------------------------------------------------------------------------------------------
# Fusing and evaluating
# ---------------------------------------------------------------------------------------------------------------


def fuse_and_evaluate(strategy, datasets, correspondences, test_set, attributes, out_dir):
    """Fuses the test researchers with strategy and evaluates the attributes against the test set, like the PyDI
    exercise: both with debug=True, the logs go to out_dir. Returns PyDI's metrics and the fused records."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    fusion_debug_log = out_dir / "fusion_debug.jsonl"
    engine = DataFusionEngine(strategy, debug=True, debug_file=fusion_debug_log)
    fused = engine.run(datasets=datasets, correspondences=correspondences, id_column="source_id")
    fused = datafusion.add_values_from_works(fused)  # like datafusion.run(); does nothing without works
    fused = datafusion.add_openalex_id(fused)

    # The evaluator compares all attributes the fused records and the test set have in common, so the test set
    # gets only the attributes to evaluate.
    expected = test_set[["openalex_id"] + list(attributes)]

    evaluator = DataFusionEvaluator(
        strategy,
        debug=True,
        debug_file=out_dir / "fusion_evaluation_debug.jsonl",
        fusion_debug_logs=fusion_debug_log,
    )
    metrics = evaluator.evaluate(
        fused_df=fused, fused_id_column="openalex_id", expected_df=expected, expected_id_column="openalex_id"
    )
    return metrics, fused


def only_attribute(datasets, attribute):
    """The datasets with only the record id and one attribute, so that attribute is fused alone: fast, and the
    debug logs stay small. The attrs (dataset name, trust) are kept."""
    small_datasets = []
    for dataset in datasets:
        columns = ["source_id"]
        if attribute in dataset.columns:
            columns.append(attribute)
        small = dataset[columns].copy()
        small.attrs = dict(dataset.attrs)
        small_datasets.append(small)
    return small_datasets


def print_metrics(metrics, attributes):
    print(f"researchers evaluated: {metrics.get('num_evaluated_records', 0)}")
    print(f"overall accuracy: {metrics['overall_accuracy']:.3f}")
    for attribute in attributes:
        if f"{attribute}_accuracy" in metrics:
            print(f"  {attribute:<24} {metrics[f'{attribute}_accuracy']:.3f}  ({metrics[f'{attribute}_count']} researchers)")
