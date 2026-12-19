"""Dev-lineage sample stages: coordinated samples of official prod datasets."""

import json
import shutil

import dagster as dg

from wdi.pipeline.assets.helpers import COLLECTION, RECENT_WORKS_SCHEMA
from wdi.pipeline.stages import Stage, StageRun
from wdi.sources import sample
from wdi.translation import recent_works


def sample_dblp_dump(run: StageRun) -> dict:
    c = run.config
    persons = sample.dblp_persons(run.input("prod/dblp_unified", "dblp.jsonl"), c["dblp_persons"], c["seed"])
    shutil.copy(run.input("prod/dblp_dump", "dblp.dtd"), run.output("dblp.dtd"))
    m = sample.cut_dblp(
        run.input("prod/dblp_dump", "dblp.xml.gz"), {p["dblp_id"] for p in persons}, run.output("dblp.xml.gz")
    )
    run.output("persons.json").write_text(json.dumps(persons, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {
        **m,
        "persons_with_orcid": sum(bool(p["orcid"]) for p in persons),
        "size_mb": round(run.output("dblp.xml.gz").stat().st_size / 1e6, 1),
    }


def sample_openalex_export(run: StageRun) -> dict:
    c = run.config
    persons = json.loads(run.input("dblp_dump", "persons.json").read_text(encoding="utf-8"))
    return sample.openalex_authors(
        run.input("prod/openalex_export", "authors.json"),
        {p["orcid"] for p in persons if p["orcid"]},
        c["openalex_random_authors"],
        c["seed"],
        run.output("authors.json"),
    )


def sample_openalex_works(run: StageRun) -> dict:
    export, works = run.version("openalex_export"), run.version("prod/openalex_works")
    sampled_from = export.inputs["prod/openalex_export"]
    if works.inputs.get("prod/openalex_export") != sampled_from:
        raise dg.Failure(
            f"The official {works.id} was fetched for {works.inputs.get('prod/openalex_export')}, but "
            f"{export.id} is a sample of {sampled_from}. Promote matching versions first."
        )
    return sample.works(
        run.input("prod/openalex_works", "works.jsonl"),
        sample.author_ids(run.input("openalex_export", "authors.json")),
        run.output("works.jsonl"),
    )


def sample_openalex_recent_works(run: StageRun) -> dict:
    export, works, original = (
        run.version(name) for name in ("openalex_export", "prod/openalex_recent_works", "prod/openalex_export")
    )
    if works.inputs.get(original.asset) != original.id or export.inputs.get(original.asset) != original.id:
        raise dg.Failure("Recent works and development authors must refer to the same official prod author export.")
    return recent_works.sample_bundle(
        run.input("prod/openalex_export", "authors.json"),
        run.input("prod/openalex_recent_works", "works.jsonl"),
        run.input("prod/openalex_recent_works", "manifest.json"),
        run.input("openalex_export", "authors.json"),
        run.out_dir,
    )


SAMPLES = [
    Stage(
        "dblp_dump",
        sample_dblp_dump,
        inputs=["prod/dblp_unified", "prod/dblp_dump"],
        group=COLLECTION,
        outputs={
            "dblp.xml.gz": "dblp/dblp.xml.gz",
            "dblp.dtd": "dblp/dblp.dtd",
            "persons.json": "dblp/sample_persons.json",
        },
        entrypoints=["wdi.sources.sample"],
        config="dev_sample",
        description="Sample of the DBLP dump: dblp_persons random persons of prod/dblp_unified, with their "
        "person records and all their publications, cut byte for byte out of prod/dblp_dump.",
    ),
    Stage(
        "openalex_export",
        sample_openalex_export,
        inputs=["dblp_dump", "prod/openalex_export"],
        group=COLLECTION,
        outputs={"authors.json": "openalex/authors.json"},
        entrypoints=["wdi.sources.sample"],
        config="dev_sample",
        description="Sample of the OpenAlex export: its authors with the ORCID iD of a sampled DBLP person, "
        "plus openalex_random_authors random others.",
    ),
    Stage(
        "openalex_works",
        sample_openalex_works,
        inputs=["openalex_export", "prod/openalex_works"],
        skip_without=["prod/openalex_works"],
        group=COLLECTION,
        outputs={"works.jsonl": "openalex/works.jsonl"},
        entrypoints=["wdi.sources.sample"],
        records=("works.jsonl", "author_id"),
        description="The works of the sampled OpenAlex authors, from prod/openalex_works (no version while "
        "that has none).",
    ),
    Stage(
        "openalex_recent_works",
        sample_openalex_recent_works,
        inputs=["openalex_export", "prod/openalex_export", "prod/openalex_recent_works"],
        skip_without=["prod/openalex_recent_works"],
        group=COLLECTION,
        outputs={
            "works.jsonl": "openalex/recent_works.jsonl",
            "manifest.json": "openalex/recent_works_manifest.json",
        },
        entrypoints=["wdi.translation.recent_works"],
        records=("works.jsonl", "author_id"),
        metadata={"dagster/column_schema": RECENT_WORKS_SCHEMA},
        description="Recent works of the existing development author sample, including empty results. "
        "Checks source versions and preserves the original collection policy in the sample manifest.",
    ),
]
