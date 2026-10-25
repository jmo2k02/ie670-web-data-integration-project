import copy
import gzip
import hashlib
import json

import pytest
from botocore.exceptions import ClientError

from wdi import pipeline
from wdi.config import CONFIG
from wdi.s3 import Bucket, endpoint_url

from test_pipeline import DBLP_XML, oa


class FakeS3:
    """The few boto3 S3 client calls Bucket uses, on a dict."""

    def __init__(self):
        self.objects = {}

    def _get(self, key):
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return self.objects[key]

    def head_object(self, Bucket, Key):
        return {"ETag": f'"{hashlib.md5(self._get(Key)).hexdigest()}"'}

    def get_object(self, Bucket, Key):
        return {"Body": type("Body", (), {"read": lambda _: self._get(Key)})()}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body

    def upload_file(self, path, bucket, key):
        self.objects[key] = open(path, "rb").read()

    def download_file(self, bucket, key, path):
        open(path, "wb").write(self._get(key))


def stages(export="export.json", min_ai_papers=3):
    config = copy.deepcopy(CONFIG)
    config["openalex"]["export"], config["dblp"]["min_ai_papers"] = export, min_ai_papers
    return pipeline.stages(config)


@pytest.fixture
def setup(tmp_path):
    s3 = FakeS3()
    local = tmp_path / "data"
    (local / "dblp").mkdir(parents=True)
    (local / "dblp/dblp.xml.gz").write_bytes(gzip.compress(DBLP_XML.encode()))
    (local / "dblp/dblp.dtd").write_text("")
    (local / "openalex").mkdir()
    (local / "openalex/export.json").write_text(json.dumps([oa("A1", "Ada Lovelace", orcid="https://orcid.org/0000-0002-1825-0097")]))
    return s3, local, lambda: Bucket(s3, "b", "proj", local)


def test_endpoint_url():
    assert endpoint_url("nbg1.example.com") == "https://nbg1.example.com"
    assert endpoint_url("http://127.0.0.1:9000") == "http://127.0.0.1:9000"


def test_first_run_uploads_inputs_and_outputs(setup):
    s3, local, bucket = setup
    done = pipeline.run(bucket(), stages())
    assert done == {"dblp": "ran", "openalex": "ran", "overlap": "ran"}
    assert {"proj/dblp/dblp.xml.gz", "proj/openalex/export.json", "proj/unified/dblp.jsonl",
            "proj/unified/openalex.jsonl", "proj/overlap/dblp__openalex.json", "proj/manifests/overlap.json"} <= set(s3.objects)
    assert json.loads(s3.objects["proj/overlap/dblp__openalex.json"])["confirmed_by_orcid"] == 1


def test_unchanged_pipeline_is_skipped_and_changes_rerun(setup):
    s3, local, bucket = setup
    pipeline.run(bucket(), stages())
    assert set(pipeline.run(bucket(), stages()).values()) == {"skipped"}

    # a changed config.yaml value reruns its stage; the overlap reruns only if the stage's output changed
    done = pipeline.run(bucket(), stages(min_ai_papers=1))
    assert done == {"dblp": "ran", "openalex": "skipped", "overlap": "ran"}

    # a new input in the bucket reruns the stage, and the outputs are downloaded on --pull
    s3.objects["proj/openalex/export.json"] = json.dumps([oa("A2", "Bob Byron")]).encode()
    done = pipeline.run(bucket(), stages(min_ai_papers=1), force={"dblp"})
    assert done == {"dblp": "ran", "openalex": "ran", "overlap": "ran"}


def test_pull_downloads_outputs_on_a_fresh_machine(setup, tmp_path):
    s3, local, bucket = setup
    pipeline.run(bucket(), stages())
    fresh = tmp_path / "fresh"  # a teammate with an empty data/ folder
    done = pipeline.run(Bucket(s3, "b", "proj", fresh), stages(), pull=True)
    assert set(done.values()) == {"skipped"}
    assert (fresh / "overlap/dblp__openalex.json").read_bytes() == s3.objects["proj/overlap/dblp__openalex.json"]
    assert not (fresh / "dblp/dblp.xml.gz").exists()  # inputs of skipped stages are not downloaded


def test_missing_input_fails_clearly(setup):
    s3, local, bucket = setup
    with pytest.raises(SystemExit, match="openalex/nope.json"):
        pipeline.run(bucket(), stages("nope.json"))
