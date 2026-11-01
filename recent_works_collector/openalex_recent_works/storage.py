"""Portable manifests, atomic per-author commits and streaming combined JSON export."""

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator, TextIO

import ijson

from .api import CollectionError, Policy, request_parameters, validate_works


@contextmanager
def atomic_text(path: Path) -> Iterator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".partial-", suffix=".tmp", delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    temporary.replace(path)


def write_json(path: Path, value: object) -> None:
    with atomic_text(path) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def writer_lock(root: Path) -> Iterator[None]:
    """OS locks release on process exit, including crashes; no stale-PID recovery needed."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".collector.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("A collector is already using this local output folder") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError("A collector is already using this local output folder") from None
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_authors(path: Path) -> list[dict]:
    authors, seen = [], set()
    with path.open("rb") as stream:
        if not stream.read(4096).lstrip().startswith(b"["):
            raise ValueError("The author input must be a JSON array")
        stream.seek(0)
        for index, record in enumerate(ijson.items(stream, "item"), 1):
            if not isinstance(record, dict):
                raise ValueError(f"Invalid author object at position {index}")
            raw = record.get("id")
            match = re.fullmatch(r"(?:https://openalex\.org/)?(A\d+)", raw) if isinstance(raw, str) else None
            if not match:
                raise ValueError(f"Invalid OpenAlex author ID at position {index}")
            identifier = match.group(1)
            if identifier in seen:
                raise ValueError(f"Duplicate author ID at position {index}")
            seen.add(identifier)
            authors.append({"index": index, "id": f"https://openalex.org/{identifier}",
                            "display_name": record.get("display_name") or "",
                            "orcid": record.get("orcid")})
    if not authors:
        raise ValueError("The author input contains no author records")
    return authors


class Collection:
    def __init__(self, root: Path, manifest: dict, authors: list[dict], policy: Policy) -> None:
        self.root, self.manifest, self.authors, self.policy = root, manifest, authors, policy

    @classmethod
    def open(
        cls, root: Path, authors_path: Path | None = None, *, as_of: date | None = None,
        years: int | None = None, max_works: int | None = None,
    ) -> "Collection":
        manifest_path, index_path = root / "manifest.json", root / "author_index.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("schema_version") != 1:
                raise ValueError("Unsupported collection manifest version")
            saved = manifest["policy"]
            policy = Policy(as_of or date.fromisoformat(saved["as_of"]),
                            years if years is not None else saved["years"],
                            max_works if max_works is not None else saved["max_works"])
            if policy.to_dict() != saved:
                raise ValueError("Collection settings differ; use the original settings or a new output folder")
            if not index_path.is_file() or sha256_file(index_path) != manifest["index_sha256"]:
                raise ValueError("Author index is missing or changed; copy the complete collection folder")
            if authors_path is not None and sha256_file(authors_path) != manifest["source_sha256"]:
                raise ValueError("The supplied input differs from the original author file")
            authors = json.loads(index_path.read_text(encoding="utf-8"))
            if len(authors) != manifest["author_count"]:
                raise ValueError("Author index count does not match its manifest")
            return cls(root, manifest, authors, policy)

        if any((root / "authors").glob("*.json")):
            raise ValueError("Results exist without a manifest; copy the complete collection folder")
        if authors_path is None or not authors_path.is_file():
            raise ValueError("Supply --authors PATH on the first run; resuming needs only the collection folder")
        policy = Policy(as_of or date.today(), years if years is not None else 10,
                        max_works if max_works is not None else 50)
        authors = read_authors(authors_path)
        source_hash = sha256_file(authors_path)
        write_json(index_path, authors)
        index_hash = sha256_file(index_path)
        identity = {"schema_version": 1, "source_sha256": source_hash,
                    "index_sha256": index_hash, "policy": policy.to_dict()}
        manifest = {
            **identity,
            "collection_id": hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
            "created_at": datetime.now(timezone.utc).isoformat(), "author_count": len(authors),
            "source_filename": authors_path.name,
        }
        write_json(manifest_path, manifest)
        return cls(root, manifest, authors, policy)

    def completed(self) -> set[str]:
        done = set()
        for author in self.authors:
            short_id = author["id"].split("/")[-1]
            path = self.root / "authors" / f"{short_id}.json"
            if not path.is_file():
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError):
                continue  # A truncated/copied file remains pending and can be refetched.
            if not isinstance(record, dict):
                continue
            if record.get("collection_id") != self.manifest["collection_id"]:
                raise ValueError(f"{short_id}.json belongs to a different collection")
            if record.get("id") != author["id"] or record.get("author_index") != author["index"]:
                raise ValueError(f"{short_id}.json does not match the saved author index")
            try:
                works = validate_works(record["works"], self.policy)
                datetime.fromisoformat(record["fetched_at"])
                if record["recent_works_count"] != len(works):
                    continue
            except (KeyError, TypeError, ValueError, CollectionError):
                continue
            done.add(short_id)
        return done

    def save(self, author: dict, payload: dict) -> None:
        identifier = author["id"].split("/")[-1]
        works = validate_works(payload["works"], self.policy)
        expected_request = request_parameters(identifier, self.policy)
        if payload["source_request"] != expected_request:
            raise CollectionError("Response request settings do not match the collection policy")
        record = {
            "schema_version": 1, "collection_id": self.manifest["collection_id"],
            "author_index": author["index"], "id": author["id"],
            "display_name": author["display_name"], "orcid": author["orcid"],
            "collection_from_date": self.policy.from_date.isoformat(),
            "collection_as_of": self.policy.as_of.isoformat(), "recent_works_count": len(works),
            "total_matching_recent_works": payload.get("total_matching_recent_works"),
            "fetched_at": payload["fetched_at"], "source_request": expected_request, "works": works,
        }
        write_json(self.root / "authors" / f"{identifier}.json", record)
        error_path = self.root / "errors" / f"{identifier}.json"
        if error_path.is_file():
            try:
                previous = json.loads(error_path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError):
                previous = {}
            if not isinstance(previous, dict):
                previous = {}
            write_json(error_path, {**previous, "resolved": True, "resolved_at": record["fetched_at"]})

    def save_error(self, author: dict, message: str) -> None:
        identifier = author["id"].split("/")[-1]
        write_json(self.root / "errors" / f"{identifier}.json", {
            "id": author["id"], "author_index": author["index"], "error": message,
            "resolved": False, "last_attempt_at": datetime.now(timezone.utc).isoformat(),
        })

    def export(self, completed: set[str]) -> None:
        with atomic_text(self.root / "authors_with_recent_works.json") as stream:
            stream.write("[\n")
            separator = ""
            for author in self.authors:
                identifier = author["id"].split("/")[-1]
                if identifier in completed:
                    stream.write(separator)
                    stream.write((self.root / "authors" / f"{identifier}.json").read_text(encoding="utf-8").strip())
                    separator = ",\n"
            stream.write("\n]\n")
