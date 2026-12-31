"""Orchestrate the two integrity checks and return one deterministic result."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from . import __version__
from .gitutil import changed_paths, is_git_repo, merge_base, resolve_commit, show_bytes

SCHEMA = "agent-pr-gate/1"

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "site-packages",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".eggs",
        "build",
        "dist",
    }
)

TEST_DIRS = frozenset({"test", "tests"})


class GateError(Exception):
    """An error that maps to a deterministic CLI exit code."""

    def __init__(self, message: str, rc: int = 2):
        super().__init__(message)
        self.rc = rc


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    return env


def _run_module(module: str, args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=_child_env(),
    )


def _status(rc: int) -> str:
    return {0: "clean", 1: "blocked", 2: "error", 3: "partial"}.get(rc, "error")


def _normal_parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts[:-1]


def _candidate(path: str, prefix: str | None, *, include_tests: bool, excludes: set[str]) -> bool:
    if not path.endswith(".py"):
        return False
    if prefix is not None and path != prefix and not path.startswith(prefix + "/"):
        return False
    dirs = _normal_parts(path)
    if any(part in EXCLUDED_DIRS for part in dirs):
        return False
    if any(part in excludes for part in dirs):
        return False
    if not include_tests and any(part in TEST_DIRS for part in dirs):
        return False
    return True


def _parse_report(stdout: str) -> dict | None:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _fail_open_changed(
    repo: str,
    head_sha: str,
    merge_sha: str,
    prefix: str | None,
    *,
    strict: bool,
    include_tests: bool,
    excludes: list[str],
) -> dict:
    try:
        paths = changed_paths(repo, merge_sha, head_sha)
    except RuntimeError as exc:
        return {"status": "error", "rc": 2, "targets": [], "report": None, "message": str(exc)}
    exclude_set = set(excludes)
    candidates = [
        path
        for path in paths
        if _candidate(path, prefix, include_tests=include_tests, excludes=exclude_set)
    ]
    if not candidates:
        message = (
            "no changed Python files"
            if include_tests
            else "no changed production Python files"
        )
        return {"status": "not_applicable", "rc": 0, "targets": [], "report": None, "message": message}

    with tempfile.TemporaryDirectory(prefix="agent-pr-gate-") as tmp:
        copied = 0
        for path in candidates:
            # git paths are repository-relative and cannot escape the temp root.
            if path.startswith("/") or ".." in PurePosixPath(path).parts:
                continue
            data = show_bytes(repo, head_sha, path)
            if data is None:
                continue
            dest = Path(tmp) / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            copied += 1
        if copied == 0:
            return {
                "status": "error",
                "rc": 2,
                "targets": [],
                "report": None,
                "message": "changed Python files could not be read from the head commit",
            }
        args = [tmp, "--json"]
        if strict:
            args.append("--strict")
        if include_tests:
            args.append("--include-tests")
        for exclude in excludes:
            args.extend(["--exclude", exclude])
        proc = _run_module("fail_open_ast_audit.cli", args)
        if proc.returncode not in (0, 1, 2, 3):
            err = (proc.stderr.strip() or f"fail-open-audit exited {proc.returncode}").replace(
                tmp, "<changed-files>"
            )
            return {
                "status": "error",
                "rc": 2,
                "targets": candidates,
                "report": None,
                "message": err[:500],
            }
        report = _parse_report(proc.stdout)
        if report is None:
            err = (proc.stderr.strip() or "fail-open-audit did not return JSON").replace(
                tmp, "<changed-files>"
            )
            return {
                "status": "error",
                "rc": 2,
                "targets": candidates,
                "report": None,
                "message": err[:500],
            }
        report["root"] = "<pr-changed-files>"
        rc = proc.returncode
        if rc == 2 and report.get("unparsed"):
            return {
                "status": "error",
                "rc": 2,
                "targets": candidates,
                "report": report,
                "message": "no changed Python source could be parsed",
            }
        return {
            "status": _status(rc),
            "rc": rc,
            "targets": candidates,
            "report": report,
        }


def _fail_open_full(
    repo: str,
    path: str,
    *,
    strict: bool,
    include_tests: bool,
    excludes: list[str],
) -> dict:
    args = [path, "--json"]
    if strict:
        args.append("--strict")
    if include_tests:
        args.append("--include-tests")
    for exclude in excludes:
        args.extend(["--exclude", exclude])
    proc = _run_module("fail_open_ast_audit.cli", args, cwd=repo)
    if proc.returncode not in (0, 1, 2, 3):
        return {
            "status": "error",
            "rc": 2,
            "targets": [path],
            "report": None,
            "message": (proc.stderr.strip() or f"fail-open-audit exited {proc.returncode}")[:500],
        }
    report = _parse_report(proc.stdout)
    if report is None:
        return {
            "status": "error",
            "rc": 2,
            "targets": [path],
            "report": None,
            "message": (proc.stderr.strip() or "fail-open-audit did not return JSON")[:500],
        }
    if proc.returncode == 2 and report.get("unparsed"):
        return {
            "status": "error",
            "rc": 2,
            "targets": [path],
            "report": report,
            "message": "no Python source could be parsed",
        }
    return {
        "status": _status(proc.returncode),
        "rc": proc.returncode,
        "targets": [path],
        "report": report,
    }


def _shadow_check(
    repo: str,
    base_sha: str,
    head_sha: str,
    merge_sha: str,
    extra_shas: list[str] | tuple[str, ...] = (),
) -> dict:
    refs: list[str] = []
    for ref in [base_sha, *extra_shas, head_sha]:
        if ref not in refs:
            refs.append(ref)
    args = ["--repo", repo, "--base", merge_sha, "--json"]
    for ref in refs:
        args.extend(["--ref", ref])
    proc = _run_module("py_test_shadow_guard", args)
    if proc.returncode not in (0, 1, 2):
        err = (proc.stderr.strip() or f"py-test-shadow-guard exited {proc.returncode}").replace(
            repo, "<repo>"
        )
        return {
            "status": "error",
            "rc": 2,
            "report": None,
            "message": err[:500],
        }
    report = _parse_report(proc.stdout)
    if report is None:
        err = (proc.stderr.strip() or "py-test-shadow-guard did not return JSON").replace(
            repo, "<repo>"
        )
        return {
            "status": "error",
            "rc": 2,
            "report": None,
            "message": err[:500],
        }
    for key, default in (
        ("rojos", []),
        ("avisos", []),
        ("identicos", []),
        ("nuevos", {}),
        ("no_medidos", []),
        ("rutas", []),
    ):
        report.setdefault(key, default)
    # A test file that does not exist at the merge-base is a normal new file,
    # not an unmeasured one. The upstream tool reports both in ``no_medidos``;
    # separate them so adding a brand-new test file does not turn into partial.
    raw_unmeasured = [str(item) for item in report.get("no_medidos") or []]
    absent_in_base = [item for item in raw_unmeasured if item.endswith(": no existe en la base")]
    report["absent_in_base"] = absent_in_base
    report["no_medidos"] = [item for item in raw_unmeasured if item not in absent_in_base]
    rc = proc.returncode
    if rc == 0 and report["no_medidos"]:
        return {
            "status": "partial",
            "rc": 3,
            "report": report,
            "message": "some test files could not be parsed; collision check is a lower bound",
        }
    if rc == 0 and not report["rutas"]:
        return {
            "status": "not_applicable",
            "rc": 0,
            "report": report,
            "message": "no test files changed between the merge-base and either side",
        }
    if rc == 2:
        err = proc.stderr.strip().replace(repo, "<repo>")
        return {
            "status": "error",
            "rc": 2,
            "report": report,
            "message": err[:500] or "py-test-shadow-guard rejected a ref",
        }
    return {"status": _status(rc), "rc": rc, "report": report}


def combine_rc(checks: dict) -> int:
    rcs = [check["rc"] for check in checks.values()]
    if 1 in rcs:
        return 1
    if 2 in rcs:
        return 2
    if 3 in rcs:
        return 3
    return 0


def run_gate(
    repo: str,
    base_ref: str,
    head_ref: str = "HEAD",
    *,
    path: str = ".",
    full: bool = False,
    strict: bool = False,
    include_tests: bool = False,
    excludes: list[str] | tuple[str, ...] = (),
    extra_refs: list[str] | tuple[str, ...] = (),
) -> dict:
    repo_path = Path(repo).expanduser()
    if not repo_path.is_dir():
        raise GateError(f"repository directory does not exist: {repo}", 2)
    repo_abs = str(repo_path.resolve())
    if not is_git_repo(repo_abs):
        raise GateError(f"not a git working tree: {repo}", 2)

    raw_path = str(path or ".").replace("\\", "/")
    pure = PurePosixPath(raw_path)
    if pure.is_absolute() or ".." in pure.parts:
        raise GateError("--path must be a relative path inside the repository", 20)
    rel_path = pure.as_posix()
    if rel_path in ("", "."):
        rel_path = "."

    if full and not (Path(repo_abs) / rel_path).exists():
        raise GateError(f"--path does not exist in the repository: {rel_path}", 20)

    base_sha = resolve_commit(repo_abs, base_ref)
    if base_sha is None:
        raise GateError(f"cannot resolve base reference: {base_ref}", 2)
    head_sha = resolve_commit(repo_abs, head_ref)
    if head_sha is None:
        raise GateError(f"cannot resolve head reference: {head_ref}", 2)
    merge_sha = merge_base(repo_abs, base_sha, head_sha)
    if merge_sha is None:
        raise GateError(f"base and head have no common ancestor: {base_ref} .. {head_ref}", 2)

    resolved_extra: list[dict] = []
    extra_shas: list[str] = []
    for ref in extra_refs:
        clean_ref = str(ref).strip()
        if not clean_ref:
            continue
        sha = resolve_commit(repo_abs, clean_ref)
        if sha is None:
            raise GateError(f"cannot resolve extra reference: {clean_ref}", 2)
        resolved_extra.append({"ref": clean_ref, "sha": sha})
        if sha not in extra_shas:
            extra_shas.append(sha)

    clean_excludes = [item.strip() for item in excludes if item and item.strip()]
    if full:
        fail_open = _fail_open_full(
            repo_abs,
            rel_path,
            strict=strict,
            include_tests=include_tests,
            excludes=clean_excludes,
        )
    else:
        prefix = None if rel_path == "." else rel_path.rstrip("/")
        fail_open = _fail_open_changed(
            repo_abs,
            head_sha,
            merge_sha,
            prefix,
            strict=strict,
            include_tests=include_tests,
            excludes=clean_excludes,
        )
    shadow = _shadow_check(repo_abs, base_sha, head_sha, merge_sha, extra_shas)
    checks = {"fail_open": fail_open, "test_shadow": shadow}
    code = combine_rc(checks)
    return {
        "schema": SCHEMA,
        "version": __version__,
        "base": {"ref": base_ref, "sha": base_sha},
        "head": {"ref": head_ref, "sha": head_sha},
        "merge_base": merge_sha,
        "extra_refs": resolved_extra,
        "scope": "full" if full else "changed",
        "path": rel_path,
        "strict": bool(strict),
        "include_tests": bool(include_tests),
        "excludes": clean_excludes,
        "checks": checks,
        "exit_code": code,
    }
