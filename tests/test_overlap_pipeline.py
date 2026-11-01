import csv
import json
import runpy
from datetime import date
from pathlib import Path

import pytest

from overlap_analysis import cli
from overlap_analysis.client import AuthenticationError, CollectionError, FetchResult


def inputs(tmp_path):
    first, second = "0000-0002-9322-3515", "0000-0001-7703-9315"
    oa = tmp_path / "oa.json"
    oc = tmp_path / "oc.json"
    oa.write_text(json.dumps([
        {"id": "https://openalex.org/A1", "display_name": "Alex Smith", "orcid": first},
        {"id": "https://openalex.org/A2", "display_name": "No Works", "orcid": second},
    ]), encoding="utf-8")
    oc.write_text(json.dumps([
        {"orcid": first, "name": "Alex Smith", "works": [
            {"title": "The shared paper", "doi": "https://doi.org/10.1234/shared"}]},
        {"orcid": second, "name": "No Works", "works": []},
        {"orcid": "0000-0002-5867-8231", "name": "Alex J Smith", "works": [
            {"title": "The shared paper", "doi": "10.1234/shared"}]},
    ]), encoding="utf-8")
    return oa, oc


class PilotClient:
    def fetch(self, author_id):
        works = [{
            "id": f"https://openalex.org/W{author_id[1:]}",
            "title": "The shared paper", "doi": "10.1234/shared", "type": "article",
            "publication_year": 2026, "publication_date": "2026-10-01",
        }]
        return FetchResult(works, False, 1, "2026-10-25T00:00:00+00:00")


def options(tmp_path):
    oa, oc = inputs(tmp_path)
    return cli.Options(
        openalex_path=oa, orcid_path=oc, output_dir=tmp_path / "out",
        cache_dir=tmp_path / "cache", env_file=tmp_path / ".env",
        sample_size=2, seed=42, as_of=date(2026, 10, 25), limits=(5, 10, 20),
    )


def test_pipeline_writes_reproducible_evidence_and_detects_shared_paper_ambiguity(tmp_path):
    config = options(tmp_path)
    result = cli.run_experiment(config, api=PilotClient())
    assert result["complete"] is True
    assert result["metrics"]["20"]["at_least_one_shared_doi"] == 1
    assert result["metrics"]["20"]["pairs_without_orcid_works"] == 1
    assert result["metrics"]["20"]["pairs_with_similar_name_competitors"] == 1
    assert result["population"]["eligible_unique_pairs"] == 2
    assert (config.output_dir / "report.md").is_file()
    with (config.output_dir / "per_author.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 6  # Two authors, three k values; no repeated DOI inflation.
    with (config.output_dir / "candidate_pairs.csv").open() as stream:
        candidates = list(csv.DictReader(stream))
    assert any(row["candidate_name"] == "Alex J Smith" and row["same_orcid"] == "False"
               for row in candidates)
    manifest = json.loads((config.output_dir / "manifest.json").read_text())
    assert manifest["seed"] == 42
    assert len(manifest["inputs"]["openalex"]["sha256"]) == 64
    assert manifest["as_of"] == "2026-10-25"
    assert len(manifest["sample"]) == 2


def test_individual_fetch_failure_produces_partial_results_without_counting_zero_overlap(tmp_path):
    class FailingClient(PilotClient):
        def fetch(self, author_id):
            if author_id == "A1":
                raise CollectionError("Network request failed")
            return super().fetch(author_id)

    config = options(tmp_path)
    result = cli.run_experiment(config, api=FailingClient())
    assert result["complete"] is False
    assert result["metrics"]["20"]["failed_fetches"] == 1
    assert result["metrics"]["20"]["zero_shared_doi"] == 1
    assert result["metrics"]["20"]["successful_fetches"] == 1
    with (config.output_dir / "per_author.csv").open() as stream:
        failed = [r for r in csv.DictReader(stream) if r["status"] == "fetch_error"]
    assert all(row["shared_doi_count"] == "" for row in failed)
    assert (config.output_dir / "summary.json").exists()


def test_authentication_failure_stops_collection_and_saves_unattempted_pairs(tmp_path):
    class Unauthorized:
        calls = 0

        def fetch(self, author_id):
            self.calls += 1
            raise AuthenticationError("OpenAlex authentication failed")

    api = Unauthorized()
    config = options(tmp_path)
    result = cli.run_experiment(config, api=api)
    assert not result["complete"]
    assert api.calls == 1
    assert result["metrics"]["20"]["failed_fetches"] == 1
    assert result["metrics"]["20"]["not_attempted_pairs"] == 1
    assert result["metrics"]["20"]["zero_shared_doi"] == 0


def test_cli_can_be_run_from_another_directory_and_rejects_invalid_limits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--limits", "0"]) == 2


def test_installed_cli_resolves_default_paths_from_the_working_directory(tmp_path, monkeypatch):
    captured = []

    def inspect_options(config):
        captured.append(config)
        return {"complete": True}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_experiment", inspect_options)
    assert cli.main([]) == 0
    config = captured[0]
    assert config.openalex_path == tmp_path / "datasets/high_profile_ai_authors.json"
    assert config.orcid_path == tmp_path / "datasets/orcid_ai_researchers_dataset.json"
    assert config.env_file == tmp_path / ".env"
    assert config.cache_dir == tmp_path / "cache/openalex"
    assert config.output_dir == tmp_path / "outputs/orcid_openalex_overlap_10y_50"
    assert config.years == 10
    assert config.limits == (5, 10, 20, 50)


def test_launcher_keeps_its_checkout_as_the_workspace_from_another_directory(tmp_path, monkeypatch):
    launcher = Path(__file__).resolve().parents[1] / "run.py"
    captured = []

    def inspect_main(argv=None, *, project_dir=None):
        captured.append(project_dir)
        return 0

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "main", inspect_main)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(launcher), run_name="__main__")
    assert stopped.value.code == 0
    assert captured == [launcher.parent]


def test_explicit_dataset_paths_override_the_workspace_defaults(tmp_path, monkeypatch):
    captured = []

    def inspect_options(config):
        captured.append(config)
        return {"complete": True}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_experiment", inspect_options)
    assert cli.main(["--openalex", "shared/authors.json", "--orcid", "shared/orcid.json",
                     "--env-file", "private/credentials.env"]) == 0
    config = captured[0]
    assert config.openalex_path == Path("shared/authors.json")
    assert config.orcid_path == Path("shared/orcid.json")
    assert config.env_file == Path("private/credentials.env")


def test_launcher_workspace_overrides_the_callers_working_directory(tmp_path, monkeypatch):
    captured = []

    def inspect_options(config):
        captured.append(config)
        return {"complete": True}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_experiment", inspect_options)
    checkout = tmp_path / "another-checkout"
    assert cli.main([], project_dir=checkout) == 0
    assert captured[0].env_file == checkout / ".env"
    assert captured[0].openalex_path == checkout / "datasets/high_profile_ai_authors.json"
