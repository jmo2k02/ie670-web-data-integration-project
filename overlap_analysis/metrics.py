"""Publication evidence and explicitly named evaluation denominators."""

import statistics
from collections import defaultdict

from .data import OrcidWorks
from .normalization import normalize_doi, normalize_title

DOI_TITLE_CATEGORIES = (
    "comparable", "agree", "disagree", "missing_openalex", "missing_orcid", "missing_both",
)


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
    valid_titles = sum(bool(normalize_title(work.get("title"))) for work in prefix)
    blank_titles = sum(work.get("title") is None or (
        isinstance(work.get("title"), str) and not work["title"].strip()) for work in prefix)
    doi_titles = defaultdict(set)
    for work in prefix:
        doi, title = normalize_doi(work.get("doi")), normalize_title(work.get("title"))
        if doi and title:
            doi_titles[doi].add(title)
    agreement = dict.fromkeys(DOI_TITLE_CATEGORIES, 0)
    disagreements = []
    for doi in shared_dois:
        left, right = doi_titles[doi], profile.doi_titles.get(doi, frozenset())
        if left and right:
            agreement["comparable"] += 1
            agreement["agree" if left & right else "disagree"] += 1
            if not left & right and len(disagreements) < 3:
                disagreements.append({"doi": doi, "openalex_titles": sorted(left)[:3],
                                      "orcid_titles": sorted(right)[:3]})
        else:
            category = "missing_both" if not left and not right else (
                "missing_openalex" if not left else "missing_orcid")
            agreement[category] += 1
    return {
        "openalex_work_records": len(prefix),
        "openalex_valid_doi_entries": valid_entries,
        "openalex_unique_dois": len(dois),
        "openalex_unique_titles": len(titles),
        "openalex_valid_title_entries": valid_titles,
        "openalex_missing_title_entries": len(prefix) - valid_titles,
        "openalex_blank_title_entries": blank_titles,
        "openalex_duplicate_title_entries": valid_titles - len(titles),
        "orcid_unique_titles": len(profile.titles),
        "orcid_valid_title_entries": profile.valid_title_entries,
        "orcid_missing_title_entries": profile.work_entries - profile.valid_title_entries,
        "orcid_blank_title_entries": profile.blank_title_entries,
        "orcid_duplicate_title_entries": profile.valid_title_entries - len(profile.titles),
        **{f"doi_title_{key}_count": value for key, value in agreement.items()},
        "shared_doi_count": len(shared_dois),
        "shared_title_count": len(shared_titles),
        "title_matches_without_shared_doi": len(title_only),
        "shared_dois": shared_dois,
        "shared_titles": shared_titles,
        "doi_title_disagreements": disagreements,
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
        result = summaries[str(k)]
        title_usable = [r for r in success if r.get("openalex_unique_titles", 0)
                        and r.get("orcid_unique_titles", 0)]
        title_one = sum(r["shared_title_count"] >= 1 for r in success)
        title_two = sum(r["shared_title_count"] >= 2 for r in success)
        both = sum(r["shared_doi_count"] > 0 and r["shared_title_count"] > 0 for r in success)
        for source in ("openalex", "orcid"):
            for category in ("valid", "missing", "blank", "duplicate"):
                key = f"{source}_{category}_title_entries"
                result[key] = sum(r.get(key, 0) for r in success)
            denominator = total_works if source == "openalex" else sum(
                r["orcid_work_entries"] for r in success)
            result[f"{source}_work_entries"] = denominator
            result[f"{source}_title_fill_pct"] = percent(
                result[f"{source}_valid_title_entries"], denominator)
            result[f"{source}_unique_titles_sum"] = sum(
                r.get(f"{source}_unique_titles", 0) for r in success)
        for category in DOI_TITLE_CATEGORIES:
            key = f"doi_title_{category}_count"
            result[key] = sum(r.get(key, 0) for r in success)
        result.update({
            "successful_pairs_without_orcid_works": sum(r["orcid_work_entries"] == 0 for r in success),
            "title_usable_pairs": len(title_usable),
            "pairs_with_at_least_two_shared_titles": title_two,
            "shared_titles_sum": sum(r["shared_title_count"] for r in success),
            "shared_dois_sum": sum(r["shared_doi_count"] for r in success),
            "title_at_least_one_pct_successful": percent(title_one, len(success)),
            "title_at_least_one_pct_usable": percent(title_one, len(title_usable)),
            "title_at_least_two_pct_usable": percent(title_two, len(title_usable)),
            "zero_shared_title_among_usable": sum(r["shared_title_count"] == 0 for r in title_usable),
            "pairs_without_openalex_titles": sum(not r.get("openalex_unique_titles", 0) for r in success),
            "pairs_without_orcid_titles": sum(not r.get("orcid_unique_titles", 0) for r in success),
            "orcid_works_without_titles": sum(r["orcid_work_entries"] > 0
                and not r.get("orcid_unique_titles", 0) for r in success),
            "orcid_has_titles_openalex_does_not": sum(r.get("orcid_unique_titles", 0) > 0
                and not r.get("openalex_unique_titles", 0) for r in success),
            "pairs_with_both_doi_and_title_overlap": both,
            "pairs_with_doi_only_overlap": one - both,
            "pairs_with_title_only_overlap": title_one - both,
            "pairs_with_neither_overlap": len(success) - one - title_one + both,
            "pairs_with_doi_or_title_overlap": one + title_one - both,
            "doi_overlap_pairs_with_title_overlap_pct": percent(both, one),
            "pairs_with_name_similarity": sum(bool(r.get("reference_name_pass")) for r in success),
            "pairs_with_name_and_title_overlap": sum(bool(r.get("reference_name_pass"))
                and r["shared_title_count"] > 0 for r in success),
            "pairs_with_name_and_two_title_overlaps": sum(bool(r.get("reference_name_pass"))
                and r["shared_title_count"] >= 2 for r in success),
        })
        result["doi_title_agreement_pct_comparable"] = percent(
            result["doi_title_agree_count"], result["doi_title_comparable_count"])
    return summaries
