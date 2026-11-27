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

from wdi.data_fusion import fusion as datafusion
from wdi.identity_resolution import (blocking, combine_scores, decide_matches, evaluation, gold_standard,
                                     labels, probing, similarity_metrics)
from wdi.identity_resolution.records import TARGETS
from wdi.pipeline.registry import Registry, Version
from wdi.pipeline.stages import Source, Stage, StageRun, env, full_name, in_env
from wdi.reports import cluster_sizes, overlap, robustness
from wdi.sources import dblp as dblp_source, openalex_works, orcid_records, sample
from wdi.translation import dblp, openalex, orcid, recent_works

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
    for url in (dblp_source.DTD_URL, dblp_source.DUMP_URL):
        target = run.output(url.rsplit("/", 1)[-1])
        with urllib.request.urlopen(urllib.request.Request(url, headers=dblp_source.UA), timeout=120) as r, \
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


ORCID_CHUNK = 500  # iDs per saved part of the ORCID refresh


def fetch_orcid_records(run: StageRun) -> dict:
    """The ORCID records of the seed's iDs from the ORCID public API, in parts of ORCID_CHUNK iDs that are saved
    as they finish and joined in the bucket at the end (like the works detail of fetch_openalex_works)."""
    c = run.config
    ids = orcid_records.seed_ids(run.input("openalex_export", "authors.json"))
    if c["max_ids"]:
        ids = ids[:c["max_ids"]]
    run.output("orcid_ids.txt").write_text("".join(f"{i}\n" for i in ids), encoding="utf-8")
    client = orcid_records.client_from_env(c)
    parts, missing, resumed, t0 = [], {}, 0, time.time()
    folder = run.out_dir / ".parts"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(ids), ORCID_CHUNK):
        name, done = f"records-{i // ORCID_CHUNK:05d}.jsonl.gz", f"missing-{i // ORCID_CHUNK:05d}.json"
        if saved := run.saved(done):  # saved after its records part, so that one exists
            part_missing = json.loads(saved.read_text(encoding="utf-8"))
            resumed += 1
        else:
            part_missing = {}
            with gzip.open(folder / name, "wt", encoding="utf-8", compresslevel=5) as f:
                f.writelines(orcid_records.fetch(client, ids[i:i + ORCID_CHUNK], c["parallel_requests"],
                                                 part_missing))
            run.save(name, folder / name)
            (folder / name).unlink()
            (folder / done).write_text(json.dumps(part_missing), encoding="utf-8")
            run.save(done, folder / done)
        missing |= part_missing
        parts.append(name)
        if run.log:
            run.log.info(f"{min(i + ORCID_CHUNK, len(ids)):,}/{len(ids):,} iDs ({client.requests:,} requests, "
                         f"{len(missing):,} without a record, {time.time() - t0:.0f}s)")
    if run.log:
        run.log.info(f"Joining {len(parts)} parts in the bucket")
    raw = run.join_saved(parts, "records.jsonl.gz")
    return {"api": f"{orcid_records.API}/<iD>/record", "authenticated": client.token is not None,
            "requests": client.requests, "parts_resumed": resumed, "missing": missing,
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
            "remote_files": {"records.jsonl.gz": raw},
            "metrics": {"seed_ids": len(ids), "records": len(ids) - len(missing), "missing": len(missing),
                        "records_gb": round(raw["size"] / 1e9, 2)}}


def make_orcid_export(run: StageRun) -> dict:
    """The ORCID export (orcid.json) from the official ORCID records: to_export() of each record."""
    with gzip.open(run.input("orcid_records", "records.jsonl.gz"), "rt", encoding="utf-8") as records:
        counts = orcid_records.write_export(records, run.output("orcid.json"), run.config["work_types"])
    return {"made_by": "to_export() in src/wdi/orcid_records.py", "metrics": counts}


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
           refresh=fetch_openalex_works, inputs=["openalex_export"], code=["sources/openalex_works.py"],
           config="openalex_works", records=("works.jsonl", "author_id"), group=COLLECTION),
    Source("openalex_recent_works", {"works.jsonl": "openalex/recent_works.jsonl",
                                      "manifest.json": "openalex/recent_works_manifest.json"},
           "Separately collected OpenAlex core publications: inclusive last 10 years, newest 50 eligible "
           "works per author. Register an offline export_pipeline.py bundle; no API refresh. Empty works "
           "lists are preserved; coauthors were not collected. The manifest records dates, types and hashes.",
           inputs=["openalex_export"], records=("works.jsonl", "author_id"), group=COLLECTION,
           validate=recent_works.registration_validation,
           metadata={'dagster/column_schema': RECENT_WORKS_SCHEMA}),
    Source("orcid_records", {"orcid_ids.txt": "orcid/orcid_ids.txt", "records.jsonl.gz": "orcid/records.jsonl.gz"},
           "The ORCID records of the seed authors: orcid_ids.txt, the ORCID iDs of the official openalex_export "
           "(ORCID itself cannot be searched for AI researchers); records.jsonl.gz, the full public record of "
           "each iD from the ORCID public API (GET /v3.0/<iD>/record), one per line, as the API returned it. iDs "
           "without a public record are listed in the origin (missing).",
           refresh=fetch_orcid_records, inputs=["openalex_export"], code=["sources/orcid_records.py"],
           config="orcid_records", group=COLLECTION),
    Source("orcid_export", {"orcid.json": "orcid/orcid.json"},
           "The ORCID researchers (JSON array, one object per researcher: name, name_variants, orcid, "
           "current_affiliation, keywords, education, works with title, DOI and year, paper_count, country, "
           "email, external_ids, first and last publication year). The refresh_orcid_export job makes it from "
           "the official orcid_records (to_export() in src/wdi/sources/orcid_records.py; works only of the configured "
           "types); the register_dataset job takes one made elsewhere.",
           refresh=make_orcid_export, inputs=["orcid_records"], code=["sources/orcid_records.py"], config="orcid_export",
           group=COLLECTION),
    Source("llm_labels", {labels.LLM_FILE: "labels/llm_labels.jsonl"},
           "Labels of the labelling pool by an LLM (docs/adr/0002): one line per pair, pair_id, label (same, "
           "different, unsure), evidence (records, web) and reason. Made by scripts/label_pool.py (headless Claude "
           "Code, outside Dagster); register it with inputs {prod/probing: the version of the pool it labels}.",
           inputs=["probing"], records=(labels.LLM_FILE, "pair_id"), group=IDENTITY_RESOLUTION,
           validate=labels.validate_llm_labels),
    Source("label_checks", {labels.CHECKS_FILE: "labels/label_checks.jsonl"},
           "People's checks of the LLM labels on the labelling page (docs/adr/0002): one line per pair and person, "
           "pair_id, label (same, different, unsure) and labeller; a person's answer wins over the LLM's. Register "
           "it with inputs {prod/probing: the pool, prod/llm_labels: the labels that were checked}.",
           inputs=["probing", "llm_labels"], records=(labels.CHECKS_FILE, "pair_id"), group=IDENTITY_RESOLUTION,
           validate=labels.validate_label_checks),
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


RECORDS = ["openalex_recent_unified", "dblp_unified", "orcid_unified"]


def same_inputs(run: StageRun, made: str, assets: list[str]) -> None:
    """Fail unless the version of made read the versions of assets that this run reads."""
    v = run.version(made)
    for asset in assets:
        a = run.version(asset)
        if a is not None and v.inputs.get(a.asset) != a.id:
            raise dg.Failure(f"{made} read another version of {a.asset} than {a.id}: select {made} in this run.")


def same_upstream(run: StageRun, asset: str, made: list[str]) -> None:
    """Fail unless the versions of made read the same version of asset (an input of theirs, not of this run)."""
    read = {m: run.version(m).inputs.get(full_name(asset, run.env)) for m in made}
    if len(set(read.values())) > 1:
        raise dg.Failure(f"{' and '.join(made)} read other versions of {asset} ({read}): select them in this run.")


def outputs_of(run: StageRun, asset: str, names) -> dict:
    return {name: run.input(asset, name) for name in names}


def per_target(result: dict, numbers) -> dict:
    """The metrics <target>.<name> of numbers(target result), <target>.skipped for a skipped target."""
    metrics = {}
    for target, r in result.items():
        metrics |= ({f"{target}.skipped": r["skipped"]} if "skipped" in r
                    else {f"{target}.{k}": v for k, v in numbers(r).items()})
    return metrics


def say(run: StageRun):
    return run.log.info if run.log else lambda m: None


def similarity_metrics_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)  # the candidate pairs must name the records of the versions read here
    targets = {source: (run.input(f"{source}_unified", f"{source}.jsonl"),
                        run.input("blocking", blocking.files(source)["candidates"]))
               if run.version(f"{source}_unified") else None for source in TARGETS}
    res = similarity_metrics.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"), targets, run.out_dir,
                                 run.config, say(run))
    return per_target(res, lambda r: {"candidates": r["candidates"], "target_records": r["target_records"],
                                      **{f"seconds.{k}": v for k, v in r["metric_seconds"].items()}})


def probing_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)
    same_inputs(run, "similarity_metrics", ["blocking", *RECORDS])  # its rows name the records read here
    targets = {source: (run.input(f"{source}_unified", f"{source}.jsonl"),
                        run.input("similarity_metrics", similarity_metrics.file(source)))
               if run.version(f"{source}_unified") else None for source in TARGETS}
    res = probing.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"), targets, run.out_dir,
                      run.config, run.version("blocking").config["split_seed"], say(run))
    return per_target(res, lambda r: {"eligible_pairs": r["eligible_pairs"], "pool": r["pool"],
                                      "label_by_llm": r["label_by_llm"], "probes": len(r["probes"]),
                                      **{f"pool.{k}": n for k, n in r["pool_parts"].items()}})


def gold_standard_stage(run: StageRun) -> dict:
    same_inputs(run, "blocking", RECORDS)
    same_inputs(run, "probing", ["blocking", *RECORDS])  # the pool names candidate pairs of these versions
    same_inputs(run, "llm_labels", ["probing"])  # the labels label this pool
    if run.version("label_checks"):
        same_inputs(run, "label_checks", ["probing", "llm_labels"])
    targets = {source: (run.input(f"{source}_unified", f"{source}.jsonl"),
                        run.input("blocking", blocking.files(source)["candidates"]))
               if run.version(f"{source}_unified") else None for source in TARGETS}
    res = gold_standard.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"), targets,
                            outputs_of(run, "probing", probing.OUTPUTS), run.input("llm_labels", labels.LLM_FILE),
                            run.input("label_checks", labels.CHECKS_FILE) if run.version("label_checks") else None,
                            run.out_dir, run.config, run.version("blocking").config["split_seed"], say(run))
    preview = {}
    with run.output(gold_standard.GOLD).open(encoding="utf-8") as stream:
        for line in stream:
            pair = json.loads(line)
            preview.setdefault((pair["kind"], pair["label"]), pair)
    return {**per_target(res, lambda r: {"pairs": r["pairs"], "known_pairs": r["known_pairs"],
                                         "test_pairs": r["test_set"]["pairs"],
                                         **{f"{s}.{k}": n for s, m in r["split"].items() for k, n in m.items()},
                                         **{f"kind.{k}": n for k, n in r["kind"].items()},
                                         **{f"label_by.{k}": n for k, n in r["label_by"].items()},
                                         **{f"test.{k}": n for s, m in r["test_set"]["split"].items()
                                            for k, n in m.items()}}),
            "record_preview": list(preview.values())}


def same_rows(run: StageRun) -> None:
    """Fail unless gold_standard and similarity_metrics read the same candidate pairs (the rows of the pair labels and
    of the similarity table) of the same records."""
    for asset in ("blocking", *RECORDS):
        same_upstream(run, asset, ["gold_standard", "similarity_metrics"])


def combine_scores_stage(run: StageRun) -> dict:
    same_rows(run)
    res = combine_scores.run(outputs_of(run, "similarity_metrics", similarity_metrics.OUTPUTS),
                             outputs_of(run, "gold_standard", gold_standard.OUTPUTS), run.out_dir, run.config,
                             say(run))

    def winner(r: dict) -> dict:
        w = r["winner"]
        row = next(m for m in r["models"] if (m["features"], m["matcher"]) == (w["features"], w["matcher"]))
        return {"matcher": f"{w['matcher']}/{w['features']}", "threshold": w["threshold"],
                "validation.f1": row["validation"]["f1"], "validation_all_pairs.f1": row["validation_all_pairs"]["f1"]}

    return per_target(res, winner)


def decide_matches_stage(run: StageRun) -> dict:
    same_inputs(run, "combine_scores", ["gold_standard"])
    res = decide_matches.run(outputs_of(run, "gold_standard", gold_standard.OUTPUTS),
                             outputs_of(run, "combine_scores", combine_scores.OUTPUTS), run.out_dir, run.config,
                             say(run))

    def chosen(r: dict) -> dict:
        valid = next(s for s in r["selections"] if s["selection"] == r["selection"])
        return {"correspondences": r["correspondences"], "threshold": r["threshold"], "selection": r["selection"],
                **{f"validation_all_pairs.{k}": valid[k] for k in ("precision", "recall", "f1")}}

    return per_target(res, chosen)


def matching_evaluation_stage(run: StageRun) -> dict:
    # decide_matches checked that its combine_scores read its gold_standard
    same_inputs(run, "decide_matches", ["gold_standard"])
    same_rows(run)
    res = evaluation.run(*(outputs_of(run, asset, module.OUTPUTS) for asset, module in (
        ("similarity_metrics", similarity_metrics), ("gold_standard", gold_standard),
        ("decide_matches", decide_matches))), run.out_dir, run.config, say(run))

    def numbers(ev: dict) -> dict:
        final, base = ev["final"], ev["baseline"]
        return {"correspondences": final["correspondences"], "matcher": f"{final['matcher']}/{final['features']}",
                "threshold": final["threshold"], "selection": final["selection"],
                **{f"test.{k}": final["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
                **{f"baseline_test.{k}": base["test_all_pairs"][k] for k in ("precision", "recall", "f1")},
                "candidates": ev["records"]["candidates"]}

    return per_target(res, numbers)

def data_fusion_stage(run: StageRun) -> dict:
    same_inputs(run, "decide_matches", ["gold_standard"])
    same_inputs(run, "gold_standard", RECORDS)  # the correspondences name the records of these versions
    orcid = run.input("orcid_unified", "orcid.jsonl") if run.version("orcid_unified") else None
    c = run.config
    return datafusion.run(run.input("openalex_recent_unified", "openalex_recent.jsonl"),
                          run.input("dblp_unified", "dblp.jsonl"), orcid,
                          run.input("decide_matches", "correspondences.jsonl"), run.out_dir, say(run),
                          last_valid_year=c["last_valid_year"], debug=c["debug"])


BASELINE = ("decide_matches", "gold_standard", "combine_scores", "data_fusion")  # pinned in the robustness config
REFRESHED = {"dblp_dump": "dblp_unified", "orcid_export": "orcid_unified"}  # refreshed source -> its old records


def robustness_inputs(registry: Registry, env_name: str, config: dict) -> dict[str, Version]:
    """Exactly the versions of the robustness config and the inputs they name: the baseline run (decide_matches,
    gold_standard, combine_scores, data_fusion), the similarity_metrics and blocking it read, the records and the seed
    of those, and the refreshed dblp_dump and orcid_export. The dev lineage has no labels: no inputs, so it skips."""
    if env_name != "prod":
        return {}
    pinned = {a: config[a].strip() for a in (*BASELINE, *REFRESHED)}
    if blank := [a for a, vid in pinned.items() if not vid]:
        raise dg.Failure(f"Set the version ids of {', '.join(blank)} in the robustness config.")
    got = {}
    for asset, vid in pinned.items():
        v = registry.get(vid)
        if v is None or v.asset != full_name(asset, env_name):
            raise dg.Failure(f"{vid!r} is no version of {full_name(asset, env_name)}.")
        got[v.asset] = v

    def named(by: str, asset: str) -> Version:
        vid = got[full_name(by, env_name)].inputs.get(full_name(asset, env_name))
        if vid is None:
            raise dg.Failure(f"{got[full_name(by, env_name)].id} names no {asset} version.")
        if full_name(asset, env_name) in got and got[full_name(asset, env_name)].id != vid:
            raise dg.Failure(f"{by} read {vid}, not {got[full_name(asset, env_name)].id}: pin one baseline run.")
        got[full_name(asset, env_name)] = registry.get(vid)
        return got[full_name(asset, env_name)]

    named("decide_matches", "gold_standard")
    named("decide_matches", "combine_scores")
    named("data_fusion", "decide_matches")
    named("combine_scores", "gold_standard")
    named("combine_scores", "similarity_metrics")
    for asset in ("blocking", *RECORDS):
        named("similarity_metrics", asset)
        named("gold_standard", asset)  # the labels name candidate pairs of the same records
    return got


def robustness_stage(run: StageRun) -> dict:
    base = robustness.Baseline(
        openalex=run.input("openalex_recent_unified", "openalex_recent.jsonl"),
        records={t: run.input(f"{t}_unified", f"{t}.jsonl") for t in TARGETS},
        similarities={t: run.input("similarity_metrics", similarity_metrics.file(t)) for t in TARGETS},
        gold=outputs_of(run, "gold_standard", gold_standard.OUTPUTS),
        models=run.input("combine_scores", "models.json"), decision=run.input("decide_matches", "decision.json"),
        correspondences=run.input("decide_matches", "correspondences.jsonl"),
        fused=run.input("data_fusion", datafusion.FUSED_AUTHORS))
    old = {source: run.version(records).inputs.get(full_name(source, run.env)) for source, records in REFRESHED.items()}
    same = {source for source in REFRESHED if run.version(source).id == old[source]}  # not refreshed: keep it
    for source in same:
        say(run)(f"{run.version(source).id} is the version the baseline read: {source} is not refreshed.")
    dump = None
    if "dblp_dump" not in same:
        run.input("dblp_dump", "dblp.dtd")  # read next to the dump
        dump = run.input("dblp_dump", "dblp.xml.gz")
    export = None if "orcid_export" in same else run.input("orcid_export", "orcid.json")
    configs = robustness.Configs(**{a: run.version(a).config for a in (
        "dblp_unified", "blocking", "similarity_metrics", "combine_scores", "decide_matches")})
    versions = {**{a: v.id for a, v in run.inputs.items()},
                **{f"{source} (baseline)": vid for source, vid in old.items()}}
    try:
        result = robustness.run(base, dump, export, configs, run.out_dir, versions, say(run))
    except robustness.ControlFailed as e:
        raise dg.Failure(str(e)) from e
    return robustness.metrics(result)


def decision_seed_id(registry: Registry, decision: Version, env_name: str) -> str | None:
    # The decision records its gold standard, which records the exact seed used to label the pairs.
    gold_id = decision.inputs.get(full_name("gold_standard", env_name))
    gold = registry.get(gold_id) if gold_id else None
    return gold.inputs.get(full_name("openalex_recent_unified", env_name)) if gold else None


def cluster_size_inputs(registry: Registry, env_name: str, config: dict) -> dict[str, Version]:
    decision_id = config["decision_version"].strip()
    if not decision_id:
        return {}
    decision_asset = full_name("decide_matches", env_name)
    decision = registry.get(decision_id)
    if decision is None or decision.asset != decision_asset:
        raise dg.Failure(f"Choose a saved {decision_asset} version. Got {decision_id!r}.")

    seed_id = decision_seed_id(registry, decision, env_name)
    seed = registry.get(seed_id) if seed_id else None
    seed_asset = full_name("openalex_recent_unified", env_name)
    if seed is None or seed.asset != seed_asset:
        raise dg.Failure(f"No saved {seed_asset} version could be resolved from {decision.id}.")
    return {decision_asset: decision, seed_asset: seed}


def cluster_sizes_stage(run: StageRun) -> dict:
    seed = run.version("openalex_recent_unified")
    decision = run.version("decide_matches")
    _, registry = env()
    expected_seed = decision_seed_id(registry, decision, run.env)
    if expected_seed != seed.id:
        raise dg.Failure(f"Cannot use OpenAlex seed version {seed.id} with {decision.id}. "
                         f"Recorded seed version: {expected_seed or 'unavailable'}. "
                         "Materialize with matching input versions.")
    return cluster_sizes.write_reports(run.input("openalex_recent_unified", "openalex_recent.jsonl"),
                                       run.input("decide_matches", "correspondences.jsonl"), run.out_dir)


STAGES = [
    Stage("dblp_unified", dblp_unified, inputs=["dblp_dump"], group=TRANSLATION,
          outputs={"dblp.jsonl": "unified/dblp.jsonl", "dblp_profile.json": "unified/dblp_profile.json",
                   "schema.json": "unified/schema.json"},
          code=["translation/dblp.py", "core/schema.py"], config="dblp", records=("dblp.jsonl", "source_id"),
          description="AI researchers of DBLP in the integrated schema: persons with at least min_ai_papers "
                      "papers at the AI venues and journals, with all their works."),
    Stage("openalex_unified", openalex_unified, inputs=["openalex_export", "openalex_works"],
          optional=["openalex_works"], group=TRANSLATION,
          outputs={"openalex.jsonl": "unified/openalex.jsonl", "openalex_profile.json": "unified/openalex_profile.json"},
          code=["translation/openalex.py", "core/schema.py"], config="openalex", records=("openalex.jsonl", "source_id"),
          description="The OpenAlex export in the integrated schema, filtered by the share of AI topics; works "
                      "from openalex_works (null while it has no official version)."),
    Stage("orcid_unified", orcid_unified, inputs=["orcid_export"], skip_without=["orcid_export"],
        group=TRANSLATION,
        outputs={"orcid.jsonl": "unified/orcid.jsonl", "orcid_profile.json": "unified/orcid_profile.json"},
        code=["translation/orcid.py", "core/schema.py"], records=("orcid.jsonl", "source_id"),
        description="The ORCID researcher export in the integrated schema."),

    Stage("openalex_recent_unified", openalex_recent_unified,
          inputs=["openalex_export", "openalex_recent_works"], skip_without=["openalex_recent_works"],
          outputs={"openalex_recent.jsonl": "unified/openalex_recent.jsonl",
                   "openalex_recent_profile.json": "unified/openalex_recent_profile.json",
                   "schema.json": "unified/openalex_recent_schema.json"},
          code=["translation/recent_works.py", "translation/openalex.py", "core/schema.py"], records=("openalex_recent.jsonl", "source_id"),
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
          outputs={"overlap.json": "overlap/dblp__openalex.json"}, code=["reports/overlap.py", "reports/overlap_schema.py"], config="overlap",
          group=REPORTS,
          description="Overlap of DBLP and OpenAlex, to check that the data sets meet the project requirements: "
                      "confirmed by ORCID iD, by DOI (a DOI partner with at least min_shared_dois shared DOIs) "
                      "and by name matching, both checked against the iDs (precision, estimated overlap)."),
    Stage("similarity_metrics", similarity_metrics_stage,
          inputs=["blocking", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
          optional=["orcid_unified"], skip_without=["blocking", "openalex_recent_unified"],
          outputs={name: f"similarity_metrics/{name}" for name in similarity_metrics.OUTPUTS},
          code=["identity_resolution/similarity_metrics.py", "identity_resolution/records.py",
                "identity_resolution/phonetic.py", "identity_resolution/blocking.py", "reports/overlap.py"],
          config="similarity_metrics", group=IDENTITY_RESOLUTION,
          description="Normalize and apply attribute-specific similarity metrics (slide 21): one row per candidate "
                      "pair of blocking with the similarity of names (edit-based, token-based, hybrid, phonetic, "
                      "slides 45 to 64), work titles (shared titles, TF-IDF cosine), years and affiliation. The "
                      "ORCID iD is never a metric; DOIs are not used (works compared by title)."),
    Stage("probing", probing_stage,
          inputs=["blocking", "similarity_metrics", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
          optional=["orcid_unified"], skip_without=["blocking", "similarity_metrics", "openalex_recent_unified"],
          outputs={name: f"probing/{name}" for name in probing.OUTPUTS},
          code=["identity_resolution/probing.py", "identity_resolution/records.py",
                "identity_resolution/similarity_metrics.py", "identity_resolution/decide_matches.py",
                "identity_resolution/blocking.py", "reports/overlap.py"],
          config="probing", records=(probing.file("dblp"), "pair_id"), group=IDENTITY_RESOLUTION,
          description="The labelling pool (slide 34): the candidate pairs to be labelled, from which every gold "
                      "standard and the test set are drawn. Eligible: both records have an ORCID iD, both people "
                      "are in one split of blocking. Random matches and non-matches by iD label; corner cases "
                      "by the metric extremes (strategy A), by the borderline pairs of simple matching techniques "
                      "(probes: one metric per attribute, linear or non-linear rule, threshold, selection; "
                      "strategy B), and by today's iD rule. Every pair with what the labeller reads of both "
                      "records (no iD value, no DOIs); probing.json explains every probe. Makes no "
                      "correspondences."),
    Stage("gold_standard", gold_standard_stage,
          inputs=["blocking", "probing", "llm_labels", "label_checks", "openalex_recent_unified", "dblp_unified",
                  "orcid_unified"],
          optional=["orcid_unified", "label_checks"],
          skip_without=["blocking", "probing", "llm_labels", "openalex_recent_unified"],
          outputs={name: f"gold_standard/{name}" for name in gold_standard.OUTPUTS},
          code=["identity_resolution/gold_standard.py", "identity_resolution/labels.py",
                "identity_resolution/records.py", "identity_resolution/blocking.py"],
          config="gold_standard", records=(gold_standard.GOLD, "pair_id"), group=IDENTITY_RESOLUTION,
          description="Gold standard (slides 34 and 36) from the labelling pool of probing: the train and validation "
                      "pairs of one strategy (config strategy: metric or boundary corner cases labelled by people "
                      "and the LLM, or id_rule, today's rule with iD labels) with the same random part, and the "
                      "shared test set (test_set.jsonl, the same for every strategy, read only by "
                      "matching_evaluation). A person's answer wins over the LLM's; unsure pairs are left out. Also "
                      "the iD label of every candidate pair and every known pair, for the evaluation on all pairs. "
                      "Reads no similarity metric. Without an official llm_labels version (dev) it makes no version."),
    Stage("combine_scores", combine_scores_stage, inputs=["similarity_metrics", "gold_standard"],
          skip_without=["similarity_metrics", "gold_standard"],
          outputs={name: f"combine_scores/{name}" for name in combine_scores.OUTPUTS},
          code=["identity_resolution/combine_scores.py", "identity_resolution/gold_standard.py",
                "identity_resolution/similarity_metrics.py"],
          config="combine_scores", group=IDENTITY_RESOLUTION,
          description="Combine similarity scores (slide 21): every feature set with every matcher (a weighted rule, "
                      "logistic regression, random forest, XGBoost) trained on the train gold pairs; the winner on "
                      "validation scores every candidate pair, kept with its ids and record positions "
                      "(models.json has them all)."),
    Stage("decide_matches", decide_matches_stage, inputs=["gold_standard", "combine_scores"],
          skip_without=["gold_standard", "combine_scores"],
          outputs={name: f"decide_matches/{name}" for name in decide_matches.OUTPUTS},
          code=["identity_resolution/decide_matches.py", "identity_resolution/gold_standard.py"],
          config="decide_matches", records=("correspondences.jsonl", "pair_id"), group=IDENTITY_RESOLUTION,
          description="Decide match or non-match (slide 21) and global 1:1 matching (slide 19): the threshold and "
                      "the selection with the best F1 on all pairs of the validation people make the "
                      "correspondences. decision.json also keeps the models of combine_scores for the evaluation."),
    Stage("matching_evaluation", matching_evaluation_stage,
          inputs=["similarity_metrics", "gold_standard", "decide_matches"],
          skip_without=["similarity_metrics", "gold_standard", "decide_matches"],
          outputs={name: f"matching_evaluation/{name}" for name in evaluation.OUTPUTS},
          code=["identity_resolution/evaluation.py", "identity_resolution/gold_standard.py"],
          config="matching_evaluation", group=IDENTITY_RESOLUTION,
          description="Evaluation of matching (slides 34 to 36), the only reader of the test split: the final "
                      "matcher and the title-partner baseline on the shared test set and on all pairs of the test "
                      "people, what it gets wrong (evaluation.json), and correspondences to check by hand. The models "
                      "of combine_scores come through decide_matches."),
    Stage("data_fusion", data_fusion_stage,
        inputs=["decide_matches", "gold_standard", "openalex_recent_unified", "dblp_unified", "orcid_unified"],
        optional=["orcid_unified"],
        skip_without=["decide_matches", "gold_standard", "openalex_recent_unified", "dblp_unified"],
        outputs={name: f"data_fusion/{name}" for name in datafusion.OUTPUTS},
        code=["data_fusion/fusion.py"], config="data_fusion", records=(datafusion.FUSED_AUTHORS, "_id"), group=FUSION,
        description="One record per matched author, fused from OpenAlex, DBLP and ORCID along the correspondences "
                    "of decide_matches. Works are merged by DOI, then by normalized title and year; OpenAlex works "
                    "that neither DBLP nor ORCID confirm are dropped, unless the author has no works there."),
    Stage("robustness", robustness_stage,
          inputs=[*BASELINE, "similarity_metrics", "blocking", *RECORDS, *REFRESHED],
          optional=["similarity_metrics", "blocking", *RECORDS, *REFRESHED],
          skip_without=list(BASELINE), input_overrides=robustness_inputs, config="robustness",
          outputs={name: f"robustness/{name}" for name in robustness.OUTPUTS},
          code=["reports/robustness/__init__.py", "reports/robustness/prepare.py",
                "reports/robustness/counterfactual.py", "reports/robustness/diff.py",
                "translation/dblp.py", "translation/orcid.py", "core/schema.py",
                "data_fusion/fusion.py", "identity_resolution/blocking.py",
                "identity_resolution/similarity_metrics.py", "identity_resolution/records.py",
                "identity_resolution/phonetic.py", "reports/overlap.py",
                "identity_resolution/gold_standard.py", "identity_resolution/combine_scores.py",
                "identity_resolution/decide_matches.py", "identity_resolution/evaluation.py"],
          records=("identification.jsonl", "openalex_id"), group=REPORTS,
          description="Robustness to newer source data: identity resolution and fusion again on the refreshed "
                      "dblp_dump and orcid_export, with the same OpenAlex seed, labels (by pair_id) and code as the "
                      "baseline run pinned in the config. A control refits the baseline's winner on the old data "
                      "and must reproduce its correspondences. (b) scores the new data with that model (the effect "
                      "of the data), (a) retrains and decides again (as a rerun would). Measures how many records, "
                      "identifications and fused authors change, and why. Materialize separately."),
    Stage("cluster_sizes", cluster_sizes_stage, inputs=["openalex_recent_unified", "decide_matches"],
          skip_without=["openalex_recent_unified", "decide_matches"],
          config_defaults={"decision_version": ""}, input_overrides=cluster_size_inputs,
          outputs={name: f"cluster_sizes/{name}" for name in (cluster_sizes.DISTRIBUTION_FILE,
                                                              cluster_sizes.MEMBERSHIP_FILE)},
          code=["reports/cluster_sizes.py"], group=FUSION,
          description="PyDI record groups and their size distribution, including unmatched OpenAlex seeds. "
                      "Materialize separately. Set decision_version to use a saved decide_matches version and its seed."),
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
          code=["sources/sample.py"], config="dev_sample",
          description="Sample of the DBLP dump: dblp_persons random persons of prod/dblp_unified, with their "
                      "person records and all their publications, cut byte for byte out of prod/dblp_dump."),
    Stage("openalex_export", sample_openalex_export, inputs=["dblp_dump", "prod/openalex_export"],
          group=COLLECTION, outputs={"authors.json": "openalex/authors.json"}, code=["sources/sample.py"],
          config="dev_sample",
          description="Sample of the OpenAlex export: its authors with the ORCID iD of a sampled DBLP person, "
                      "plus openalex_random_authors random others."),
    Stage("openalex_works", sample_openalex_works, inputs=["openalex_export", "prod/openalex_works"],
          skip_without=["prod/openalex_works"], group=COLLECTION, outputs={"works.jsonl": "openalex/works.jsonl"},
          code=["sources/sample.py"], records=("works.jsonl", "author_id"),
          description="The works of the sampled OpenAlex authors, from prod/openalex_works (no version while "
                      "that has none)."),
    Stage("openalex_recent_works", sample_openalex_recent_works,
          inputs=["openalex_export", "prod/openalex_export", "prod/openalex_recent_works"],
          skip_without=["prod/openalex_recent_works"], group=COLLECTION,
          outputs={"works.jsonl": "openalex/recent_works.jsonl", "manifest.json": "openalex/recent_works_manifest.json"},
          code=["translation/recent_works.py", "sources/sample.py"], records=("works.jsonl", "author_id"),
          metadata={'dagster/column_schema': RECENT_WORKS_SCHEMA},
          description="Recent works of the existing development author sample, including empty results. "
                      "Checks source versions and preserves the original collection policy in the sample manifest."),
]

# every dataset of both lineages by full name: prod/<name> and dev/<name>
PROD = [*(in_env(s, "prod") for s in SOURCES), *(in_env(s, "prod") for s in STAGES)]
DEV = [*(in_env(s, "dev") for s in SAMPLES), *(in_env(s, "dev") for s in STAGES)]
DATASETS = {d.name: d for d in [*PROD, *DEV]}
