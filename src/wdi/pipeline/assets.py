"""The datasets of this project. To add one, see docs/adding-a-stage.md.

Every dataset belongs to one step of the integration process; the lineage in the UI draws each step as a box.
The stages run in two environments (DATASETS): prod/ on the sources below, dev/ on SAMPLES of them.
"""

# the steps, in pipeline order (Dagster group names allow only letters, digits and _)
COLLECTION = "1_data_collection_and_profiling"
TRANSLATION = "2_integrated_schema_and_data_translation"
IDENTITY_RESOLUTION = "3_identity_resolution"
FUSION = "4_data_fusion"
REPORTS = "5_reports"

import gzip
import json
import shutil
import time
import urllib.request

import dagster as dg

from wdi import dblp, matching, openalex, openalex_works, overlap, recent_works, sample, orcid
from wdi.identity_resolution import blocking
from wdi.pipeline.stages import Source, Stage, StageRun, in_env

RECENT_WORKS_SCHEMA = dg.TableSchema(columns=[
    dg.TableColumn('author_id', 'string', description='Short OpenAlex author ID; joins to the original export'),
    dg.TableColumn('works', 'array<object>', description='At most 50 works in the saved 10-year window; [] means successfully collected with none. Coauthors unknown.'),
])
RECENT_UNIFIED_SCHEMA = dg.TableSchema(columns=[
    dg.TableColumn(name, kind, description=description) for name, kind, description in [
        ('source', 'string', 'Constant: openalex'),
        ('source_id', 'string', 'Short original author id'),
        ('name', 'string', 'display_name; collapsed whitespace'),
        ('name_variants', 'array<string>', 'display_name_alternatives; normalized by the existing converter'),
        ('orcid', 'string|null', 'orcid; bare identifier'),
        ('current_affiliation', 'string|null', 'First last_known_institutions[].display_name'),
        ('country', 'string|null', 'First institution country_code, uppercase'),
        ('homepage', 'string|null', 'Unknown in this source'),
        ('paper_count', 'integer|null', 'works_count (lifetime; not the recent-list length)'),
        ('first_publication_year', 'integer|null', 'Minimum nonzero counts_by_year year; lifetime'),
        ('last_publication_year', 'integer|null', 'Maximum nonzero counts_by_year year; lifetime'),
        ('citation_count', 'integer|null', 'cited_by_count; lifetime'),
        ('h_index', 'integer|null', 'summary_stats.h_index; lifetime'),
        ('works', 'array<{title,doi,year,venue}>', 'Recent works joined by author_id; publication_year → year and primary_location.source.display_name → venue'),
    ]
])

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
    """Works of the seed authors from the OpenAlex API, in parts of CHUNK authors that are saved as they finish.
    The detail file (the API objects, ~0.3 MB per request gzipped) is too big for the disk: its parts are
    deleted once saved and joined in the bucket at the end."""
    c = run.config
    authors = openalex_works.seed(run.input("openalex_export", "authors.json"), c["seed_min_ai_share"],
                                  c["seed_ai_subfields"], c["max_authors"])
    ids = list(authors)
    client = openalex_works.client_from_env(c)
    parts, raws, resumed, t0 = [], [], 0, time.time()
    for i in range(0, len(ids), CHUNK):
        name, raw_name = f"part-{i // CHUNK:05d}.jsonl", f"detail-{i // CHUNK:05d}.jsonl.gz"
        part = run.saved(name)  # saved after its detail part, so that one exists
        if part:
            resumed += 1
        else:
            part, raw = run.out_dir / ".parts" / name, run.out_dir / ".parts" / raw_name
            part.parent.mkdir(parents=True, exist_ok=True)
            with open(part, "w", encoding="utf-8") as f, gzip.open(raw, "wt", encoding="utf-8", compresslevel=5) as r:
                f.writelines(openalex_works.fetch_chunk(client, {a: authors[a] for a in ids[i:i + CHUNK]}, c, r))
            run.save(raw_name, raw)
            raw.unlink()
            run.save(name, part)
        parts.append(part)
        raws.append(raw_name)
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
    if run.log:
        run.log.info(f"Joining {len(raws)} detail parts in the bucket")
    raw = run.join_saved(raws, "works_detail.jsonl.gz")
    url, params = openalex_works.works_request(["<author id>", "<author id>"], c)
    return {"api_query": {"url": url, "params": params}, "requests": client.requests, "parts_resumed": resumed,
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "remote_files": {"works_detail.jsonl.gz": raw},
            "metrics": {"authors": authors, "works": works, "detail_gb": round(raw["size"] / 1e9, 2),
                        "works_per_author": round(works / authors, 1) if authors else 0}}


SOURCES = [
    Source("dblp_dump", {"dblp.xml.gz": "dblp/dblp.xml.gz", "dblp.dtd": "dblp/dblp.dtd"},
           "The full DBLP XML dump (CC0), https://dblp.org/xml/.", refresh=download_dblp, group=COLLECTION),
    Source("openalex_export", {"authors.json": "openalex/authors.json"},
           "An OpenAlex author export made by a team member (JSON array; the broken JSON of some exports is "
           "repaired while reading). Register a new export with the register_dataset job.", group=COLLECTION),
    Source("openalex_works", {"works.jsonl": "openalex/works.jsonl",
                              "works_detail.jsonl.gz": "openalex/works_detail.jsonl.gz"},
           "Works of the seed authors (title, DOI, year, publication date, venue, co-authors) from the OpenAlex "
           "API, one line per author; works_detail.jsonl.gz: every work as the API returned it (also type, "
           "language, citations, topics, keywords, authorships with institutions), one per line. The query is "
           "works_request() in src/wdi/openalex_works.py.",
           refresh=fetch_openalex_works, inputs=["openalex_export"], code=["openalex_works.py"],
           config="openalex_works", records=("works.jsonl", "author_id"), group=COLLECTION),
    Source("openalex_recent_works", {"works.jsonl": "openalex/recent_works.jsonl",
                                      "manifest.json": "openalex/recent_works_manifest.json"},
           "Separately collected OpenAlex core publications: inclusive last 10 years, newest 50 eligible "
           "works per author. Register an offline export_pipeline.py bundle; no API refresh. Empty works "
           "lists are preserved; coauthors were not collected. The manifest records dates, types and hashes.",
           inputs=["openalex_export"], records=("works.jsonl", "author_id"), group=COLLECTION,
           validate=recent_works.registration_validation,
           metadata={'dagster/column_schema': RECENT_WORKS_SCHEMA}),
    Source("orcid_export", {"orcid.json": "orcid/orcid.json"},
           "An ORCID researcher export made by Lars (JSON array, one object per researcher: name, name_variants, "
           "orcid, current_affiliation, keywords, education, works with title, DOI and year). Register a new "
           "export with the register_dataset job.", group=COLLECTION),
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
    if wv := run.version("openalex_works"):
        export = run.version("openalex_export")
        fetched_for = wv.inputs.get(export.asset)
        if fetched_for != export.id:
            raise dg.Failure(f"The works {wv.id} were fetched for the export {fetched_for}, not for {export.id}. "
                             f"Refresh openalex_works for this export (and promote it) first.")
        works = run.input("openalex_works", "works.jsonl")
    profile = openalex.convert(run.input("openalex_export", "authors.json"), c["min_ai_share"], name="openalex",
                               out_dir=run.out_dir, subfields=c["ai_subfields"], works=works)
    return unified_metrics(profile)


def openalex_recent_unified(run: StageRun) -> dict:
    export, works = run.version('openalex_export'), run.version('openalex_recent_works')
    if works.inputs.get(export.asset) != export.id:
        raise dg.Failure('Recent works and author export are different versions; register/sample matching versions first.')
    profile = recent_works.translate(
        run.input('openalex_export', 'authors.json'), run.input('openalex_recent_works', 'works.jsonl'),
        run.input('openalex_recent_works', 'manifest.json'), run.out_dir,
        scope='sample' if run.env == 'dev' else 'collection')
    preview = []
    with run.output('openalex_recent.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            record = json.loads(line)
            preview.append({**record, 'works': record['works'][:3], 'recent_work_count': len(record['works'])})
            if len(preview) == 3:
                break
    return {**unified_metrics(profile), 'authors_without_recent_works': profile['authors_without_recent_works'],
            'record_preview': preview}


def orcid_unified(run: StageRun) -> dict:
    profile = orcid.convert(run.input("orcid_export", "orcid.json"), name="orcid", out_dir=run.out_dir)
    return unified_metrics(profile)


def blocking_stage(run: StageRun) -> dict:
    targets = {"dblp": run.input("dblp_unified", "dblp.jsonl"),
               "orcid": run.input("orcid_unified", "orcid.jsonl") if run.version("orcid_unified") else None}
    res = blocking.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"), targets, run.out_dir,
                       run.config, run.log.info if run.log else lambda m: None)
    metrics = {}
    for target, pair in res["pairs"].items():
        if "skipped" in pair:
            metrics[f"{target}.skipped"] = pair["skipped"]
            continue
        test = pair["held_out_test"]
        metrics |= {f"{target}.configuration": pair["selected"], f"{target}.candidate_pairs": test["candidate_pairs"],
                    f"{target}.pair_completeness": test["pair_completeness"],
                    f"{target}.reduction_ratio": test["reduction_ratio"]}
    return metrics


def overlap_stage(run: StageRun) -> dict:
    left = run.input("dblp_unified", "dblp.jsonl")
    right = run.input("openalex_unified", "openalex.jsonl")
    c = run.config
    res, out = overlap.write(left, right, run.out_dir, affiliation_stopwords=c["affiliation_stopwords"],
                             sample_size=c["sample_size"], seed=c["seed"], min_shared_dois=c["min_shared_dois"])
    out.rename(run.output("overlap.json"))
    nm = res["name_matching"]
    return {"confirmed_by_orcid": res["confirmed_by_orcid"], "name_matches": nm["matches"],
            "name_match_precision": nm["precision"], "estimated_overlap": res["estimated_overlap"],
            **{f"orcid_check.{k}": v for k, v in nm["orcid_check"].items()},
            "confirmed_by_doi": res["confirmed_by_doi"], "doi_match_precision": res["doi_matching"]["precision"],
            **{f"doi_orcid_check.{k}": v for k, v in res["doi_matching"]["orcid_check"].items()}}


def matching_stage(run: StageRun) -> dict:
    blocked = run.version("blocking")
    for asset in ("openalex_recent_unified", "dblp_unified", "orcid_unified"):
        v = run.version(asset)  # the candidate pairs must name the records of the versions read here
        if v is not None and blocked.inputs.get(v.asset) != v.id:
            raise dg.Failure(f"blocking read another version of {v.asset} than {v.id}: select blocking in this run.")
    targets = {source: (run.input(f"{source}_unified", f"{source}.jsonl"),
                        run.input("blocking", blocking.files(source)["candidates"]))
               if run.version(f"{source}_unified") else None for source in ("dblp", "orcid")}
    res = matching.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"), targets, run.out_dir,
                       run.config, blocked.config["split_seed"], run.log.info if run.log else lambda m: None)
    metrics = {}
    for source, ev in res.items():
        if "skipped" in ev:
            metrics[f"{source}.skipped"] = ev["skipped"]
            continue
        final, base = ev["final"], ev["baseline"]
        metrics |= {f"{source}.correspondences": final["correspondences"],
                    f"{source}.matcher": f"{final['matcher']}/{final['features']}",
                    f"{source}.threshold": final["threshold"], f"{source}.selection": final["selection"],
                    **{f"{source}.test.{k}": final["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
                    **{f"{source}.baseline_test.{k}": base["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
                    f"{source}.candidates": ev["records"]["candidates"]}
    return metrics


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
    Stage("orcid_unified", orcid_unified, inputs=["orcid_export"], skip_without=["orcid_export"],
        group=TRANSLATION,
        outputs={"orcid.jsonl": "unified/orcid.jsonl", "orcid_profile.json": "unified/orcid_profile.json"},
        code=["orcid.py", "schema.py"], records=("orcid.jsonl", "source_id"),
        description="The ORCID researcher export in the integrated schema."),

    Stage("openalex_recent_unified", openalex_recent_unified,
          inputs=["openalex_export", "openalex_recent_works"], skip_without=["openalex_recent_works"],
          outputs={"openalex_recent.jsonl": "unified/openalex_recent.jsonl",
                   "openalex_recent_profile.json": "unified/openalex_recent_profile.json",
                   "schema.json": "unified/openalex_recent_schema.json"},
          code=["recent_works.py", "openalex.py", "schema.py"], records=("openalex_recent.jsonl", "source_id"),
          group=TRANSLATION, metadata={'dagster/column_schema': RECENT_UNIFIED_SCHEMA},
          description="The same original author export in the integrated schema with the separate 10-year/50-work "
                      "collection. Lifetime paper_count/years/impact stay from the author export; works are a "
                      "restricted subset. Separate paths; the existing OpenAlex/overlap assets are unchanged."),
    Stage("blocking", blocking_stage, inputs=["openalex_recent_unified", "dblp_unified", "orcid_unified"],
          optional=["orcid_unified"], skip_without=["openalex_recent_unified"],
          outputs={**{name: f"blocking/{name}" for target in ("dblp", "orcid")
                                   for name in blocking.files(target).values()},
                   "blocking.json": "blocking/blocking.json"},
          code=["identity_resolution/blocking.py"], config="blocking", group=IDENTITY_RESOLUTION,
          description="Candidate pairs of the OpenAlex seed with DBLP and with ORCID (PyDI StandardBlocker): "
                      "surname + first initial in both name orders, optionally shared titles and rare name "
                      "tokens. The configuration with the fewest pairs above the target pair completeness on "
                      "the validation ORCID references is chosen; blocking.json holds every configuration and "
                      "the test result. ORCID iDs and DOIs are never blocking keys. Without an orcid_unified "
                      "version only DBLP is blocked."),
    Stage("overlap", overlap_stage, inputs=["dblp_unified", "openalex_unified"],
          outputs={"overlap.json": "overlap/dblp__openalex.json"}, code=["overlap.py", "overlap_schema.py"], config="overlap",
          group=REPORTS,
          description="Overlap of DBLP and OpenAlex, to check that the data sets meet the project requirements: "
                      "confirmed by ORCID iD, by DOI (a DOI partner with at least min_shared_dois shared DOIs) "
                      "and by name matching, both checked against the iDs (precision, estimated overlap)."),
    Stage("matching", matching_stage,
          inputs=["blocking", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
          optional=["orcid_unified"], skip_without=["blocking", "openalex_recent_unified"],
          outputs={name: f"matching/{name}" for name in matching.OUTPUTS},
          code=["matching.py", "identity_resolution/blocking.py", "overlap.py"], config="matching",
          records=("correspondences.jsonl", "pair_id"), group=IDENTITY_RESOLUTION,
          description="Provisional: the second step of identity resolution after blocking. Which DBLP and ORCID "
                      "records describe the same researcher as an OpenAlex seed author, on the candidate pairs of blocking. Compares feature sets, matchers (a weighted rule, "
                      "logistic regression, random forest, XGBoost) and 1:1 selection (evaluation.json) on a gold "
                      "standard labelled by ORCID iD, in the train/validation/test split of blocking; the iD is "
                      "never a matching attribute, and DOIs are not used (works compared by title)."),
]

# --- dev samples -----------------------------------------------------------------------------------
# The sources of the dev lineage: samples of the official prod data, coordinated by ORCID iD (wdi.sample).


def sample_dblp_dump(run: StageRun) -> dict:
    c = run.config
    persons = sample.dblp_persons(run.input("prod/dblp_unified", "dblp.jsonl"), c["dblp_persons"], c["seed"])
    shutil.copy(run.input("prod/dblp_dump", "dblp.dtd"), run.output("dblp.dtd"))
    m = sample.cut_dblp(run.input("prod/dblp_dump", "dblp.xml.gz"), {p["dblp_id"] for p in persons},
                        run.output("dblp.xml.gz"))
    run.output("persons.json").write_text(json.dumps(persons, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {**m, "persons_with_orcid": sum(bool(p["orcid"]) for p in persons),
            "size_mb": round(run.output("dblp.xml.gz").stat().st_size / 1e6, 1)}


def sample_openalex_export(run: StageRun) -> dict:
    c = run.config
    persons = json.loads(run.input("dblp_dump", "persons.json").read_text(encoding="utf-8"))
    return sample.openalex_authors(run.input("prod/openalex_export", "authors.json"),
                                   {p["orcid"] for p in persons if p["orcid"]}, c["openalex_random_authors"],
                                   c["seed"], run.output("authors.json"))


def sample_openalex_works(run: StageRun) -> dict:
    export, works = run.version("openalex_export"), run.version("prod/openalex_works")
    sampled_from = export.inputs["prod/openalex_export"]
    if works.inputs.get("prod/openalex_export") != sampled_from:
        raise dg.Failure(f"The official {works.id} was fetched for {works.inputs.get('prod/openalex_export')}, but "
                         f"{export.id} is a sample of {sampled_from}. Promote matching versions first.")
    return sample.works(run.input("prod/openalex_works", "works.jsonl"),
                        sample.author_ids(run.input("openalex_export", "authors.json")), run.output("works.jsonl"))


def sample_openalex_recent_works(run: StageRun) -> dict:
    export, works, original = (run.version(name) for name in (
        'openalex_export', 'prod/openalex_recent_works', 'prod/openalex_export'))
    if (works.inputs.get(original.asset) != original.id
            or export.inputs.get(original.asset) != original.id):
        raise dg.Failure('Recent works and development authors must refer to the same official prod author export.')
    return recent_works.sample_bundle(
        run.input('prod/openalex_export', 'authors.json'), run.input('prod/openalex_recent_works', 'works.jsonl'),
        run.input('prod/openalex_recent_works', 'manifest.json'),
        run.input('openalex_export', 'authors.json'), run.out_dir)


SAMPLES = [
    Stage("dblp_dump", sample_dblp_dump, inputs=["prod/dblp_unified", "prod/dblp_dump"], group=COLLECTION,
          outputs={"dblp.xml.gz": "dblp/dblp.xml.gz", "dblp.dtd": "dblp/dblp.dtd",
                   "persons.json": "dblp/sample_persons.json"},
          code=["sample.py"], config="dev_sample",
          description="Sample of the DBLP dump: dblp_persons random persons of prod/dblp_unified, with their "
                      "person records and all their publications, cut byte for byte out of prod/dblp_dump."),
    Stage("openalex_export", sample_openalex_export, inputs=["dblp_dump", "prod/openalex_export"],
          group=COLLECTION, outputs={"authors.json": "openalex/authors.json"}, code=["sample.py"],
          config="dev_sample",
          description="Sample of the OpenAlex export: its authors with the ORCID iD of a sampled DBLP person, "
                      "plus openalex_random_authors random others."),
    Stage("openalex_works", sample_openalex_works, inputs=["openalex_export", "prod/openalex_works"],
          skip_without=["prod/openalex_works"], group=COLLECTION, outputs={"works.jsonl": "openalex/works.jsonl"},
          code=["sample.py"], records=("works.jsonl", "author_id"),
          description="The works of the sampled OpenAlex authors, from prod/openalex_works (no version while "
                      "that has none)."),
    Stage("openalex_recent_works", sample_openalex_recent_works,
          inputs=["openalex_export", "prod/openalex_export", "prod/openalex_recent_works"],
          skip_without=["prod/openalex_recent_works"], group=COLLECTION,
          outputs={"works.jsonl": "openalex/recent_works.jsonl", "manifest.json": "openalex/recent_works_manifest.json"},
          code=["recent_works.py", "sample.py"], records=("works.jsonl", "author_id"),
          metadata={'dagster/column_schema': RECENT_WORKS_SCHEMA},
          description="Recent works of the existing development author sample, including empty results. "
                      "Checks source versions and preserves the original collection policy in the sample manifest."),
]

# every dataset of both lineages by full name: prod/<name> and dev/<name>
PROD = [*(in_env(s, "prod") for s in SOURCES), *(in_env(s, "prod") for s in STAGES)]
DEV = [*(in_env(s, "dev") for s in SAMPLES), *(in_env(s, "dev") for s in STAGES)]
DATASETS = {d.name: d for d in [*PROD, *DEV]}
