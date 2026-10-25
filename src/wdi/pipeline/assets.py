"""The datasets of this project. To add one, see docs/adding-a-stage.md.

Every dataset belongs to one step of the integration process; the lineage in the UI draws each step as a box.
"""

# the steps, in pipeline order (Dagster group names allow only letters, digits and _)
COLLECTION = "1_data_collection_and_profiling"
TRANSLATION = "2_integrated_schema_and_data_translation"
IDENTITY_RESOLUTION = "3_identity_resolution"
FUSION = "4_data_fusion"
REPORTS = "5_reports"

import json
import shutil
import time
import urllib.request

import dagster as dg

from wdi import dblp, openalex, openalex_works, overlap
from wdi.pipeline.stages import Source, Stage, StageRun

# --- sources ---------------------------------------------------------------------------------------


def download_dblp(run: StageRun) -> dict:
    """Download dblp.xml.gz and dblp.dtd from dblp.org; returns the origin."""
    origin = {}
    for url in (dblp.DTD_URL, dblp.DUMP_URL):
        target = run.output(url.rsplit("/", 1)[-1])
        with urllib.request.urlopen(urllib.request.Request(url, headers=dblp.UA), timeout=120) as r, \
                open(target, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
            origin[target.name] = {"url": url, "last_modified": r.headers.get("Last-Modified")}
    return {"fetched_from": "dblp.org", "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "files": origin}


CHUNK = 500  # seed authors per saved part of the works refresh


def fetch_openalex_works(run: StageRun) -> dict:
    """Works of the seed authors from the OpenAlex API, in parts of CHUNK authors that are saved as they finish."""
    c = run.config
    authors = openalex_works.seed(run.input("openalex_export", "authors.json"), c["seed_min_ai_share"],
                                  c["seed_ai_subfields"], c["max_authors"])
    ids = list(authors)
    client = openalex_works.client_from_env(c)
    parts, resumed, t0 = [], 0, time.time()
    for i in range(0, len(ids), CHUNK):
        name = f"part-{i // CHUNK:05d}.jsonl"
        part = run.saved(name)
        if part:
            resumed += 1
        else:
            part = run.out_dir / ".parts" / name
            part.parent.mkdir(parents=True, exist_ok=True)
            with open(part, "w", encoding="utf-8") as f:
                f.writelines(openalex_works.fetch_chunk(client, {a: authors[a] for a in ids[i:i + CHUNK]}, c))
            run.save(name, part)
        parts.append(part)
        if run.log:
            done = min(i + CHUNK, len(ids))
            budget = f", {client.budget_left:,} left today" if getattr(client, "budget_left", None) is not None else ""
            run.log.info(f"{done:,}/{len(ids):,} authors ({client.requests:,} requests{budget}, {time.time() - t0:.0f}s)")
    authors = works = 0
    with open(run.output("works.jsonl"), "w", encoding="utf-8") as out:
        for part in parts:
            for line in open(part, encoding="utf-8"):
                out.write(line)
                authors += 1
                works += len(json.loads(line)["works"])
    url, params = openalex_works.works_request(["<author id>", "<author id>"], c)
    return {"api_query": {"url": url, "params": params}, "requests": client.requests, "parts_resumed": resumed,
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "metrics": {"authors": authors, "works": works,
                        "works_per_author": round(works / authors, 1) if authors else 0}}


SOURCES = [
    Source("dblp_dump", {"dblp.xml.gz": "dblp/dblp.xml.gz", "dblp.dtd": "dblp/dblp.dtd"},
           "The full DBLP XML dump (CC0), https://dblp.org/xml/.", refresh=download_dblp, group=COLLECTION),
    Source("openalex_export", {"authors.json": "openalex/authors.json"},
           "An OpenAlex author export made by a team member (JSON array; the broken JSON of some exports is "
           "repaired while reading). Register a new export with the register_dataset job.", group=COLLECTION),
    Source("openalex_works", {"works.jsonl": "openalex/works.jsonl"},
           "Works of the seed authors (title, DOI, year, venue, co-authors) from the OpenAlex API, one line per "
           "author. The query is works_request() in src/wdi/openalex_works.py.",
           refresh=fetch_openalex_works, inputs=["openalex_export"], code=["openalex_works.py"],
           config="openalex_works", records=("works.jsonl", "author_id"), group=COLLECTION),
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
    works = None
    if "openalex_works" in run.inputs:
        fetched_for = run.inputs["openalex_works"].inputs.get("openalex_export")
        if fetched_for != run.inputs["openalex_export"].id:
            raise dg.Failure(f"The works {run.inputs['openalex_works'].id} were fetched for the export {fetched_for}, "
                             f"not for {run.inputs['openalex_export'].id}. Refresh openalex_works for this export "
                             f"(and promote it) first.")
        works = run.input("openalex_works", "works.jsonl")
    profile = openalex.convert(run.input("openalex_export", "authors.json"), c["min_ai_share"], name="openalex",
                               out_dir=run.out_dir, subfields=c["ai_subfields"], works=works)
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
    Stage("openalex_unified", openalex_unified, inputs=["openalex_export", "openalex_works"],
          optional=["openalex_works"], group=TRANSLATION,
          outputs={"openalex.jsonl": "unified/openalex.jsonl", "openalex_profile.json": "unified/openalex_profile.json"},
          code=["openalex.py", "schema.py"], config="openalex", records=("openalex.jsonl", "source_id"),
          description="The OpenAlex export in the integrated schema, filtered by the share of AI topics; works "
                      "from openalex_works (null while it has no official version)."),
    Stage("overlap", overlap_stage, inputs=["dblp_unified", "openalex_unified"],
          outputs={"overlap.json": "overlap/dblp__openalex.json"}, code=["overlap.py"], config="overlap",
          group=REPORTS,
          description="Overlap of DBLP and OpenAlex, to check that the data sets meet the project requirements: "
                      "confirmed by ORCID iD, and by name matching checked against the iDs (precision, "
                      "estimated overlap)."),
]
