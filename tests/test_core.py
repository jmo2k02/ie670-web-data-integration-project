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
