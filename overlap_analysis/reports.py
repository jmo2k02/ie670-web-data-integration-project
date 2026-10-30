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


def title_report_lines(metrics: dict, name_threshold: float) -> list[str]:
    """Shared detailed title analysis for offline full runs and sampled pilots."""
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.2f}%"

    largest = metrics[str(max(map(int, metrics)))]
    lines = ["", "## Title overlap independently of DOI", "",
        "Titles are compared without consulting DOI values. A title-usable pair has at least "
        "one usable title in each source; empty work lists remain in the all-pairs denominator.", "",
        "| Latest works | Compared pairs | Title-usable pairs | ≥1 shared title | ≥2 shared titles | ≥1 / all compared | ≥1 / title-usable | ≥2 / title-usable | Zero overlap / title-usable |",
        "|---|---|---|---|---|---|---|---|---|"]
    for k, r in metrics.items():
        lines.append(f"| {k} | {r['successful_fetches']:,} | {r['title_usable_pairs']:,} | "
            f"{r['pairs_with_exact_title_overlap']:,} | {r['pairs_with_at_least_two_shared_titles']:,} | "
            f"{pct(r['title_at_least_one_pct_successful'])} | {pct(r['title_at_least_one_pct_usable'])} | "
            f"{pct(r['title_at_least_two_pct_usable'])} | {r['zero_shared_title_among_usable']:,} |")
    lines += ["", "### DOI overlap versus title overlap (author pairs)", "",
        "These four categories are disjoint and add up to all successfully compared pairs. "
        "'Both' means evidence somewhere in each author's lists; it need not concern the same publication.", "",
        "| Latest works | Both DOI and title overlap | DOI overlap only | Title overlap only | Neither | Title overlap / DOI-overlap pairs |",
        "|---|---|---|---|---|---|"]
    for k, r in metrics.items():
        lines.append(f"| {k} | {r['pairs_with_both_doi_and_title_overlap']:,} | "
            f"{r['pairs_with_doi_only_overlap']:,} | {r['pairs_with_title_only_overlap']:,} | "
            f"{r['pairs_with_neither_overlap']:,} | {pct(r['doi_overlap_pairs_with_title_overlap_pct'])} |")
    lines += ["", "## Title agreement for DOI-matched publications", "",
        "DOI is used only to align publications for this diagnostic. Each shared DOI is counted once "
        "per author pair, regardless of duplicate records. 'Agree' means at least one normalized title "
        "variant agrees for that same DOI. 'Differ' means both sides have usable titles but none agree. "
        "A DOI with missing titles is not classified as a disagreement. "
        "Comparable = agree + differ; shared DOIs = comparable + the three missing-title categories.", "",
        "| Latest works | Shared author–DOI groups | Titles comparable | Agree | Differ | Missing OpenAlex only | Missing ORCID only | Missing both | Agree / comparable |",
        "|---|---|---|---|---|---|---|---|---|"]
    for k, r in metrics.items():
        lines.append(f"| {k} | {r['shared_dois_sum']:,} | {r['doi_title_comparable_count']:,} | "
            f"{r['doi_title_agree_count']:,} | {r['doi_title_disagree_count']:,} | "
            f"{r['doi_title_missing_openalex_count']:,} | {r['doi_title_missing_orcid_count']:,} | "
            f"{r['doi_title_missing_both_count']:,} | {pct(r['doi_title_agreement_pct_comparable'])} |")
    lines += ["", "## Title availability", "",
        "Counts below cover the reference pairs with successful OpenAlex results, not unmatched authors. "
        "ORCID uses its entire saved works list, so its counts repeat for each OpenAlex prefix. "
        "Missing/unusable means no letters or digits remain after normalization. Null/blank is a subset; "
        "other unusable values include punctuation-only or non-string titles. Duplicate entries count "
        "usable title occurrences beyond the first normalized occurrence within each author.", "",
        "| Latest works | Source | Work entries | Usable title entries | Missing/unusable title entries | Null/blank subset | Duplicate title entries | Unique titles summed per author | Title fill |",
        "|---|---|---|---|---|---|---|---|---|"]
    for k, r in metrics.items():
        for source in ("openalex", "orcid"):
            lines.append(f"| {k} | {'OpenAlex' if source == 'openalex' else 'ORCID'} | "
                f"{r[f'{source}_work_entries']:,} | {r[f'{source}_valid_title_entries']:,} | "
                f"{r[f'{source}_missing_title_entries']:,} | {r[f'{source}_blank_title_entries']:,} | "
                f"{r[f'{source}_duplicate_title_entries']:,} | {r[f'{source}_unique_titles_sum']:,} | "
                f"{pct(r[f'{source}_title_fill_pct'])} |")
    lines += ["", f"For the largest prefix ({max(map(int, metrics))} works), title coverage has these disjoint groups:", "",
        "| Title comparison status | Reference pairs |", "|---|---|",
        f"| Usable titles on both sides | {largest['title_usable_pairs']:,} |",
        f"| ORCID has no saved works | {largest['successful_pairs_without_orcid_works']:,} |",
        f"| ORCID has works but no usable titles | {largest['orcid_works_without_titles']:,} |",
        f"| ORCID has usable titles; OpenAlex does not | {largest['orcid_has_titles_openalex_does_not']:,} |",
        f"| Total successfully compared pairs | {largest['successful_fetches']:,} |", "",
        f"OpenAlex authors without usable titles: {largest['pairs_without_openalex_titles']:,}; "
        f"ORCID profiles without usable titles: {largest['pairs_without_orcid_titles']:,}. "
        "These two totals can overlap; authors with no works are included.",
        "", "## Name and title evidence", "",
        f"The reference names pass when their similarity is ≥ {name_threshold:.2f}. "
        "This uses the best SequenceMatcher ratio across accent-folded, token-sorted name variants. "
        "The combined evidence below uses names and titles only, without DOI or ORCID equality as similarity features.", "",
        "| Latest works | Name passes | Name + ≥1 shared title | Name + ≥2 shared titles | Name + ≥1 title / all compared |",
        "|---|---|---|---|---|"]
    for k, r in metrics.items():
        rate = (100 * r['pairs_with_name_and_title_overlap'] / r['successful_fetches']
                if r['successful_fetches'] else None)
        lines.append(f"| {k} | {r['pairs_with_name_similarity']:,} | "
            f"{r['pairs_with_name_and_title_overlap']:,} | {r['pairs_with_name_and_two_title_overlaps']:,} | {pct(rate)} |")
    lines += ["", "### Interpretation of title results", "",
        "- Normalization decodes HTML entities, applies Unicode NFKC and case folding, replaces non-alphanumeric characters with spaces, and collapses whitespace. This is exact equality after normalization, not fuzzy title matching, translation, or removal of subtitles. Accents and word order in titles are preserved.",
        "- Titles with null, blank, non-string, or punctuation-only values cannot match; empty titles never count as agreement. The first k works are selected before removing missing titles, with no backfill.",
        "- Duplicate titles are counted once for overlap within an author. Counts summed across author pairs are not globally unique publications: coauthors may share the same work, and different works can have the same title. Very short or generic titles can create false evidence.",
        "- DOI and ORCID are identifiers used for evaluation diagnostics/reference labels. Independent title overlap and name-plus-title evidence do not require a DOI. However, the evaluated population still consists of unambiguous ORCID-linked pairs; these rates are evidence coverage, not precision/recall for matching all possible author pairs.",
        "- Legacy similar-name competitor counts elsewhere in this report still use DOI sharing to find alternatives. They do not measure ambiguity of title-based candidate selection. This report does not implement or evaluate a complete author matcher.",
        "- DOI-aligned titles can differ because of metadata errors, formatting beyond normalization, translations, alternate versions, or title changes; differing titles do not by themselves establish different authors. Missing ORCID works cannot be recovered from this local comparison."]
    return lines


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
    lines += title_report_lines(summary["metrics"], summary["name_threshold"])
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
        "- Names and normalized publication titles are evaluated independently of DOI equality. "
        "DOI overlap is an identifier-based evaluation diagnostic, not a feature for the proposed author matcher.",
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
