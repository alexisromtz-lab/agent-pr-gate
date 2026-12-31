"""Small, read-only git helpers used by the gate. No network, no writes."""

from __future__ import annotations

import subprocess


def _run(repo: str, *args: str, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=text,
        check=False,
    )


def is_git_repo(repo: str) -> bool:
    result = _run(repo, "rev-parse", "--is-inside-work-tree")
    return result.returncode == 0 and result.stdout.strip() == "true"


def resolve_commit(repo: str, ref: str) -> str | None:
    """Resolve a ref to a full commit sha, or None if it does not exist."""
    if not ref or ref.startswith("-"):
        return None
    result = _run(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def merge_base(repo: str, left: str, right: str) -> str | None:
    result = _run(repo, "merge-base", left, right)
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def changed_paths(repo: str, base: str, head: str) -> list[str]:
    """Paths added, copied, modified or renamed between base and head."""
    result = _run(
        repo,
        "-c",
        "core.quotepath=false",
        "diff",
        "--name-only",
        "-z",
        "--diff-filter=ACMR",
        "-M",
        base,
        head,
        "--",
        ".",
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git diff failed")
    paths = {part for part in result.stdout.split("\0") if part}
    return sorted(paths)


def show_bytes(repo: str, commit: str, path: str) -> bytes | None:
    """Read a blob at a commit without touching the working tree."""
    result = subprocess.run(
        ["git", "-C", repo, "show", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout
