"""Portable CSV evidence and a short, explicitly qualified study report."""

import csv
import json
from pathlib import Path


def write_csv(path: Path, rows: list[dict], fields: tuple[str, ...] = ()) -> None:
    columns = list(dict.fromkeys([*fields, *(key for row in rows for key in row)]))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                for key, value in row.items()
            })


def write_report(path: Path, summary: dict) -> None:
    def pct(value: float | None) -> str:
        return f"{value:.2f}%" if value is not None else "n/a"

    lines = [
        "# OpenAlex–ORCID recent-publication overlap pilot", "",
        f"Collection status: **{'complete' if summary['complete'] else 'INCOMPLETE'}**.",
        f"Sample: {summary['sample_size']} distinct reference pairs; seed {summary['seed']}; "
        f"publication cutoff {summary['as_of']}.",
        (f"Publication window: **{summary['from_publication_date']} through {summary['as_of']}**; "
         f"at most **{summary['max_works']}** publications per author."
         if summary.get("from_publication_date") else
         f"No lower publication-date boundary; at most {summary.get('max_works', max(map(int, summary['metrics'])))} "
         "publications per author."),
        "",
        "## Results", "",
        "| Latest publications | Successful / sampled | DOI-usable pairs | Zero shared DOI / usable "
        "| At least 1 | At least 2 | At least 1 / successful | At least 1 / usable "
        "| Similar-name competitors |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for k, row in summary["metrics"].items():
        lines.append(
            f"| {k} | {row['successful_fetches']} / {row['sampled_pairs']} "
            f"| {row['doi_usable_pairs']} | {row['zero_shared_doi_among_usable']} "
            f"| {row['at_least_one_shared_doi']} | {row['at_least_two_shared_dois']} "
            f"| {pct(row['at_least_one_pct_successful'])} "
            f"| {pct(row['at_least_one_pct_usable'])} "
            f"| {row['pairs_with_similar_name_competitors']} |"
        )
    largest = summary["metrics"][str(max(map(int, summary["metrics"])))]
    lines += [
        "", f"ORCID profiles without works: {largest['pairs_without_orcid_works']}. "
        f"Without usable DOIs: {largest['pairs_without_orcid_dois']}.",
        f"Among successful OpenAlex retrievals, authors without publications: "
        f"{largest['pairs_without_openalex_works']}; without usable DOIs: "
        f"{largest['pairs_without_openalex_dois']}.",
        f"Failed retrievals: {largest['failed_fetches']}; not attempted: "
        f"{largest['not_attempted_pairs']}.",
        f"Authors fetched online this run: {summary['authors_fetched']}; reused from cache: "
        f"{summary['authors_from_cache']}.",
        f"Cached lists date-filtered from compatible unrestricted collections: "
        f"{summary.get('authors_from_unbounded_cache', 0)}.",
        "", "## How this was measured", "",
        "- Reference pairs agree on normalized primary ORCID. ORCID is an evaluation label, "
        "not a similarity feature. Duplicate-ID groups are excluded from the sampling frame.",
        "- Sampling is uniform over the eligible, sorted ORCID IDs, with a fixed random seed. "
        "Empty ORCID works lists are retained.",
        "- OpenAlex is filtered to the core corpus and the following work types before sorting "
        "by publication date and limiting the response: " + ", ".join(summary["publication_types"]) + ".",
        (f"- Recent means publications dated {summary['from_publication_date']} through "
         f"{summary['as_of']}, inclusive, sorted newest first and capped at {summary['max_works']}, "
         "across all venues and topics."
         if summary.get("from_publication_date") else
         "- Recent means the latest N publication records through the cutoff date, across all "
         "venues and topics, without a lower date boundary."),
        "- Compatible unrestricted top-N caches can be filtered to the date window locally. "
        "This gives the same capped results as applying the lower date filter before the limit. "
        "Original retrieval timestamps and source queries are retained. The total number of "
        "matching publications is left unknown when a capped cache cannot establish it.",
        "- The first k records are taken before missing DOIs and duplicate DOI values are removed. "
        "If fewer than k publications are available, all returned records are used.",
        "- Those publications are compared with the entire locally saved ORCID works list. "
        "The ORCID export lacks per-publication years and work-type labels.",
        "- A successful fetch includes a valid empty OpenAlex response. Failed or unattempted "
        "requests have blank overlap values and are not counted as zero overlap.",
        "- DOI-usable pairs have at least one valid DOI on each side within that prefix. "
        "The JSON summary also gives rates over all sampled pairs and rates for >=2 shared DOIs.",
        "- Titles are normalized exact-match supplementary evidence; they are reported separately "
        "and do not silently replace DOI matches.",
        "- All local ORCID profiles are scanned for the pilot DOIs. Competitors share a DOI and "
        f"have name similarity >= {summary['name_threshold']:.2f}. Name similarity is the best "
        "SequenceMatcher ratio over normalized, accent-folded, token-sorted name variants.",
        "", "## Interpretation and limitations", "",
        "This measures availability of publication evidence, not final author-matching accuracy. "
        "A shared paper can belong to coauthors; even multiple shared papers do not prove identity. "
        "Review candidate_pairs.csv and review_cases.csv before proposing matching thresholds.",
        "",
        "Equal ORCID IDs are weak reference labels, not manually verified ground truth. "
        "A different ORCID is not guaranteed to identify a different person. Results apply to "
        "this ORCID-linked, unambiguous subset, not to every AI researcher. Profiles with several "
        "observed OpenAlex ORCIDs are flagged for review. Source exports and the live API may "
        "describe different snapshots; incomplete/stale ORCID lists and preprint/publisher DOI "
        "differences can reduce observed overlap. Work-type labels are source classifications, "
        "not guarantees of peer review. Preprints are excluded by this study's configured types.",
        "",
        "See manifest.json for input SHA-256 hashes, the sample, query settings, and retrieval dates. "
        "Cached API metadata contain no authentication credentials.",
    ]
    if summary["stop_reason"]:
        lines += ["", "## Collection stopped", "", summary["stop_reason"],
                  "", "Rerun with the same inputs, seed, limits and --as-of date. "
                  "Successful responses are reused and failed/unattempted authors are retried."]
    lines += [
        "", "## API documentation", "",
        "- https://help.openalex.org/data/work-types/",
        "- https://help.openalex.org/api/filtering/",
        "- https://help.openalex.org/api/sorting/",
        "- https://help.openalex.org/api/authentication/", "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
