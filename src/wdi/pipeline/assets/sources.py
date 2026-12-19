"""External source dataset declarations and refresh functions."""

import gzip
import json
import shutil
import time
import urllib.request

from wdi.identity_resolution import labels
from wdi.pipeline.assets.helpers import COLLECTION, IDENTITY_RESOLUTION, RECENT_WORKS_SCHEMA
from wdi.pipeline.stages import Source, StageRun
from wdi.sources import dblp as dblp_source
from wdi.sources import openalex_works, orcid_records
from wdi.translation import recent_works

CHUNK = 500  # seed authors per saved part of the works refresh
ORCID_CHUNK = 500  # iDs per saved part of the ORCID refresh


def download_dblp(run: StageRun) -> dict:
    """Download dblp.xml.gz and dblp.dtd from dblp.org; returns the origin."""
    origin = {}
    for url in (dblp_source.DTD_URL, dblp_source.DUMP_URL):
        target = run.output(url.rsplit("/", 1)[-1])
        with urllib.request.urlopen(urllib.request.Request(url, headers=dblp_source.UA), timeout=120) as r, open(
            target, "wb"
        ) as f:
            shutil.copyfileobj(r, f, 1 << 20)
            origin[target.name] = {"url": url, "last_modified": r.headers.get("Last-Modified")}
    return {
        "fetched_from": "dblp.org",
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "files": origin,
    }


def fetch_openalex_works(run: StageRun) -> dict:
    """Works of the seed authors from the OpenAlex API, in parts of CHUNK authors that are saved as they finish.
    The detail file (the API objects, ~0.3 MB per request gzipped) is too big for the disk: its parts are
    deleted once saved and joined in the bucket at the end."""
    c = run.config
    authors = openalex_works.seed(
        run.input("openalex_export", "authors.json"),
        c["seed_min_ai_share"],
        c["seed_ai_subfields"],
        c["max_authors"],
    )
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
                f.writelines(openalex_works.fetch_chunk(client, {a: authors[a] for a in ids[i : i + CHUNK]}, c, r))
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
    return {
        "api_query": {"url": url, "params": params},
        "requests": client.requests,
        "parts_resumed": resumed,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "remote_files": {"works_detail.jsonl.gz": raw},
        "metrics": {
            "authors": authors,
            "works": works,
            "detail_gb": round(raw["size"] / 1e9, 2),
            "works_per_author": round(works / authors, 1) if authors else 0,
        },
    }


def fetch_orcid_records(run: StageRun) -> dict:
    """The ORCID records of the seed's iDs from the ORCID public API, in parts of ORCID_CHUNK iDs that are saved
    as they finish and joined in the bucket at the end (like the works detail of fetch_openalex_works)."""
    c = run.config
    ids = orcid_records.seed_ids(run.input("openalex_export", "authors.json"))
    if c["max_ids"]:
        ids = ids[: c["max_ids"]]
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
                f.writelines(
                    orcid_records.fetch(client, ids[i : i + ORCID_CHUNK], c["parallel_requests"], part_missing)
                )
            run.save(name, folder / name)
            (folder / name).unlink()
            (folder / done).write_text(json.dumps(part_missing), encoding="utf-8")
            run.save(done, folder / done)
        missing |= part_missing
        parts.append(name)
        if run.log:
            run.log.info(
                f"{min(i + ORCID_CHUNK, len(ids)):,}/{len(ids):,} iDs ({client.requests:,} requests, "
                f"{len(missing):,} without a record, {time.time() - t0:.0f}s)"
            )
    if run.log:
        run.log.info(f"Joining {len(parts)} parts in the bucket")
    raw = run.join_saved(parts, "records.jsonl.gz")
    return {
        "api": f"{orcid_records.API}/<iD>/record",
        "authenticated": client.token is not None,
        "requests": client.requests,
        "parts_resumed": resumed,
        "missing": missing,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "remote_files": {"records.jsonl.gz": raw},
        "metrics": {
            "seed_ids": len(ids),
            "records": len(ids) - len(missing),
            "missing": len(missing),
            "records_gb": round(raw["size"] / 1e9, 2),
        },
    }


def make_orcid_export(run: StageRun) -> dict:
    """The ORCID export (orcid.json) from the official ORCID records: to_export() of each record."""
    with gzip.open(run.input("orcid_records", "records.jsonl.gz"), "rt", encoding="utf-8") as records:
        counts = orcid_records.write_export(records, run.output("orcid.json"), run.config["work_types"])
    return {"made_by": "to_export() in src/wdi/sources/orcid_records.py", "metrics": counts}


SOURCES = [
    Source(
        "dblp_dump",
        {"dblp.xml.gz": "dblp/dblp.xml.gz", "dblp.dtd": "dblp/dblp.dtd"},
        "The full DBLP XML dump (CC0), https://dblp.org/xml/.",
        refresh=download_dblp,
        entrypoints=["wdi.sources.dblp"],
        group=COLLECTION,
    ),
    Source(
        "openalex_export",
        {"authors.json": "openalex/authors.json"},
        "An OpenAlex author export made by a team member (JSON array; the broken JSON of some exports is "
        "repaired while reading). Register a new export with the register_dataset job.",
        group=COLLECTION,
    ),
    Source(
        "openalex_works",
        {"works.jsonl": "openalex/works.jsonl", "works_detail.jsonl.gz": "openalex/works_detail.jsonl.gz"},
        "Works of the seed authors (title, DOI, year, publication date, venue, co-authors) from the OpenAlex "
        "API, one line per author; works_detail.jsonl.gz: every work as the API returned it (also type, "
        "language, citations, topics, keywords, authorships with institutions), one per line. The query is "
        "works_request() in src/wdi/sources/openalex_works.py.",
        refresh=fetch_openalex_works,
        inputs=["openalex_export"],
        entrypoints=["wdi.sources.openalex_works"],
        config="openalex_works",
        records=("works.jsonl", "author_id"),
        group=COLLECTION,
    ),
    Source(
        "openalex_recent_works",
        {"works.jsonl": "openalex/recent_works.jsonl", "manifest.json": "openalex/recent_works_manifest.json"},
        "Separately collected OpenAlex core publications: inclusive last 10 years, newest 50 eligible "
        "works per author. Register an offline export_pipeline.py bundle; no API refresh. Empty works "
        "lists are preserved; coauthors were not collected. The manifest records dates, types and hashes.",
        inputs=["openalex_export"],
        records=("works.jsonl", "author_id"),
        group=COLLECTION,
        validate=recent_works.registration_validation,
        metadata={"dagster/column_schema": RECENT_WORKS_SCHEMA},
    ),
    Source(
        "orcid_records",
        {"orcid_ids.txt": "orcid/orcid_ids.txt", "records.jsonl.gz": "orcid/records.jsonl.gz"},
        "The ORCID records of the seed authors: orcid_ids.txt, the ORCID iDs of the official openalex_export "
        "(ORCID itself cannot be searched for AI researchers); records.jsonl.gz, the full public record of "
        "each iD from the ORCID public API (GET /v3.0/<iD>/record), one per line, as the API returned it. iDs "
        "without a public record are listed in the origin (missing).",
        refresh=fetch_orcid_records,
        inputs=["openalex_export"],
        entrypoints=["wdi.sources.orcid_records"],
        config="orcid_records",
        group=COLLECTION,
    ),
    Source(
        "orcid_export",
        {"orcid.json": "orcid/orcid.json"},
        "The ORCID researchers (JSON array, one object per researcher: name, name_variants, orcid, "
        "current_affiliation, keywords, education, works with title, DOI and year, paper_count, country, "
        "email, external_ids, first and last publication year). The refresh_orcid_export job makes it from "
        "the official orcid_records (to_export() in src/wdi/sources/orcid_records.py; works only of the configured "
        "types); the register_dataset job takes one made elsewhere.",
        refresh=make_orcid_export,
        inputs=["orcid_records"],
        entrypoints=["wdi.sources.orcid_records"],
        config="orcid_export",
        group=COLLECTION,
    ),
    Source(
        "llm_labels",
        {labels.LLM_FILE: "labels/llm_labels.jsonl"},
        "Labels of the labelling pool (docs/adr/0002): one line per pair, pair_id, label (same, "
        "different, unsure), evidence (records, web) and reason. Produced by auxiliary-datasets/labelling/label_pool.py "
        "outside Dagster; register it with inputs {prod/probing: the version of the pool it labels}.",
        inputs=["probing"],
        records=(labels.LLM_FILE, "pair_id"),
        group=IDENTITY_RESOLUTION,
        validate=labels.validate_llm_labels,
    ),
    Source(
        "label_checks",
        {labels.CHECKS_FILE: "labels/label_checks.jsonl"},
        "People's checks of the pool labels on the labelling page (docs/adr/0002): one line per pair and person, "
        "pair_id, label (same, different, unsure) and labeller; a person's answer wins. Register "
        "it with inputs {prod/probing: the pool, prod/llm_labels: the labels that were checked}.",
        inputs=["probing", "llm_labels"],
        records=(labels.CHECKS_FILE, "pair_id"),
        group=IDENTITY_RESOLUTION,
        validate=labels.validate_label_checks,
    ),
]
