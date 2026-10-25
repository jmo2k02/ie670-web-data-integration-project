"""The pipeline machinery end to end against the local test stack (compose.test.yaml):
S3 (SeaweedFS) on 127.0.0.1:59000, Postgres on 127.0.0.1:55432.

    docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test up -d --build --wait
    uv run pytest tests/test_orchestration.py
"""

import gzip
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
    from wdi.pipeline import settings, stages
    settings.settings.cache_clear()
    stages.env.cache_clear()

    (root / "in").mkdir()
    (root / "in/dblp.xml.gz").write_bytes(gzip.compress(DBLP_XML.encode()))
    (root / "in/dblp.dtd").write_text("")
    (root / "in/authors.json").write_text(json.dumps([oa("A1", "Ada Lovelace", orcid="https://orcid.org/0000-0002-1825-0097"),
                                                       oa("A2", "Bob Byron")]))
    (root / "in/other.json").write_text(json.dumps([oa("A9", "Other Person")]))
    yield {"root": root, "repo": repo, "tag": tag}
    mp.undo()
    settings.settings.cache_clear()
    stages.env.cache_clear()


@pytest.fixture(scope="module")
def pipeline(stack):
    from wdi.pipeline import definitions, jobs
    from wdi.pipeline.assets import SOURCES, STAGES
    from wdi.pipeline.stages import env, stage_asset
    ds = definitions.DATASETS
    return {
        "assets": {s.name: stage_asset(s) for s in STAGES},
        "register": jobs.register_job({s.name: s for s in SOURCES}),
        "promote": jobs.promote_job(ds), "compare": jobs.compare_job(ds), "datasets": ds,
        "store": env()[0], "reg": env()[1],
    }


def materialize(p, names, config=None):
    res = dg.materialize([p["assets"][n] for n in names],
                         run_config={"ops": {n: {"config": c} for n, c in (config or {}).items()}})
    assert res.success
    return {n: {k: v.value for k, v in res.asset_materializations_for_node(n)[0].metadata.items()} for n in names}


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
    res = dg.materialize([p["assets"]["dblp_unified"]], raise_on_error=False)
    assert not res.success

    # register the sources and promote them (sources need no committed code)
    run_job(p["register"], {"dataset": "dblp_dump", "origin": "test dump",
                            "files": {"dblp.xml.gz": str(root / "in/dblp.xml.gz"), "dblp.dtd": str(root / "in/dblp.dtd")}})
    run_job(p["register"], {"dataset": "openalex_export", "origin": "test export",
                            "files": {"authors.json": str(root / "in/authors.json")}})
    run_job(p["register"], {"dataset": "openalex_export", "origin": "same file again",
                            "files": {"authors.json": str(root / "in/authors.json")}})
    assert len(reg.versions("openalex_export")) == 1  # identical content is not stored twice
    for src in ("dblp_dump", "openalex_export"):
        run_job(p["promote"], {"version": reg.versions(src)[0].id})

    # first run computes everything
    all3 = ["dblp_unified", "openalex_unified", "overlap"]
    m1 = materialize(p, all3)
    assert all(m1[n]["status"] == "computed" for n in all3)
    assert m1["overlap"]["confirmed_by_orcid"] == 1 and m1["dblp_unified"]["records"] == 1
    v1 = {n: m1[n]["version"] for n in all3}
    assert reg.get(v1["overlap"]).inputs == {"dblp_unified": v1["dblp_unified"], "openalex_unified": v1["openalex_unified"]}
    assert reg.get(v1["dblp_unified"]).git["commit"] and not reg.get(v1["dblp_unified"]).git["dirty"]

    # an unchanged second run reuses all three versions
    m2 = materialize(p, all3)
    assert all(m2[n]["status"].startswith("reused") and m2[n]["version"] == v1[n] for n in all3)

    # a config change reruns its stage and, through the new input version, the overlap
    m3 = materialize(p, all3, {"dblp_unified": {"min_ai_papers": 1}})
    assert m3["dblp_unified"]["status"] == "computed" and m3["dblp_unified"]["records"] == 2
    assert m3["openalex_unified"]["status"].startswith("reused")
    assert m3["overlap"]["status"] == "computed"
    assert reg.get(m3["dblp_unified"]["version"]).config["min_ai_papers"] == 1

    # force recomputes anyway
    m4 = materialize(p, ["openalex_unified"], {"openalex_unified": {"force": True}})
    assert m4["openalex_unified"]["status"] == "computed" and m4["openalex_unified"]["version"] != v1["openalex_unified"]

    # promote the first overlap with its inputs: all three official, published copies in the bucket
    run_job(p["promote"], {"version": v1["overlap"]})
    assert {a: r["version_id"] for a, r in reg.all_official().items() if a in all3} == v1
    assert store.head("unified/dblp.jsonl") and store.head("overlap/dblp__openalex.json")
    assert reg.promotions("overlap")[0]["promoted_by"] == "tester"

    # a stage alone reads the official versions of its inputs
    m5 = materialize(p, ["overlap"])
    assert m5["overlap"]["version"] == v1["overlap"]

    # compare: config difference, metric deltas, records only in one version
    res = run_job(p["compare"], {"versions": [v1["dblp_unified"], m3["dblp_unified"]["version"]]})
    md = next(e for e in res.all_events if e.event_type_value == "ASSET_MATERIALIZATION")
    text = md.event_specific_data.materialization.metadata["report"].value
    assert "`min_ai_papers` | 3 | 1" in text and "`records` | 1 | 2 (+1)" in text
    assert "only in " + m3["dblp_unified"]["version"] + " | 1" in text and "Bob Byron" in text


def test_uncommitted_code_is_never_reused_or_promoted(stack, pipeline):
    p, repo = pipeline, stack["repo"]
    (repo / "src/code.py").write_text("x = 2\n")
    try:
        a = materialize(p, ["openalex_unified"])["openalex_unified"]
        b = materialize(p, ["openalex_unified"])["openalex_unified"]
        assert a["status"] == b["status"] == "computed" and a["version"] != b["version"]
        v = p["reg"].get(a["version"])
        assert v.git["dirty"] and not v.reusable and "x = 2" in p["store"].get_text(
            f"versions/openalex_unified/{v.dir}/code.diff")
        res = run_job(p["promote"], {"version": v.id}, ok=False)
        assert "uncommitted code" in failure(res)
    finally:
        sh("git", "checkout", "src/code.py", cwd=repo)


def test_promotion_needs_a_pushed_commit(stack, pipeline):
    p, repo = pipeline, stack["repo"]
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "local", cwd=repo)
    v = materialize(p, ["openalex_unified"], {"openalex_unified": {"force": True}})["openalex_unified"]["version"]
    res = run_job(p["promote"], {"version": v}, ok=False)
    assert "not on origin" in failure(res)
    sh("git", "push", "-q", "origin", "main", cwd=repo)
    run_job(p["promote"], {"version": v})
    assert p["reg"].official("openalex_unified") == v


def test_pull_writes_official_versions_to_data(stack, pipeline):
    from wdi.pipeline.jobs import pull
    files = pull(pipeline["datasets"], log=lambda *_: None)
    data = stack["root"] / "data"
    assert (data / "unified/dblp.jsonl").exists() and (data / "overlap/dblp__openalex.json").exists()
    assert data / "unified/dblp.jsonl" in files
    assert pull(pipeline["datasets"], log=lambda *_: None) == []  # up to date: nothing downloaded again


def test_works_refresh_records_its_input_and_resumes(stack, pipeline, monkeypatch):
    from test_openalex_works import FakeAPI

    from wdi import openalex_works
    from wdi.pipeline import assets, jobs
    from wdi.pipeline.assets import SOURCES
    reg, store = pipeline["reg"], pipeline["store"]
    src = next(s for s in SOURCES if s.name == "openalex_works")
    job = jobs.refresh_job(src)
    monkeypatch.setattr(assets, "CHUNK", 1)  # one saved part per author
    seed = reg.official("openalex_export")
    cfg = {"max_works_per_author": 3, "requests_per_second": 1000.0}

    # the API fails at the second author: the first part is saved, no version is made
    api = FakeAPI(fail_on="A2")
    monkeypatch.setattr(openalex_works, "client_from_env", lambda c: api)
    res = run_job(job, cfg, ok=False)
    assert "API down at A2" in failure(res) and reg.versions("openalex_works") == []

    # the restart continues: A1 comes from the saved part, only A2 is fetched
    api = FakeAPI()
    monkeypatch.setattr(openalex_works, "client_from_env", lambda c: api)
    run_job(job, cfg)
    assert {c["filter"] for c in api.calls} == {"author.id:A2"}
    v = reg.versions("openalex_works")[0]
    assert v.inputs == {"openalex_export": seed} and v.config["max_works_per_author"] == 3
    assert v.metrics["authors"] == 2 and v.metrics["works"] == 6 and v.origin["parts_resumed"] == 1
    assert v.origin["api_query"]["params"]["filter"] == "author.id:<author id>|<author id>"
    lines = [json.loads(line) for line in open(store.fetch(v, "works.jsonl"))]
    assert [line["author_id"] for line in lines] == ["A1", "A2"]
    assert store.delete_prefix("refresh-state/openalex_works") == 0  # saved parts are removed when done

    # openalex_unified runs without works until a works version is official, then again with them
    before = materialize(pipeline, ["openalex_unified"])["openalex_unified"]
    assert reg.get(before["version"]).inputs == {"openalex_export": seed}
    run_job(pipeline["promote"], {"version": v.id})
    after = materialize(pipeline, ["openalex_unified"])["openalex_unified"]
    assert after["status"] == "computed" and reg.get(after["version"]).inputs["openalex_works"] == v.id
    recs = {r["source_id"]: r for r in map(json.loads, open(store.fetch(reg.get(after["version"]), "openalex.jsonl")))}
    assert [w["title"] for w in recs["A1"]["works"]] == ["TWA1x0", "TWA1x1", "TWA1x2"]
    assert set(recs["A1"]["works"][0]) == {"title", "doi", "year", "venue"}  # the schema's work attributes

    # works fetched for another export version are refused
    run_job(pipeline["register"], {"dataset": "openalex_export", "origin": "another export",
                                   "files": {"authors.json": str(stack["root"] / "in/other.json")}})
    run_job(pipeline["promote"], {"version": reg.versions("openalex_export")[0].id})
    res = dg.materialize([pipeline["assets"]["openalex_unified"]], raise_on_error=False)
    assert not res.success
