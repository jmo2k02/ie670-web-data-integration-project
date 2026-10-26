"""Publication evidence and explicitly named evaluation denominators."""

import statistics

from .data import OrcidWorks
from .normalization import normalize_doi, normalize_title


def compare_works(works: list[dict], profile: OrcidWorks, k: int) -> dict:
    prefix = works[:k]
    dois = {doi for work in prefix if (doi := normalize_doi(work.get("doi")))}
    titles = {title for work in prefix if (title := normalize_title(work.get("title")))}
    shared_dois = sorted(dois & profile.dois)
    shared_titles = sorted(titles & profile.titles)
    title_only = {
        title for work in prefix
        if (title := normalize_title(work.get("title"))) in profile.titles
        and normalize_doi(work.get("doi")) not in profile.dois
    }
    valid_entries = sum(normalize_doi(work.get("doi")) is not None for work in prefix)
    return {
        "openalex_work_records": len(prefix),
        "openalex_valid_doi_entries": valid_entries,
        "openalex_unique_dois": len(dois),
        "openalex_unique_titles": len(titles),
        "shared_doi_count": len(shared_dois),
        "shared_title_count": len(shared_titles),
        "title_matches_without_shared_doi": len(title_only),
        "shared_dois": shared_dois,
        "shared_titles": shared_titles,
    }


def summarize(rows: list[dict]) -> dict[str, dict]:
    def percent(numerator: int, denominator: int) -> float | None:
        return round(100 * numerator / denominator, 2) if denominator else None

    summaries = {}
    for k in sorted({row["k"] for row in rows}):
        group = [row for row in rows if row["k"] == k]
        success = [row for row in group if row["status"] == "ok"]
        usable = [row for row in success if row["orcid_unique_dois"]
                  and row["openalex_unique_dois"]]
        one = sum(row["shared_doi_count"] >= 1 for row in success)
        two = sum(row["shared_doi_count"] >= 2 for row in success)
        total_works = sum(row["openalex_work_records"] for row in success)
        valid_entries = sum(row.get("openalex_valid_doi_entries", 0) for row in success)
        summaries[str(k)] = {
            "sampled_pairs": len(group),
            "successful_fetches": len(success),
            "failed_fetches": sum(row["status"] == "fetch_error" for row in group),
            "not_attempted_pairs": sum(row["status"] == "not_attempted" for row in group),
            "pairs_with_orcid_works": sum(row["orcid_work_entries"] > 0 for row in group),
            "pairs_without_orcid_works": sum(row["orcid_work_entries"] == 0 for row in group),
            "pairs_without_orcid_dois": sum(row["orcid_unique_dois"] == 0 for row in group),
            "pairs_without_openalex_works": sum(
                row["openalex_work_records"] == 0 for row in success
            ),
            "pairs_without_openalex_dois": sum(
                row["openalex_unique_dois"] == 0 for row in success
            ),
            "doi_usable_pairs": len(usable),
            "zero_shared_doi": sum(row["shared_doi_count"] == 0 for row in success),
            "zero_shared_doi_among_usable": sum(row["shared_doi_count"] == 0 for row in usable),
            "at_least_one_shared_doi": one,
            "at_least_two_shared_dois": two,
            "at_least_one_pct_sampled": percent(one, len(group)),
            "at_least_one_pct_successful": percent(one, len(success)),
            "at_least_two_pct_successful": percent(two, len(success)),
            "at_least_one_pct_usable": percent(one, len(usable)),
            "at_least_two_pct_usable": percent(two, len(usable)),
            "median_shared_dois_successful": (
                statistics.median(row["shared_doi_count"] for row in success) if success else None
            ),
            "recent_publication_doi_fill_pct": percent(valid_entries, total_works),
            "pairs_with_exact_title_overlap": sum(row["shared_title_count"] > 0 for row in success),
            "pairs_with_similar_name_competitors": sum(
                row["similar_name_competitors"] > 0 for row in success
            ),
        }
    return summaries
