"""The whole pipeline, with the S3 bucket as the shared data folder (`docker compose up` runs it).

Three stages, each reading its inputs from the bucket and writing its outputs back:

  dblp      dblp/dblp.xml.gz, dblp/dblp.dtd       -> unified/dblp.jsonl, dblp_profile.json, schema.json
  openalex  openalex/<export>                     -> unified/openalex.jsonl, openalex_profile.json
  overlap   unified/dblp.jsonl, openalex.jsonl    -> overlap/dblp__openalex.json

A stage is skipped when its fingerprint (ETags of the inputs, hash of its code, its config.yaml section)
equals the one in manifests/<stage>.json from the last run, so an unchanged pipeline costs a few
HEAD requests. An input missing from the bucket is uploaded from data/ (the DBLP dump is first
downloaded from dblp.org if it is not there either). Files are cached in data/ and only downloaded
when a stage has to run, or with --pull.

    uv run wdi-pipeline                     # uses the S3_* variables (from .env)
    uv run wdi-pipeline --pull              # also download all outputs to data/
    uv run wdi-pipeline --force overlap     # rerun a stage even if nothing changed
"""

import argparse
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from wdi import ROOT, dblp, openalex, overlap
from wdi.config import CONFIG
from wdi.s3 import Bucket
from wdi.schema import print_profile

CODE = Path(__file__).parent


@dataclass
class Stage:
    name: str
    inputs: list[str]
    outputs: list[str]
    code: list[str]  # files in src/wdi/ whose change reruns the stage
    params: dict
    run: Callable[[Bucket], None]


def stages(config: dict = CONFIG) -> list[Stage]:
    """The stages with the parameters of config.yaml; a stage's fingerprint covers its whole section."""
    min_ai_papers, export = config["dblp"]["min_ai_papers"], config["openalex"]["export"]
    def run_dblp(b: Bucket) -> None:
        print_profile(dblp.convert(b.path("dblp/dblp.xml.gz"), min_ai_papers, out_dir=b.path("unified")))

    def run_openalex(b: Bucket) -> None:
        print_profile(openalex.convert(b.path(f"openalex/{export}"), config["openalex"]["min_ai_share"], out_dir=b.path("unified")))

    def run_overlap(b: Bucket) -> None:
        res, _ = overlap.write(b.path("unified/dblp.jsonl"), b.path("unified/openalex.jsonl"), b.path("overlap"))
        print(f"  confirmed by ORCID iD {res['confirmed_by_orcid']:,}, estimated overlap {res['estimated_overlap']}")

    return [
        Stage("dblp", ["dblp/dblp.xml.gz", "dblp/dblp.dtd"],
              ["unified/dblp.jsonl", "unified/dblp_profile.json", "unified/schema.json"],
              ["dblp.py", "schema.py"], config["dblp"], run_dblp),
        Stage("openalex", [f"openalex/{export}"],
              ["unified/openalex.jsonl", "unified/openalex_profile.json"],
              ["openalex.py", "schema.py"], config["openalex"], run_openalex),
        Stage("overlap", ["unified/dblp.jsonl", "unified/openalex.jsonl"], ["overlap/dblp__openalex.json"],
              ["overlap.py"], config["overlap"], run_overlap),
    ]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_input(b: Bucket, key: str) -> str:
    """ETag of the input in the bucket; uploads it from data/ first if the bucket does not have it."""
    if etag := b.etag(key):
        return etag
    if not b.path(key).exists() and key.startswith("dblp/"):
        dblp.download(b.path("dblp"))
    if not b.path(key).exists():
        raise SystemExit(f"input missing: neither {b.url(key)} nor data/{key} exists")
    print(f"  {key} is not in the bucket yet, uploading the local copy")
    return b.upload(key)


def run(b: Bucket, stage_list: list[Stage], force: set[str] = frozenset(), pull: bool = False) -> dict[str, str]:
    """Run the stages in order; returns {stage: "ran" | "skipped"}."""
    done = {}
    for st in stage_list:
        print(f"\n[{st.name}]", flush=True)
        inputs = {k: ensure_input(b, k) for k in st.inputs}
        code = {f: sha256(CODE / f) for f in st.code}
        fingerprint = hashlib.sha256(json.dumps({"inputs": inputs, "code": code, "params": st.params},
                                                sort_keys=True).encode()).hexdigest()
        manifest = b.get_json(f"manifests/{st.name}.json")
        if (st.name not in force and manifest and manifest["fingerprint"] == fingerprint
                and all(b.etag(o) for o in st.outputs)):
            print(f"  up to date (last run {manifest['finished']}), skipped")
            done[st.name] = "skipped"
        else:
            for k in st.inputs:
                b.download(k)
            t0 = time.time()
            st.run(b)
            outputs = {o: b.upload(o) for o in st.outputs}
            b.put_json(f"manifests/{st.name}.json", {
                "stage": st.name, "fingerprint": fingerprint, "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
                "runtime_seconds": round(time.time() - t0), "inputs": inputs, "code": code, "params": st.params,
                "outputs": outputs})
            done[st.name] = "ran"
        if pull:
            for o in st.outputs:
                b.download(o)
    return done


def main() -> None:
    load_dotenv(ROOT / ".env")  # for `uv run`; in Docker, compose passes the variables
    ap = argparse.ArgumentParser(description="Run DBLP -> OpenAlex -> overlap against the S3 bucket")
    ap.add_argument("--force", nargs="*", metavar="STAGE",
                    help="rerun these stages (all if none given) even if nothing changed")
    ap.add_argument("--pull", action="store_true", help="download all outputs to data/ (dblp.jsonl is 1.1 GB)")
    args = ap.parse_args()

    stage_list = stages()
    force = set() if args.force is None else set(args.force or (s.name for s in stage_list))
    b = Bucket.from_env()
    print(f"bucket: {b.url('')}  local: {b.local}")
    done = run(b, stage_list, force, args.pull)
    print("\n" + ", ".join(f"{k} {v}" for k, v in done.items()))


if __name__ == "__main__":
    main()
