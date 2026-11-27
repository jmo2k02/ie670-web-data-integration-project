"""Tests for data fusion hygiene, year bounds, and distinct normalizer semantics."""

import json
from pathlib import Path

from wdi.core.schema import bare_orcid, read, record
from wdi.data_fusion import fusion
from wdi.identity_resolution.blocking import checked_orcid, normalize_blocking_title, normalize_orcid
from wdi.sources.orcid_records import extract_orcid_id


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _sample_inputs(tmp_path: Path):
    oa = _write_jsonl(
        tmp_path / "openalex.jsonl",
        [
            record(
                "openalex",
                "A1",
                name="Ada Lovelace",
                orcid="0000-0002-1825-0097",
                current_affiliation="University of London",
                country="GB",
                paper_count=2,
                first_publication_year=2018,
                last_publication_year=2028,
                works=[
                    {"title": "Engines & Numbers", "doi": "10.1/a", "year": 2020, "venue": "NeurIPS"},
                    {"title": "Future Speculation", "doi": "10.1/b", "year": 2028, "venue": "FutureConf"},
                ],
            )
        ],
    )
    dblp = _write_jsonl(
        tmp_path / "dblp.jsonl",
        [
            record(
                "dblp",
                "12/345",
                name="Ada Lovelace",
                orcid="0000-0002-1825-0097",
                current_affiliation="University of London",
                paper_count=2,
                first_publication_year=2019,
                last_publication_year=2028,
                works=[
                    {"title": "Engines & Numbers", "doi": "10.1/a", "year": 2020, "venue": "NeurIPS"},
                    {"title": "Future Speculation", "doi": "10.1/b", "year": 2028, "venue": "FutureConf"},
                ],
            )
        ],
    )
    corr = _write_jsonl(
        tmp_path / "correspondences.jsonl",
        [
            {
                "pair_id": "dblp|12/345|A1",
                "openalex_id": "A1",
                "source": "dblp",
                "source_id": "12/345",
                "score": 0.99,
                "matcher": "rule/all",
            }
        ],
    )
    return oa, dblp, corr


def test_fusion_debug_is_opt_in_and_never_writes_to_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    oa, dblp, corr = _sample_inputs(tmp_path)

    out_default = tmp_path / "out_default"
    metrics = fusion.run(oa, dblp, None, corr, out_default)
    assert metrics["authors"] == 1
    assert (out_default / fusion.FUSED_AUTHORS).exists()
    assert not (cwd / fusion.DEBUG_FILE).exists()
    assert not (out_default / fusion.DEBUG_FILE).exists()

    out_debug = tmp_path / "out_debug"
    fusion.run(oa, dblp, None, corr, out_debug, debug=True)
    assert not (cwd / fusion.DEBUG_FILE).exists()
    assert (out_debug / fusion.DEBUG_FILE).exists()


def test_fusion_respects_explicit_last_valid_year(tmp_path):
    oa, dblp, corr = _sample_inputs(tmp_path)

    out_2027 = tmp_path / "out_2027"
    fusion.run(oa, dblp, None, corr, out_2027, last_valid_year=2027)
    row_2027 = next(read(out_2027 / fusion.FUSED_AUTHORS))
    assert row_2027["last_publication_year"] == 2020  # 2028 filtered out

    out_2028 = tmp_path / "out_2028"
    fusion.run(oa, dblp, None, corr, out_2028, last_valid_year=2028)
    row_2028 = next(read(out_2028 / fusion.FUSED_AUTHORS))
    assert row_2028["last_publication_year"] == 2028  # 2028 accepted


def test_distinct_title_and_orcid_normalizers_preserve_exact_semantics():
    # Title normalizers intentionally differ on HTML entities and non-ASCII letters
    title = "Über &amp; Beyond: Caf\u00e9"
    assert fusion.normalize_fusion_title(title) == "u ber amp beyond cafe"
    assert normalize_blocking_title(title) == "über beyond café"

    # ORCID normalizers intentionally differ on placeholders, case, host, and checksum
    placeholder = "0000-0000-0000-0000"
    assert bare_orcid(placeholder) is None
    assert extract_orcid_id(placeholder) == placeholder
    assert checked_orcid(placeholder) is None

    bad_checksum = "0000-0002-1825-0098"
    assert bare_orcid(bad_checksum) == bad_checksum
    assert extract_orcid_id(bad_checksum) == bad_checksum
    assert normalize_orcid(bad_checksum) == bad_checksum
    assert checked_orcid(bad_checksum) is None

    other_host = "https://example.org/0000-0002-1825-0097"
    assert bare_orcid(other_host) == "0000-0002-1825-0097"
    assert extract_orcid_id(other_host) == "0000-0002-1825-0097"
    assert normalize_orcid(other_host) is None
    assert checked_orcid(other_host) is None

    lower_x = "0000-0002-1694-233x"
    assert bare_orcid(lower_x) is None
    assert extract_orcid_id(lower_x) == "0000-0002-1694-233X"
    assert normalize_orcid(lower_x) == "0000-0002-1694-233X"
    assert checked_orcid(lower_x) == "0000-0002-1694-233X"
