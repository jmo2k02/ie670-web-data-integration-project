"""The pipeline machinery end to end against the local test stack (compose.test.yaml):
S3 (SeaweedFS) on 127.0.0.1:59000, Postgres on 127.0.0.1:55432.

    docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test up -d --build --wait
    uv run pytest tests/test_orchestration.py
"""

import gzip
import hashlib
import json
import subprocess
import uuid

import boto3
import dagster as dg
import psycopg
import pytest

from test_pipeline import DBLP_XML, oa

S3 = "http://127.0.0.1:59000"
PG = "host=127.0.0.1 port=55432 user=postgres password=wdi-test dbname=postgres"


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


@pytest.fixture(scope="module")
def stack(tmp_path_factory, request):
    """Fresh database, bucket prefix, data folder and git repo (with an origin) for this module."""
    try:
        psycopg.connect(PG, connect_timeout=3).close()
        boto3.client("s3", endpoint_url=S3, region_name="us-east-1", aws_access_key_id="wdi-test",
                     aws_secret_access_key="wdi-test-secret").head_bucket(Bucket="wdi-test")
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"test stack not running ({e}); start it as described in this file's docstring")
    tag = uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"create database wdi_{tag}")
    root = tmp_path_factory.mktemp("stack")
    repo, origin = root / "repo", root / "origin.git"
    (repo / "src").mkdir(parents=True)
    (repo / "src/code.py").write_text("x = 1\n")
    sh("git", "init", "-q", "--bare", str(origin), cwd=root)
    sh("git", "init", "-q", "-b", "main", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "code", cwd=repo)
    sh("git", "remote", "add", "origin", str(origin), cwd=repo)
    sh("git", "push", "-q", "origin", "main", cwd=repo)

    mp = pytest.MonkeyPatch()
    for k, v in {"S3_BUCKET_NAME": "wdi-test", "S3_ACCESS_KEY_ID": "wdi-test", "S3_SECRET_ACCESS_KEY": "wdi-test-secret",
                 "S3_ENDPOINT": S3, "S3_REGION": "us-east-1", "S3_PREFIX": f"test-{tag}",
                 "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "55432", "POSTGRES_DB": f"wdi_{tag}",
                 "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": "wdi-test", "POSTGRES_SSLMODE": "disable",
                 "WDI_USER": "tester", "WDI_DATA": str(root / "data"), "WDI_REPO": str(repo)}.items():
        mp.setenv(k, v)
    from wdi.core import settings
    from wdi.pipeline import stages
    settings.get_runtime_settings.cache_clear()
    stages.env.cache_clear()

    (root / "in").mkdir()
    (root / "in/dblp.xml.gz").write_bytes(gzip.compress(DBLP_XML.encode()))
    (root / "in/dblp.dtd").write_text("")
    (root / "in/authors.json").write_text(json.dumps([oa("A1", "Ada Lovelace", orcid="https://orcid.org/0000-0002-1825-0097"),
                                                       oa("A2", "Bob Byron")]))
    (root / "in/other.json").write_text(json.dumps([oa("A9", "Other Person")]))
    yield {"root": root, "repo": repo, "tag": tag}
    mp.undo()
    settings.get_runtime_settings.cache_clear()
    stages.env.cache_clear()


@pytest.fixture(scope="module")
def pipeline(stack):
    from wdi.pipeline import definitions, jobs
    from wdi.pipeline.stages import env, stage_asset
    ds = definitions.DATASETS
    return {
        "assets": {s.name: stage_asset(s) for s in definitions.STAGES},
        "register": jobs.register_job({s.name: s for s in definitions.SOURCES}),
        "promote": jobs.promote_job(ds, "prod"), "promote_dev": jobs.promote_job(ds, "dev"),
        "compare": jobs.compare_job(ds, "prod"), "datasets": ds,
        "store": env()[0], "reg": env()[1],
    }


def materialize(p, names, config=None):
    from wdi.pipeline.stages import op_name
    res = dg.materialize([p["assets"][n] for n in names],
                         run_config={"ops": {op_name(n): {"config": c} for n, c in (config or {}).items()}})
    assert res.success
    return {n: {k: v.value for k, v in res.asset_materializations_for_node(op_name(n))[0].metadata.items()}
            for n in names}


def run_job(job, config, ok=True):
    res = job.execute_in_process(run_config={"ops": {job.graph.node_defs[0].name: {"config": config}}},
                                 raise_on_error=False)
    assert res.success is ok, res.all_events[-1].message if not ok else res
    return res


def failure(res) -> str:
    """The message of the failed step, with the errors it wraps."""
    err = next(e.event_specific_data.error for e in res.all_events if e.is_step_failure)
    text = []
    while err:
        text.append(err.message)
        err = err.cause
    return "\n".join(text)


def test_lifecycle(stack, pipeline):
    p, root = pipeline, stack["root"]
    reg, store = p["reg"], p["store"]

    # stages cannot run before their sources have an official version
    res = dg.materialize([p["assets"]["prod/dblp_unified"]], raise_on_error=False)
    assert not res.success

    # register the sources and promote them (sources need no committed code)
    run_job(p["register"], {"dataset": "dblp_dump", "origin": "test dump",  # short name: the prod source
                            "files": {"dblp.xml.gz": str(root / "in/dblp.xml.gz"), "dblp.dtd": str(root / "in/dblp.dtd")}})
    run_job(p["register"], {"dataset": "prod/openalex_export", "origin": "test export",
                            "files": {"authors.json": str(root / "in/authors.json")}})
    run_job(p["register"], {"dataset": "prod/openalex_export", "origin": "same file again",
                            "files": {"authors.json": str(root / "in/authors.json")}})
    assert len(reg.versions("prod/openalex_export")) == 1  # identical content is not stored twice
    for src in ("prod/dblp_dump", "prod/openalex_export"):
        run_job(p["promote"], {"version": reg.versions(src)[0].id})

    # first run computes everything
    all3 = ["prod/dblp_unified", "prod/openalex_unified", "prod/overlap"]
    m1 = materialize(p, all3)
    assert all(m1[n]["status"] == "computed" for n in all3)
    assert m1["prod/overlap"]["confirmed_by_orcid"] == 1 and m1["prod/dblp_unified"]["records"] == 1
    assert m1["prod/overlap"]["confirmed_by_doi"] == 0  # the OpenAlex export has no works
    v1 = {n: m1[n]["version"] for n in all3}
    assert reg.get(v1["prod/overlap"]).inputs == {"prod/dblp_unified": v1["prod/dblp_unified"],
                                                  "prod/openalex_unified": v1["prod/openalex_unified"]}
    assert reg.get(v1["prod/dblp_unified"]).git["commit"] and not reg.get(v1["prod/dblp_unified"]).git["dirty"]

    # an unchanged second run reuses all three versions
    m2 = materialize(p, all3)
    assert all(m2[n]["status"].startswith("reused") and m2[n]["version"] == v1[n] for n in all3)

    # a config change reruns its stage and, through the new input version, the overlap
    m3 = materialize(p, all3, {"prod/dblp_unified": {"min_ai_papers": 1}})
    assert m3["prod/dblp_unified"]["status"] == "computed" and m3["prod/dblp_unified"]["records"] == 2
    assert m3["prod/openalex_unified"]["status"].startswith("reused")
    assert m3["prod/overlap"]["status"] == "computed"
    assert reg.get(m3["prod/dblp_unified"]["version"]).config["min_ai_papers"] == 1

    # force recomputes anyway
    m4 = materialize(p, ["prod/openalex_unified"], {"prod/openalex_unified": {"force": True}})
    assert m4["prod/openalex_unified"]["status"] == "computed"
    assert m4["prod/openalex_unified"]["version"] != v1["prod/openalex_unified"]

    # promote the first overlap with its inputs: all three official, published copies in the bucket
    run_job(p["promote"], {"version": v1["prod/overlap"]})
    assert {a: r["version_id"] for a, r in reg.all_official().items() if a in all3} == v1
    assert store.head("unified/dblp.jsonl") and store.head("overlap/dblp__openalex.json")
    assert reg.promotions("prod/overlap")[0]["promoted_by"] == "tester"

    # a stage alone reads the official versions of its inputs
    m5 = materialize(p, ["prod/overlap"])
    assert m5["prod/overlap"]["version"] == v1["prod/overlap"]

    # compare: config difference, metric deltas, records only in one version
    res = run_job(p["compare"], {"versions": [v1["prod/dblp_unified"], m3["prod/dblp_unified"]["version"]]})
    md = next(e for e in res.all_events if e.event_type_value == "ASSET_MATERIALIZATION")
    text = md.event_specific_data.materialization.metadata["report"].value
    assert "`min_ai_papers` | 3 | 1" in text and "`records` | 1 | 2 (+1)" in text
    assert "only in " + m3["prod/dblp_unified"]["version"] + " | 1" in text and "Bob Byron" in text

    # a dataset name compares its two newest versions
    res = run_job(p["compare"], {"versions": ["dblp_unified"]})
    md = next(e for e in res.all_events if e.event_type_value == "ASSET_MATERIALIZATION")
    assert md.event_specific_data.materialization.metadata["versions"].value == \
        ", ".join(v.id for v in reg.versions("prod/dblp_unified", 2))


def test_uncommitted_code_is_never_reused_or_promoted(stack, pipeline):
    p, repo = pipeline, stack["repo"]
    (repo / "src/code.py").write_text("x = 2\n")
    try:
        a = materialize(p, ["prod/openalex_unified"])["prod/openalex_unified"]
        b = materialize(p, ["prod/openalex_unified"])["prod/openalex_unified"]
        assert a["status"] == b["status"] == "computed" and a["version"] != b["version"]
        v = p["reg"].get(a["version"])
        assert v.git["dirty"] and not v.reusable and "x = 2" in p["store"].get_text(
            f"versions/prod/openalex_unified/{v.dir}/code.diff")
        res = run_job(p["promote"], {"version": v.id}, ok=False)
        assert "uncommitted code" in failure(res)
    finally:
        sh("git", "checkout", "src/code.py", cwd=repo)


def test_promotion_needs_a_pushed_commit(stack, pipeline):
    p, repo = pipeline, stack["repo"]
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "local", cwd=repo)
    v = materialize(p, ["prod/openalex_unified"],
                    {"prod/openalex_unified": {"force": True}})["prod/openalex_unified"]["version"]
    res = run_job(p["promote"], {"version": v}, ok=False)
    assert "not on origin" in failure(res)
    sh("git", "push", "-q", "origin", "main", cwd=repo)
    run_job(p["promote"], {"version": "openalex_unified"})  # a dataset name: its newest version
    assert p["reg"].official("prod/openalex_unified") == v


def test_pull_writes_official_versions_to_data(stack, pipeline):
    from wdi.pipeline.jobs import pull
    files = pull(pipeline["datasets"], log=lambda *_: None)
    data = stack["root"] / "data"
    assert (data / "unified/dblp.jsonl").exists() and (data / "overlap/dblp__openalex.json").exists()
    assert data / "unified/dblp.jsonl" in files
    assert pull(pipeline["datasets"], log=lambda *_: None) == []  # up to date: nothing downloaded again


def test_dev_lineage_runs_on_samples_of_the_official_prod_data(stack, pipeline):
    p, reg, store = pipeline, pipeline["reg"], pipeline["store"]
    dev = [n for n in p["assets"] if n.startswith("dev/")]
    m = materialize(p, dev)

    # the DBLP sample is cut from the official prod versions; OpenAlex follows it by ORCID iD
    dump = reg.get(m["dev/dblp_dump"]["version"])
    assert dump.inputs == {"prod/dblp_unified": reg.official("prod/dblp_unified"),
                           "prod/dblp_dump": reg.official("prod/dblp_dump")}
    assert m["dev/dblp_dump"]["persons"] == 1 and m["dev/dblp_dump"]["persons_with_orcid"] == 1
    assert m["dev/openalex_export"]["matched_by_orcid"] == 1 and m["dev/openalex_export"]["random_authors"] == 1
    assert m["dev/openalex_works"]["status"].startswith("skipped")  # prod/openalex_works has no version yet

    # the stages run on the samples, in their own lineage
    assert m["dev/overlap"]["confirmed_by_orcid"] == 1
    assert reg.get(m["dev/overlap"]["version"]).inputs == {"dev/dblp_unified": m["dev/dblp_unified"]["version"],
                                                           "dev/openalex_unified": m["dev/openalex_unified"]["version"]}
    assert reg.get(m["dev/openalex_unified"]["version"]).inputs == {"dev/openalex_export": m["dev/openalex_export"]["version"]}
    assert all(materialize(p, dev)[n]["status"].startswith(("reused", "skipped")) for n in dev)

    # every version has a record preview: of its records file (works cut to 3), else of its first readable file
    made = {n: reg.get(r["version"]) for n, r in m.items() if "version" in r}
    assert all("record_preview" in v.metrics for v in made.values()), [n for n, v in made.items()
                                                                      if "record_preview" not in v.metrics]
    assert made["dev/dblp_unified"].metrics["record_preview"][0]["source"] == "dblp"
    assert made["dev/dblp_dump"].metrics["record_preview"][0].startswith("<?xml")

    # dev versions are promoted in the dev code location
    assert "is a dev version; use this job in the dev code location" in failure(
        run_job(p["promote"], {"version": m["dev/overlap"]["version"]}, ok=False))
    # promoting a dev version publishes it below dev/ and leaves prod alone
    prod = {a: r["version_id"] for a, r in reg.all_official().items()}
    run_job(p["promote_dev"], {"version": m["dev/overlap"]["version"]})
    assert reg.official("dev/dblp_dump") == dump.id and store.head("dev/overlap/dblp__openalex.json")
    assert {a: r["version_id"] for a, r in reg.all_official().items() if a.startswith("prod/")} == prod

    # a version made before previews existed gets its preview when it is reused, read from the bucket
    unified = made["dev/dblp_unified"]
    reg.update_metrics(unified.id, {k: v for k, v in unified.metrics.items() if k != "record_preview"})
    again = materialize(p, ["dev/dblp_unified"])["dev/dblp_unified"]
    assert again["status"].startswith("reused") and again["record preview"][0]["source"] == "dblp"
    assert reg.get(unified.id).metrics["record_preview"] == unified.metrics["record_preview"]

    # an official version made before previews existed gets its preview with the fill_record_previews job
    from wdi.pipeline import jobs
    from wdi.pipeline.stages import asset_key
    reg.update_metrics(dump.id, {k: v for k, v in dump.metrics.items() if k != "record_preview"})
    res = jobs.preview_job(p["datasets"], "dev").execute_in_process()
    assert reg.get(dump.id).metrics["record_preview"] == made["dev/dblp_dump"].metrics["record_preview"]
    assert asset_key("dev/dblp_dump") in [e.event_specific_data.materialization.asset_key
                                          for e in res.get_asset_materialization_events()]


def test_notebooks_load_any_version(stack, pipeline):
    from wdi.core import datasets as ds
    reg = pipeline["reg"]

    df = ds.load("dblp_unified")
    assert df.attrs["version"] == reg.official("prod/dblp_unified") and list(df["name"]) == ["Ada Lovelace"]
    assert df["paper_count"].dtype == "Int64" and len(df["works"][0]) == 4
    assert ds.load("dblp_unified", env="dev").attrs["version"] == reg.official("dev/dblp_unified")
    assert list(ds.load("dblp_unified", columns=["source_id", "orcid"]).columns) == ["source_id", "orcid"]
    assert ds.load("dblp_unified", nrows=0).empty

    versions = ds.versions("dblp_unified")
    assert len(versions) == 2 and versions["official"].sum() == 1 and set(versions["created_by"]) == {"tester"}
    other = versions.index[~versions["official"]][0]
    assert len(ds.load(other)) == 2 and versions.loc[other, "records"] == 2  # the min_ai_papers 1 version
    assert ds.load("dblp_unified", run=reg.get(other).run_id).attrs["version"] == other

    assert ds.load("overlap")["confirmed_by_orcid"] == 1  # a JSON object
    export = ds.load("openalex_export", columns=["id", "orcid"])  # a JSON array
    assert list(export["id"]) == ["https://openalex.org/A1", "https://openalex.org/A2"] and export.attrs["version"].startswith("prod/openalex")
    newest = reg.versions("prod/dblp_unified", 1)[0].id
    assert ds.load("dblp_unified", latest=True).attrs["version"] == newest
    assert list(ds.load("dblp_dump", "persons.json", env="dev")["dblp_id"]) == ["12/345"]
    overview = ds.datasets("dev")
    assert overview.loc["dev/dblp_dump", "files"] == ["dblp.xml.gz", "dblp.dtd", "persons.json"]
    assert overview.loc["dev/overlap", "official"] == reg.official("dev/overlap") and overview["kind"].eq("stage").all()
    assert ds.path("dblp_dump", "dblp.dtd").exists()
    with pytest.raises(ValueError, match="several files"):
        ds.load("dblp_dump")
    with pytest.raises(LookupError, match="no official version"):
        ds.load("openalex_works")
    assert list(ds.official("dev").index) == sorted(n for n in reg.all_official() if n.startswith("dev/"))
    assert "Comparison of `prod/dblp_unified`" in ds.compare(*versions.index).data


def test_works_refresh_records_its_input_and_resumes(stack, pipeline, monkeypatch):
    from test_openalex_works import FakeAPI

    from wdi.sources import openalex_works
    from wdi.pipeline import jobs
    from wdi.pipeline.assets import sources as assets_sources
    reg, store = pipeline["reg"], pipeline["store"]
    src = pipeline["datasets"]["prod/openalex_works"]
    job = jobs.refresh_job(src)
    monkeypatch.setattr(assets_sources, "CHUNK", 1)  # one saved part per author
    seed = reg.official("prod/openalex_export")
    cfg = {"max_works_per_author": 3, "requests_per_second": 1000.0}

    # the API fails at the second author: the first part is saved, no version is made
    api = FakeAPI(fail_on="A2")
    monkeypatch.setattr(openalex_works, "client_from_env", lambda c: api)
    res = run_job(job, cfg, ok=False)
    assert "API down at A2" in failure(res) and reg.versions("prod/openalex_works") == []

    # the restart continues: A1 comes from the saved part, only A2 is fetched
    api = FakeAPI()
    monkeypatch.setattr(openalex_works, "client_from_env", lambda c: api)
    run_job(job, cfg)
    assert {c["filter"] for c in api.calls} == {"author.id:A2"}
    v = reg.versions("prod/openalex_works")[0]
    assert v.inputs == {"prod/openalex_export": seed} and v.config["max_works_per_author"] == 3
    assert v.metrics["authors"] == 2 and v.metrics["works"] == 6 and v.origin["parts_resumed"] == 1
    assert v.origin["api_query"]["params"]["filter"] == "author.id:<author id>|<author id>"
    lines = [json.loads(line) for line in open(store.fetch(v, "works.jsonl"))]
    assert [line["author_id"] for line in lines] == ["A1", "A2"] and lines[0]["works"][0]["date"] == "2000-03-01"
    with gzip.open(store.fetch(v, "works_detail.jsonl.gz"), "rt") as f:  # joined from both saved detail parts
        raw = [json.loads(line) for line in f]
    assert [w["id"] for w in raw] == [f"https://openalex.org/WA{a}x{i}" for a in (1, 2) for i in range(4)]
    assert v.origin["sha256"]["works_detail.jsonl.gz"] == hashlib.sha256(
        store.fetch(v, "works_detail.jsonl.gz").read_bytes()).hexdigest()
    assert store.delete_prefix("refresh-state/prod/openalex_works") == 0  # saved parts are removed when done

    # openalex_unified runs without works until a works version is official, then again with them
    before = materialize(pipeline, ["prod/openalex_unified"])["prod/openalex_unified"]
    assert reg.get(before["version"]).inputs == {"prod/openalex_export": seed}
    run_job(pipeline["promote"], {"version": v.id})
    after = materialize(pipeline, ["prod/openalex_unified"])["prod/openalex_unified"]
    assert after["status"] == "computed" and reg.get(after["version"]).inputs["prod/openalex_works"] == v.id
    recs = {r["source_id"]: r for r in map(json.loads, open(store.fetch(reg.get(after["version"]), "openalex.jsonl")))}
    assert [w["title"] for w in recs["A1"]["works"]] == ["TWA1x0", "TWA1x1", "TWA1x2"]
    assert set(recs["A1"]["works"][0]) == {"title", "doi", "year", "venue"}  # the schema's work attributes

    # works fetched for another export version are refused
    run_job(pipeline["register"], {"dataset": "prod/openalex_export", "origin": "another export",
                                   "files": {"authors.json": str(stack["root"] / "in/other.json")}})
    run_job(pipeline["promote"], {"version": reg.versions("prod/openalex_export")[0].id})
    res = dg.materialize([pipeline["assets"]["prod/openalex_unified"]], raise_on_error=False)
    assert not res.success


def test_store_joins_big_parts_in_the_bucket(stack, pipeline, tmp_path):
    store = pipeline["store"]
    parts = [gzip.compress(b"a\n") + bytes(6 * 2 ** 20), gzip.compress(b"b\n")]  # S3: all but the last >= 5 MiB
    for i, data in enumerate(parts):
        (tmp_path / f"p{i}").write_bytes(data)
        store.upload(tmp_path / f"p{i}", f"concat-test/p{i}")
    assert store.concat(["concat-test/p0", "concat-test/p1"], "concat-test/all") == sum(map(len, parts))
    joined = store.download("concat-test/all", tmp_path / "all").read_bytes()
    assert joined == b"".join(parts) and store.sha256("concat-test/all") == hashlib.sha256(joined).hexdigest()
    store.delete_prefix("concat-test")


def test_recent_works_register_sample_and_translate_without_replacing_existing_assets(stack, pipeline):
    from test_recent_works import bundle
    reg, store = pipeline['reg'], pipeline['store']
    folder = stack['root'] / 'recent'
    folder.mkdir()
    authors, works, manifest = bundle(folder)
    # Set up a matching author source inside the isolated test registry.
    run_job(pipeline['register'], {'dataset': 'openalex_export', 'origin': 'recent test authors',
                                  'files': {'authors.json': str(authors)}})
    export = reg.versions('prod/openalex_export')[0]
    run_job(pipeline['promote'], {'version': export.id})
    before = {a: r['version_id'] for a, r in reg.all_official().items()}
    files = {'works.jsonl': str(works), 'manifest.json': str(manifest)}
    config = {'dataset': 'openalex_recent_works', 'origin': 'offline 10-year/50-work collection', 'files': files}
    assert 'requires input version ids' in failure(run_job(pipeline['register'], config, ok=False))
    bad = {**config, 'inputs': {'prod/openalex_export': 'prod/openalex_export@missing'}}
    assert 'does not exist' in failure(run_job(pipeline['register'], bad, ok=False))
    assert not reg.versions('prod/openalex_recent_works')
    config['inputs'] = {'prod/openalex_export': export.id}
    run_job(pipeline['register'], config)
    recent = reg.versions('prod/openalex_recent_works')[0]
    assert recent.inputs == {'prod/openalex_export': export.id}
    assert recent.metrics['authors'] == 2 and recent.metrics['works'] == 1
    assert recent.config['max_works'] == 50
    assert {a: r['version_id'] for a, r in reg.all_official().items()} == before

    # No new source is read until it is explicitly made official.
    skipped = materialize(pipeline, ['prod/openalex_recent_unified'])['prod/openalex_recent_unified']
    assert skipped['status'].startswith('skipped')
    run_job(pipeline['promote'], {'version': recent.id, 'with_inputs': False})
    made = materialize(pipeline, ['prod/openalex_recent_unified'])['prod/openalex_recent_unified']
    output = reg.get(made['version'])
    rows = list(map(json.loads, store.fetch(output, 'openalex_recent.jsonl').read_text().splitlines()))
    assert rows[0]['paper_count'] == 10 and len(rows[0]['works']) == 1
    assert rows[1]['works'] == []
    assert output.metrics['record_preview'][0]['recent_work_count'] == 1
    assert output.metrics['record_preview'][1]['works'] == []
    run_job(pipeline['promote'], {'version': output.id, 'with_inputs': False})
    assert store.head('unified/openalex_recent.jsonl')
    assert store.head('unified/openalex_recent_schema.json')
    assert {a: r['version_id'] for a, r in reg.all_official().items() if a in before} == before

    dev = materialize(pipeline, ['dev/openalex_export', 'dev/openalex_recent_works', 'dev/openalex_recent_unified'])
    assert dev['dev/openalex_recent_works']['authors'] == 2
    assert dev['dev/openalex_recent_unified']['records'] == 2
    assert dev['dev/openalex_recent_unified']['authors_without_recent_works'] == 1
    assert reg.get(dev['dev/openalex_recent_unified']['version']).inputs == {
        'dev/openalex_export': dev['dev/openalex_export']['version'],
        'dev/openalex_recent_works': dev['dev/openalex_recent_works']['version'],
    }


def test_orcid_refresh_fetches_the_seed_ids_resumes_and_makes_the_export(stack, pipeline, monkeypatch):
    from test_orcid_records import raw, work

    from wdi.sources import orcid_records
    from wdi.pipeline import jobs
    from wdi.pipeline.assets import sources as assets_sources
    reg, store, root = pipeline["reg"], pipeline["store"], stack["root"]
    ids = ["0000-0002-1825-0097", "0000-0001-5109-3700", "0000-0003-0000-0001"]
    (root / "in/orcid_seed.json").write_text(json.dumps(
        [oa("A1", "Ada Lovelace", orcid=f"https://orcid.org/{ids[0]}"), oa("A2", "Bob Byron"),
         oa("A3", "Cy Clone", orcid=ids[1]), oa("A4", "Ada L.", orcid=ids[0]), oa("A5", "Gone", orcid=ids[2])]))
    run_job(pipeline["register"], {"dataset": "openalex_export", "origin": "ORCID seed",
                                   "files": {"authors.json": str(root / "in/orcid_seed.json")}})
    seed = reg.versions("prod/openalex_export")[0].id
    run_job(pipeline["promote"], {"version": seed})

    class FakeClient:
        token, requests = None, 0

        def __init__(self, fail_on=None):
            self.fail_on, self.calls = fail_on, []

        def record(self, orcid):
            self.calls.append(orcid)
            if orcid == self.fail_on:
                raise RuntimeError(f"ORCID API down at {orcid}")
            if orcid == ids[2]:
                return 404, None
            return 200, raw(orcid, works=[work(f"Paper of {orcid}"), work("A data set", "data-set")])

    job = jobs.refresh_job(pipeline["datasets"]["prod/orcid_records"])
    monkeypatch.setattr(assets_sources, "ORCID_CHUNK", 1)  # one saved part per iD
    cfg = {"max_ids": 0, "requests_per_second": 1000.0, "parallel_requests": 2}

    # the API fails at the second iD: the first part is saved, no version is made
    monkeypatch.setattr(orcid_records, "client_from_env", lambda c: FakeClient(fail_on=ids[1]))
    assert f"ORCID API down at {ids[1]}" in failure(run_job(job, cfg, ok=False))
    assert reg.versions("prod/orcid_records") == []

    # the restart continues with the second iD
    api = FakeClient()
    monkeypatch.setattr(orcid_records, "client_from_env", lambda c: api)
    run_job(job, cfg)
    assert api.calls == ids[1:]
    v = reg.versions("prod/orcid_records")[0]
    assert v.inputs == {"prod/openalex_export": seed} and v.origin["parts_resumed"] == 1
    assert (v.metrics["seed_ids"], v.metrics["records"], v.metrics["missing"]) == (3, 2, 1)
    assert v.origin["missing"] == {ids[2]: 404}
    assert store.fetch(v, "orcid_ids.txt").read_text().split() == ids  # each iD once, in export order
    with gzip.open(store.fetch(v, "records.jsonl.gz"), "rt") as f:  # joined from the saved parts
        assert [json.loads(line)["orcid-identifier"]["path"] for line in f] == ids[:2]
    assert store.delete_prefix("refresh-state/prod/orcid_records") == 0

    # the export is made from the official records, with the works of the configured types
    export_job = jobs.refresh_job(pipeline["datasets"]["prod/orcid_export"])
    assert "has none yet" in failure(run_job(export_job, {"work_types": ["journal-article"]}, ok=False))
    run_job(pipeline["promote"], {"version": v.id})
    run_job(export_job, {"work_types": ["journal-article"]})
    e = reg.versions("prod/orcid_export")[0]
    assert e.inputs == {"prod/orcid_records": v.id} and e.metrics["researchers"] == 2 and e.metrics["works"] == 2
    researchers = json.loads(store.fetch(e, "orcid.json").read_text())
    assert [r["orcid"] for r in researchers] == ids[:2]
    assert researchers[0]["works"] == [{"title": f"Paper of {ids[0]}", "doi": "", "publication_year": 2020}]

    # orcid_unified reads it like a registered export
    run_job(pipeline["promote"], {"version": e.id})
    unified = materialize(pipeline, ["prod/orcid_unified"])["prod/orcid_unified"]
    assert unified["status"] == "computed" and unified["records"] == 2
    assert reg.get(unified["version"]).inputs == {"prod/orcid_export": e.id}
