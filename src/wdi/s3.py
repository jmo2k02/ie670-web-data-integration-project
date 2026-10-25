"""The project's folder in an S3-compatible bucket, mirrored by the local data folder.

The key of a file is its path relative to data/ (DATA), below the prefix S3_PREFIX:
data/unified/dblp.jsonl <-> s3://<S3_BUCKET_NAME>/<S3_PREFIX>/unified/dblp.jsonl.
Connection settings come from the environment (see .env.example).
"""

import json
import os
from pathlib import Path

from wdi import DATA

SYNC_STATE = ".s3_sync.json"  # in DATA: the ETag of each downloaded or uploaded file, to skip unchanged ones


def endpoint_url(endpoint: str) -> str:
    return endpoint if endpoint.startswith(("http://", "https://")) else f"https://{endpoint}"


class Bucket:
    def __init__(self, client, bucket: str, prefix: str, local: Path = DATA):
        self.client, self.bucket, self.prefix, self.local = client, bucket, prefix.strip("/"), local
        self.state_path = local / SYNC_STATE
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    @classmethod
    def from_env(cls, local: Path = DATA) -> "Bucket":
        import boto3
        from botocore.config import Config

        missing = [v for v in ("S3_BUCKET_NAME", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_ENDPOINT")
                   if not os.environ.get(v)]
        if missing:
            raise SystemExit(f"missing S3 settings: {', '.join(missing)} (copy .env.example to .env and fill it in)")
        client = boto3.client(
            "s3", endpoint_url=endpoint_url(os.environ["S3_ENDPOINT"]), region_name=os.environ.get("S3_REGION"),
            aws_access_key_id=os.environ["S3_ACCESS_KEY_ID"], aws_secret_access_key=os.environ["S3_SECRET_ACCESS_KEY"],
            config=Config(retries={"max_attempts": 10, "mode": "standard"}))
        return cls(client, os.environ["S3_BUCKET_NAME"], os.environ.get("S3_PREFIX", "ie670-wdi"), local)

    def url(self, key: str) -> str:
        return f"s3://{self.bucket}/{self.prefix}/{key}"

    def path(self, key: str) -> Path:
        return self.local / key

    def etag(self, key: str) -> str | None:
        """ETag of the object, None if it does not exist."""
        from botocore.exceptions import ClientError

        try:
            return self.client.head_object(Bucket=self.bucket, Key=f"{self.prefix}/{key}")["ETag"].strip('"')
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def download(self, key: str) -> Path:
        """Download the object to data/<key>, unless the local copy is already this version."""
        target, etag = self.path(key), self.etag(key)
        if etag is None:
            raise FileNotFoundError(self.url(key))
        if target.exists() and self.state.get(key) == etag:
            return target
        print(f"  download {self.url(key)}", flush=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        self.client.download_file(self.bucket, f"{self.prefix}/{key}", str(part))
        part.rename(target)
        self._remember(key, etag)
        return target

    def upload(self, key: str) -> str:
        print(f"  upload   {self.url(key)}", flush=True)
        self.client.upload_file(str(self.path(key)), self.bucket, f"{self.prefix}/{key}")
        etag = self.etag(key)
        self._remember(key, etag)
        return etag

    def get_json(self, key: str) -> dict | None:
        from botocore.exceptions import ClientError

        try:
            body = self.client.get_object(Bucket=self.bucket, Key=f"{self.prefix}/{key}")["Body"].read()
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return json.loads(body)

    def put_json(self, key: str, value: dict) -> None:
        self.client.put_object(Bucket=self.bucket, Key=f"{self.prefix}/{key}", ContentType="application/json",
                               Body=(json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode())

    def _remember(self, key: str, etag: str) -> None:
        self.state[key] = etag
        self.local.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=2, sort_keys=True) + "\n")
