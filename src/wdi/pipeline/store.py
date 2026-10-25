"""S3 storage of dataset versions, under the project prefix of the bucket:

  versions/<asset>/<version>/<file>         the files of a version (never changed once written)
  versions/<asset>/<version>/version.json   its record: config, inputs, git, metrics, origin
  versions/<asset>/<version>/code.diff      uncommitted changes of the code that made it, if any
  <published path>                          copy of the official version, e.g. unified/dblp.jsonl
  reports/<report>.md                       comparison reports
  refresh-state/<dataset>/<key>/            saved progress of an unfinished refresh (removed when it finishes)

Version files are cached in data/.versions/<asset>/<version>/ (immutable, so a cached file is valid).
"""

import json
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from wdi.pipeline.settings import Settings


def version_key(asset: str, version: str, name: str) -> str:
    return f"versions/{asset}/{version}/{name}"


class Store:
    def __init__(self, s: Settings, client=None):
        self.bucket, self.prefix, self.cache = s.s3_bucket, s.s3_prefix, s.data / ".versions"
        self.client = client or boto3.client(
            "s3", endpoint_url=s.s3_endpoint, region_name=s.s3_region,
            aws_access_key_id=s.s3_access_key, aws_secret_access_key=s.s3_secret_key,
            config=Config(retries={"max_attempts": 10, "mode": "standard"}))

    def _key(self, key: str) -> str:
        return f"{self.prefix}/{key}"

    def url(self, key: str) -> str:
        return f"s3://{self.bucket}/{self._key(key)}"

    def head(self, key: str) -> dict | None:
        try:
            return self.client.head_object(Bucket=self.bucket, Key=self._key(key))
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return None
            raise

    def upload(self, path: Path, key: str) -> None:
        self.client.upload_file(str(path), self.bucket, self._key(key))

    def download(self, key: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        self.client.download_file(self.bucket, self._key(key), str(part))
        part.rename(target)
        return target

    def copy(self, src_key: str, dst_key: str, absolute_src: bool = False) -> None:
        """Server-side copy (no download); absolute_src: src_key is a full key, not below the prefix."""
        src = src_key if absolute_src else self._key(src_key)
        self.client.copy({"Bucket": self.bucket, "Key": src}, self.bucket, self._key(dst_key))

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object below prefix/ (below the project prefix); returns how many."""
        n = 0
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket,
                                                                          Prefix=self._key(prefix.rstrip("/") + "/")):
            keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if keys:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": keys})
                n += len(keys)
        return n

    def put_text(self, key: str, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        self.client.put_object(Bucket=self.bucket, Key=self._key(key), Body=text.encode(), ContentType=content_type)

    def put_json(self, key: str, value) -> None:
        self.put_text(key, json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n", "application/json")

    def get_text(self, key: str) -> str:
        return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read().decode()

    def fetch(self, v, name: str) -> Path:
        """Local path of a file of a version (registry.Version), downloaded on first use."""
        target = self.cache / v.asset / v.dir / name
        if not target.exists():
            self.download(v.files[name]["key"], target)
        return target
