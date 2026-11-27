"""Schema translation stages (DBLP, OpenAlex, recent OpenAlex works, and ORCID -> integrated schema)."""

import dagster as dg

from wdi.core.schema import read
from wdi.pipeline.assets.helpers import RECENT_UNIFIED_SCHEMA, TRANSLATION, unified_metrics
from wdi.pipeline.stages import Stage, StageRun
from wdi.translation import dblp, openalex, orcid, recent_works


def dblp_unified(run: StageRun) -> dict:
    run.input("dblp_dump", "dblp.dtd")  # read next to the dump
    c = run.config
    profile = dblp.convert(
        run.input("dblp_dump", "dblp.xml.gz"),
        c["min_ai_papers"],
        name="dblp",
        out_dir=run.out_dir,
        venues=list(c["ai_venues"]),
        journals={cat: list(js) for cat, js in c["ai_journals"].items()},
    )
    return unified_metrics(profile)


def openalex_unified(run: StageRun) -> dict:
    c = run.config
    works = None
    if wv := run.version("openalex_works"):
        export = run.version("openalex_export")
        fetched_for = wv.inputs.get(export.asset)
        if fetched_for != export.id:
            raise dg.Failure(
                f"The works {wv.id} were fetched for the export {fetched_for}, not for {export.id}. "
                f"Refresh openalex_works for this export (and promote it) first."
            )
        works = run.input("openalex_works", "works.jsonl")
    profile = openalex.convert(
        run.input("openalex_export", "authors.json"),
        c["min_ai_share"],
        name="openalex",
        out_dir=run.out_dir,
        subfields=c["ai_subfields"],
        works=works,
    )
    return unified_metrics(profile)


def openalex_recent_unified(run: StageRun) -> dict:
    export, works = run.version("openalex_export"), run.version("openalex_recent_works")
    if works.inputs.get(export.asset) != export.id:
        raise dg.Failure("Recent works and author export are different versions; register/sample matching versions first.")
    profile = recent_works.translate(
        run.input("openalex_export", "authors.json"),
        run.input("openalex_recent_works", "works.jsonl"),
        run.input("openalex_recent_works", "manifest.json"),
        run.out_dir,
        scope="sample" if run.env == "dev" else "collection",
    )
    preview = []
    for record in read(run.output("openalex_recent.jsonl")):
        preview.append({**record, "works": record["works"][:3], "recent_work_count": len(record["works"])})
        if len(preview) == 3:
            break
    return {
        **unified_metrics(profile),
        "authors_without_recent_works": profile["authors_without_recent_works"],
        "record_preview": preview,
    }


def orcid_unified(run: StageRun) -> dict:
    profile = orcid.convert(run.input("orcid_export", "orcid.json"), name="orcid", out_dir=run.out_dir)
    return unified_metrics(profile)


TRANSLATION_STAGES = [
    Stage(
        "dblp_unified",
        dblp_unified,
        inputs=["dblp_dump"],
        group=TRANSLATION,
        outputs={
            "dblp.jsonl": "unified/dblp.jsonl",
            "dblp_profile.json": "unified/dblp_profile.json",
            "schema.json": "unified/schema.json",
        },
        entrypoints=["wdi.translation.dblp"],
        config="dblp",
        records=("dblp.jsonl", "source_id"),
        description="AI researchers of DBLP in the integrated schema: persons with at least min_ai_papers "
        "papers at the AI venues and journals, with all their works.",
    ),
    Stage(
        "openalex_unified",
        openalex_unified,
        inputs=["openalex_export", "openalex_works"],
        optional=["openalex_works"],
        group=TRANSLATION,
        outputs={
            "openalex.jsonl": "unified/openalex.jsonl",
            "openalex_profile.json": "unified/openalex_profile.json",
        },
        entrypoints=["wdi.translation.openalex"],
        config="openalex",
        records=("openalex.jsonl", "source_id"),
        description="The OpenAlex export in the integrated schema, filtered by the share of AI topics; works "
        "from openalex_works (null while it has no official version).",
    ),
    Stage(
        "orcid_unified",
        orcid_unified,
        inputs=["orcid_export"],
        skip_without=["orcid_export"],
        group=TRANSLATION,
        outputs={
            "orcid.jsonl": "unified/orcid.jsonl",
            "orcid_profile.json": "unified/orcid_profile.json",
        },
        entrypoints=["wdi.translation.orcid"],
        records=("orcid.jsonl", "source_id"),
        description="The ORCID researcher export in the integrated schema.",
    ),
    Stage(
        "openalex_recent_unified",
        openalex_recent_unified,
        inputs=["openalex_export", "openalex_recent_works"],
        skip_without=["openalex_recent_works"],
        outputs={
            "openalex_recent.jsonl": "unified/openalex_recent.jsonl",
            "openalex_recent_profile.json": "unified/openalex_recent_profile.json",
            "schema.json": "unified/openalex_recent_schema.json",
        },
        entrypoints=["wdi.translation.recent_works"],
        records=("openalex_recent.jsonl", "source_id"),
        group=TRANSLATION,
        metadata={"dagster/column_schema": RECENT_UNIFIED_SCHEMA},
        description="The same original author export in the integrated schema with the separate 10-year/50-work "
        "collection. Lifetime paper_count/years/impact stay from the author export; works are a "
        "restricted subset. Separate paths; the existing OpenAlex/overlap assets are unchanged.",
    ),
]
