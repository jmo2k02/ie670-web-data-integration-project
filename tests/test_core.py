import json

import pytest

from overlap_analysis import data, metrics, normalization


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" HTTPS://doi.org/10.1234/ABC.567 ", "10.1234/abc.567"),
        ("http://dx.doi.org/10.1234/ABC?tracking=yes", "10.1234/abc"),
        ("doi: 10.1234/ABC", "10.1234/abc"),
        ("https://doi.org/10.1234%2FABC", "10.1234/abc"),
        ("10.1234/a.b.", "10.1234/a.b."),
        ("https://example.com/10.1234/abc", None),
        ("not a DOI", None),
        ("10.1234/has a space", None),
        ("", None),
        (None, None),
    ],
)
def test_doi_comparison_handles_resolvers_without_damaging_suffix(value, expected):
    assert normalization.normalize_doi(value) == expected


def test_normalization_preserves_unicode_titles_and_normalizes_orcid_urls():
    assert normalization.normalize_title("HMD²: Learning &amp; Vision.") == (
        "hmd2 learning vision"
    )
    assert normalization.normalize_title("学习：机器学习！") == "学习 机器学习"
    assert normalization.normalize_orcid("https://orcid.org/0000-0002-9322-3515") == (
        "0000-0002-9322-3515"
    )
    assert normalization.normalize_orcid("not-an-orcid") is None


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def author(number, orcid, name="Alex Researcher"):
    return {
        "id": f"https://openalex.org/A{number}",
        "display_name": name,
        "orcid": orcid,
        "display_name_alternatives": [],
        "observed_orcids": [orcid] if orcid else [],
    }


def profile(orcid, name="Alex Researcher", works=None):
    return {"orcid": orcid, "name": name, "name_variants": [], "works": works or []}


def test_sampling_excludes_ambiguous_reference_ids_but_retains_empty_profiles(tmp_path):
    first, duplicate, last = (
        "0000-0002-9322-3515",
        "0000-0001-7703-9315",
        "0000-0002-5867-8231",
    )
    oa = write_json(
        tmp_path / "oa.json",
        [author(1, first), author(2, duplicate), author(3, duplicate), author(4, last)],
    )
    oc = write_json(tmp_path / "oc.json", [profile(first), profile(duplicate), profile(last)])
    population = data.load_population(oa, oc)
    sample = data.sample_pairs(population, size=2, seed=42)
    assert {pair.orcid for pair in sample} == {first, last}
    assert population.statistics["shared_primary_orcid_ids"] == 3
    assert population.statistics["openalex_duplicate_orcid_groups"] == 1
    assert [p.openalex_id for p in sample] == [
        p.openalex_id for p in data.sample_pairs(population, size=2, seed=42)
    ]
    assert all(p.orcid_work_entries == 0 for p in sample)
    with pytest.raises(ValueError, match="eligible"):
        data.sample_pairs(population, size=3, seed=42)


def test_input_reader_rejects_an_object_in_place_of_an_array(tmp_path):
    path = write_json(tmp_path / "wrong.json", {"results": []})
    with pytest.raises(ValueError, match="array"):
        list(data.iter_records(path))


def test_orcid_profile_deduplicates_dois_and_keeps_title_only_evidence(tmp_path):
    orcid = "0000-0002-9322-3515"
    path = write_json(
        tmp_path / "oc.json",
        [profile(orcid, works=[
            {"title": "Alpha.", "doi": "https://doi.org/10.1234/ABC"},
            {"title": "Alpha", "doi": "10.1234/abc"},
            {"title": "Only a title", "doi": ""},
        ])],
    )
    result = data.load_selected_profiles(path, {orcid})[orcid]
    assert result.dois == {"10.1234/abc"}
    assert result.titles == {"alpha", "only a title"}
    assert result.work_entries == 3
    assert result.duplicate_doi_entries == 1
    assert result.missing_doi_entries == 1


def test_prefix_is_taken_before_doi_filtering_and_duplicates_do_not_inflate_overlap():
    stored = data.OrcidWorks(
        orcid="0000-0002-9322-3515", name="Alex", aliases=(), work_entries=2,
        dois=frozenset({"10.1234/alpha", "10.1234/beta"}),
        titles=frozenset({"alpha", "beta"}), duplicate_doi_entries=0,
        missing_doi_entries=0, invalid_doi_entries=0,
    )
    works = [
        {"id": "W1", "doi": None, "title": "No identifier"},
        {"id": "W2", "doi": "10.1234/alpha", "title": "Alpha"},
        {"id": "W3", "doi": "https://doi.org/10.1234/ALPHA", "title": "Alpha"},
        {"id": "W4", "doi": "10.1234/beta", "title": "Beta"},
    ]
    two = metrics.compare_works(works, stored, 2)
    three = metrics.compare_works(works, stored, 3)
    assert two["openalex_work_records"] == 2
    assert two["openalex_unique_dois"] == 1
    assert two["shared_doi_count"] == 1
    assert three["shared_doi_count"] == 1
    assert metrics.compare_works(works, stored, 4)["shared_doi_count"] == 2


def test_summary_keeps_empty_profiles_and_failures_in_separate_denominators():
    rows = [
        {"k": 5, "status": "ok", "orcid_work_entries": 3,
         "orcid_unique_dois": 2, "openalex_work_records": 5,
         "openalex_unique_dois": 3, "shared_doi_count": 2,
         "shared_title_count": 2, "similar_name_competitors": 0},
        {"k": 5, "status": "ok", "orcid_work_entries": 0,
         "orcid_unique_dois": 0, "openalex_work_records": 0,
         "openalex_unique_dois": 0, "shared_doi_count": 0,
         "shared_title_count": 0, "similar_name_competitors": 0},
        {"k": 5, "status": "fetch_error", "orcid_work_entries": 1,
         "orcid_unique_dois": 1, "openalex_work_records": None,
         "openalex_unique_dois": None, "shared_doi_count": None,
         "shared_title_count": None, "similar_name_competitors": None},
    ]
    result = metrics.summarize(rows)["5"]
    assert result["sampled_pairs"] == 3
    assert result["successful_fetches"] == 2
    assert result["failed_fetches"] == 1
    assert result["pairs_with_orcid_works"] == 2
    assert result["doi_usable_pairs"] == 1
    assert result["at_least_one_shared_doi"] == 1
    assert result["at_least_one_pct_successful"] == 50.0
    assert result["at_least_one_pct_usable"] == 100.0
    assert result["pairs_without_openalex_works"] == 1
    assert result["pairs_without_openalex_dois"] == 1
    assert result["zero_shared_doi_among_usable"] == 0


def test_doi_index_includes_coauthors_and_collapses_duplicate_profiles(tmp_path):
    a, b = "0000-0002-9322-3515", "0000-0001-7703-9315"
    work = {"title": "Shared paper", "doi": "10.1234/shared"}
    path = write_json(
        tmp_path / "oc.json", [profile(a, works=[work]), profile(a, works=[work]),
                               profile(b, works=[work])],
    )
    owners = data.build_doi_index(path, {"10.1234/shared"})
    assert owners == {"10.1234/shared": {a, b}}


def test_name_similarity_handles_reordered_names_without_using_identifiers():
    assert normalization.name_similarity(("Yoshua Bengio",), ("Bengio, Yoshua",)) == 1.0
    assert normalization.name_similarity(("Alice Smith",), ("Bob Jones",)) < 0.8


def test_title_evidence_is_independent_and_doi_agreement_uses_the_same_publication(tmp_path):
    oid = "0000-0002-9322-3515"
    path = write_json(tmp_path / "titles.json", [profile(oid, works=[
        {"doi": "10.1234/a", "title": "Alpha!"},
        {"doi": "10.1234/a", "title": "Alpha"},
        {"doi": "10.1234/b", "title": "Beta"},
        {"doi": "10.1234/c", "title": None},
        {"doi": "10.1234/d", "title": "Delta"},
        {"doi": "10.1234/e", "title": "!!!"},
        {"doi": None, "title": "Title only"},
    ])])
    stored = data.load_selected_profiles(path, {oid})[oid]
    works = [
        {"doi": "10.1234/a", "title": "ALPHA"},
        {"doi": "https://doi.org/10.1234/A", "title": "Alpha."},
        {"doi": "10.1234/b", "title": "Alpha"},  # Overlap elsewhere is not DOI agreement.
        {"doi": "10.1234/c", "title": "Gamma"},
        {"doi": "10.1234/d", "title": " "},
        {"doi": "10.1234/e", "title": None},
        {"doi": None, "title": "Title only!"},
        {"doi": None, "title": "???"},
    ]
    result = metrics.compare_works(works, stored, 50)
    assert result["shared_doi_count"] == 5
    assert result["shared_title_count"] == 2
    assert result["title_matches_without_shared_doi"] == 1
    assert result["openalex_valid_title_entries"] == 5
    assert result["openalex_missing_title_entries"] == 3
    assert result["openalex_blank_title_entries"] == 2
    assert result["openalex_duplicate_title_entries"] == 2
    assert result["orcid_missing_title_entries"] == 2
    assert result["orcid_blank_title_entries"] == 1
    assert result["orcid_duplicate_title_entries"] == 1
    assert result["doi_title_comparable_count"] == 2
    assert result["doi_title_agree_count"] == 1
    assert result["doi_title_disagree_count"] == 1
    assert result["doi_title_missing_openalex_count"] == 1
    assert result["doi_title_missing_orcid_count"] == 1
    assert result["doi_title_missing_both_count"] == 1
    # The prefix is selected before title filtering, with no backfill.
    assert metrics.compare_works(works, stored, 6)["shared_title_count"] == 1


def test_title_summary_separates_coverage_contingency_and_name_evidence(tmp_path):
    oid = "0000-0002-9322-3515"
    path = write_json(tmp_path / "titles.json", [profile(oid, works=[
        {"doi": "10.1234/a", "title": "Alpha"},
    ])])
    stored = data.load_selected_profiles(path, {oid})[oid]
    empty_path = write_json(tmp_path / "empty.json", [profile(oid)])
    empty = data.load_selected_profiles(empty_path, {oid})[oid]
    cases = [
        ([{"doi": "10.1234/a", "title": "Alpha"}], stored, True),
        ([{"doi": "10.1234/a", "title": "Different"}], stored, True),
        ([{"doi": None, "title": "Alpha"}], stored, False),
        ([{"doi": None, "title": None}], stored, True),
        ([], empty, False),
    ]
    rows = [{**metrics.compare_works(works, p, 5), "k": 5, "status": "ok",
             "orcid_work_entries": p.work_entries, "orcid_unique_dois": len(p.dois),
             "similar_name_competitors": 0, "reference_name_pass": name_pass}
            for works, p, name_pass in cases]
    result = metrics.summarize(rows)["5"]
    assert result["title_usable_pairs"] == 3
    assert result["pairs_with_exact_title_overlap"] == 2
    assert result["title_at_least_one_pct_successful"] == 40.0
    assert result["title_at_least_one_pct_usable"] == 66.67
    assert result["pairs_with_both_doi_and_title_overlap"] == 1
    assert result["pairs_with_doi_only_overlap"] == 1
    assert result["pairs_with_title_only_overlap"] == 1
    assert result["pairs_with_neither_overlap"] == 2
    assert result["doi_overlap_pairs_with_title_overlap_pct"] == 50.0
    assert result["pairs_with_name_and_title_overlap"] == 1
    assert result["pairs_without_orcid_works"] == 1
    assert result["orcid_has_titles_openalex_does_not"] == 1
    assert result["doi_title_agreement_pct_comparable"] == 50.0
    assert result["openalex_title_fill_pct"] == 75.0

    failed = {"k": 5, "status": "fetch_error", "orcid_work_entries": 0,
              "orcid_unique_dois": 0, "shared_doi_count": None, "shared_title_count": None}
    partial = metrics.summarize([*rows, failed])["5"]
    assert partial["successful_pairs_without_orcid_works"] == 1
    assert partial["title_at_least_one_pct_successful"] == 40.0


def test_empty_title_comparison_reports_undefined_rates_not_perfect_agreement(tmp_path):
    oid = "0000-0002-9322-3515"
    path = write_json(tmp_path / "empty.json", [profile(oid)])
    stored = data.load_selected_profiles(path, {oid})[oid]
    row = {**metrics.compare_works([], stored, 5), "k": 5, "status": "ok",
           "orcid_work_entries": 0, "orcid_unique_dois": 0, "similar_name_competitors": 0}
    result = metrics.summarize([row])["5"]
    assert result["title_at_least_one_pct_usable"] is None
    assert result["doi_title_agreement_pct_comparable"] is None
    assert result["openalex_title_fill_pct"] is None


def test_doi_title_agreement_accepts_any_duplicate_variant_without_inflation(tmp_path):
    oid = "0000-0002-9322-3515"
    path = write_json(tmp_path / "variants.json", [profile(oid, works=[
        {"doi": "10.1234/a", "title": "Early draft"},
        {"doi": "10.1234/a", "title": "Final title"},
    ])])
    stored = data.load_selected_profiles(path, {oid})[oid]
    result = metrics.compare_works([
        {"doi": "10.1234/a", "title": "FINAL TITLE!"},
        {"doi": "10.1234/a", "title": "Different variant"},
    ], stored, 5)
    assert result["doi_title_agree_count"] == 1
    assert result["doi_title_disagree_count"] == 0
    assert result["doi_title_comparable_count"] == 1
