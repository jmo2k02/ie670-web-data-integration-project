"""The datasets of this project. To add one, see docs/adding-a-stage.md.

Every dataset belongs to one step of the integration process; the lineage in the UI draws each step as a box.
"""

# the steps, in pipeline order (Dagster group names allow only letters, digits and _)
COLLECTION = "1_data_collection_and_profiling"
TRANSLATION = "2_integrated_schema_and_data_translation"
IDENTITY_RESOLUTION = "3_identity_resolution"
FUSION = "4_data_fusion"
REPORTS = "5_reports"

import shutil
import time
import urllib.request
from pathlib import Path

from wdi import dblp, openalex, overlap
from wdi.pipeline.stages import Source, Stage, StageRun

# --- sources ---------------------------------------------------------------------------------------


def download_dblp(folder: Path) -> dict:
    """Download dblp.xml.gz and dblp.dtd from dblp.org; returns the origin."""
    origin = {}
    for url in (dblp.DTD_URL, dblp.DUMP_URL):
        target = folder / url.rsplit("/", 1)[-1]
        with urllib.request.urlopen(urllib.request.Request(url, headers=dblp.UA), timeout=120) as r, \
                open(target, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
            origin[target.name] = {"url": url, "last_modified": r.headers.get("Last-Modified")}
    return {"fetched_from": "dblp.org", "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "files": origin}


SOURCES = [
    Source("dblp_dump", {"dblp.xml.gz": "dblp/dblp.xml.gz", "dblp.dtd": "dblp/dblp.dtd"},
           "The full DBLP XML dump (CC0), https://dblp.org/xml/.", refresh=download_dblp, group=COLLECTION),
    Source("openalex_export", {"authors.json": "openalex/authors.json"},
           "An OpenAlex author export made by a team member (JSON array; the broken JSON of some exports is "
           "repaired while reading). Register a new export with the register_dataset job.", group=COLLECTION),
]

# --- stages ----------------------------------------------------------------------------------------


def unified_metrics(profile: dict) -> dict:
    m = {"records": profile["records"], "works_total": profile["works_total"],
         "schema_problems": sum(profile["schema_problems"].values())}
    m.update({f"fill_rate.{a}": v for a, v in profile["fill_rate_percent"].items()})
    return m


def dblp_unified(run: StageRun) -> dict:
    run.input("dblp_dump", "dblp.dtd")  # read next to the dump
    c = run.config
    profile = dblp.convert(run.input("dblp_dump", "dblp.xml.gz"), c["min_ai_papers"], name="dblp",
                           out_dir=run.out_dir, venues=list(c["ai_venues"]),
                           journals={cat: list(js) for cat, js in c["ai_journals"].items()})
    return unified_metrics(profile)


def openalex_unified(run: StageRun) -> dict:
    c = run.config
    profile = openalex.convert(run.input("openalex_export", "authors.json"), c["min_ai_share"], name="openalex",
                               out_dir=run.out_dir, subfields=c["ai_subfields"])
    return unified_metrics(profile)


def overlap_stage(run: StageRun) -> dict:
    left = run.input("dblp_unified", "dblp.jsonl")
    right = run.input("openalex_unified", "openalex.jsonl")
    c = run.config
    res, out = overlap.write(left, right, run.out_dir, affiliation_stopwords=c["affiliation_stopwords"],
                             sample_size=c["sample_size"], seed=c["seed"])
    out.rename(run.output("overlap.json"))
    nm = res["name_matching"]
    return {"confirmed_by_orcid": res["confirmed_by_orcid"], "name_matches": nm["matches"],
            "name_match_precision": nm["precision"], "estimated_overlap": res["estimated_overlap"],
            **{f"orcid_check.{k}": v for k, v in nm["orcid_check"].items()}}


STAGES = [
    Stage("dblp_unified", dblp_unified, inputs=["dblp_dump"], group=TRANSLATION,
          outputs={"dblp.jsonl": "unified/dblp.jsonl", "dblp_profile.json": "unified/dblp_profile.json",
                   "schema.json": "unified/schema.json"},
          code=["dblp.py", "schema.py"], config="dblp", records=("dblp.jsonl", "source_id"),
          description="AI researchers of DBLP in the integrated schema: persons with at least min_ai_papers "
                      "papers at the AI venues and journals, with all their works."),
    Stage("openalex_unified", openalex_unified, inputs=["openalex_export"], group=TRANSLATION,
          outputs={"openalex.jsonl": "unified/openalex.jsonl", "openalex_profile.json": "unified/openalex_profile.json"},
          code=["openalex.py", "schema.py"], config="openalex", records=("openalex.jsonl", "source_id"),
          description="The OpenAlex export in the integrated schema, filtered by the share of AI topics."),
    Stage("overlap", overlap_stage, inputs=["dblp_unified", "openalex_unified"],
          outputs={"overlap.json": "overlap/dblp__openalex.json"}, code=["overlap.py"], config="overlap",
          group=REPORTS,
          description="Overlap of DBLP and OpenAlex, to check that the data sets meet the project requirements: "
                      "confirmed by ORCID iD, and by name matching checked against the iDs (precision, "
                      "estimated overlap)."),
]
