"""Which code made a version: commit, branch, uncommitted changes.

Only the paths that can change results count (CODE_PATHS); notes, notebooks or reports with uncommitted
changes do not make a run "dirty".
"""

import subprocess
from pathlib import Path

CODE_PATHS = ["src", "pyproject.toml", "uv.lock", "mappings"]


def git(repo: Path, *args: str) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def code_paths(repo: Path, paths=CODE_PATHS) -> list[str]:
    return [p for p in paths if (repo / p).exists()]


def provenance(repo: Path, paths=CODE_PATHS) -> tuple[dict, str]:
    """({commit, branch, dirty, changed_files}, diff text). Without git: dirty, no commit."""
    commit = git(repo, "rev-parse", "HEAD")
    if commit is None:
        return {"commit": None, "branch": None, "dirty": True, "changed_files": ["(no git repository)"]}, ""
    paths = code_paths(repo, paths)
    status = git(repo, "status", "--porcelain", "--untracked-files=all", "--", *paths) or ""
    changed = [line[3:] for line in status.splitlines()]
    diff = (git(repo, "diff", "HEAD", "--", *paths) or "") if changed else ""
    untracked = [line[3:] for line in status.splitlines() if line.startswith("??")]
    if untracked:
        diff += "".join(f"\n# untracked: {f}\n{(repo / f).read_text(errors='replace')}" for f in untracked
                        if (repo / f).is_file() and (repo / f).stat().st_size < 1_000_000)
    branch = (git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
    return {"commit": commit.strip(), "branch": branch, "dirty": bool(changed), "changed_files": changed}, diff


def file_provenance(repo: Path, path: str) -> dict:
    """Commit and state of one file (a MapForce mapping): committed and unchanged since HEAD?"""
    commit = (git(repo, "log", "-1", "--format=%H", "--", path) or "").strip() or None
    status = (git(repo, "status", "--porcelain", "--", path) or "").strip()
    return {"path": path, "commit": commit, "dirty": bool(status) or commit is None,
            "head": (git(repo, "rev-parse", "HEAD") or "").strip() or None}


def on_origin(repo: Path, commit: str) -> bool:
    """Is the commit in a remote branch (as of the last fetch/push)?"""
    return bool((git(repo, "branch", "-r", "--contains", commit) or "").strip())
