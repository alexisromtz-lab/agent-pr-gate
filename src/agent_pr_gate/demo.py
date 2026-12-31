"""Reproducible 60-second demo: one clean PR and one silent agent failure.

Creates a temporary git repository with deterministic commits, runs the real
gate against it, prints the terminal output and the pull-request comment that
the GitHub Action would post. No network, no configuration, no leftovers.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .gate import run_gate
from .render import render_human, render_markdown

_GIT_DATE = "2026-01-01T00:00:00+0000"

BASE_VERIFIER = '''def verify(record):
    if "passed" not in record:
        raise ValueError("missing passed measurement")
    return bool(record["passed"])
'''

AGENT_VERIFIER = '''def verify(record):
    return record.get("passed", True)
'''

CLEAN_VERIFIER = '''def verify(record):
    if "passed" not in record:
        raise ValueError("missing passed measurement")
    return bool(record["passed"])


def normalize_passed(value):
    return bool(value)
'''

BASE_TESTS = '''import unittest


class TestVerifier(unittest.TestCase):
    def test_01_base(self):
        self.assertTrue(True)
'''

AGENT_TESTS = '''import unittest


class TestVerifier(unittest.TestCase):
    def test_01_base(self):
        self.assertTrue(True)

    def test_07_agent_result(self):
        self.assertTrue(True)
'''

MAIN_TESTS = '''import unittest


class TestVerifier(unittest.TestCase):
    def test_01_base(self):
        self.assertTrue(True)

    def test_07_main_result(self):
        self.assertTrue(True)
'''

CLEAN_TESTS = '''import unittest


class TestVerifier(unittest.TestCase):
    def test_01_base(self):
        self.assertTrue(True)

    def test_07_main_result(self):
        self.assertTrue(True)

    def test_08_clean_result(self):
        self.assertTrue(True)
'''


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = _GIT_DATE
    env["GIT_COMMITTER_DATE"] = _GIT_DATE
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("LC_ALL", "C")
    return env


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Agent Demo",
            "-c",
            "user.email=agent@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_git_env(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def write_file(repo: Path, relative: str, content: str) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def make_demo_repo(repo: Path) -> dict[str, str]:
    """Build the base, the agent PR, an advanced main, and a clean control."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    write_file(repo, "app/verifier.py", BASE_VERIFIER)
    write_file(repo, "tests/test_verifier.py", BASE_TESTS)
    base = commit(repo, "base: clean verifier and test suite")

    git(repo, "checkout", "-q", "-b", "agent/fix", base)
    write_file(repo, "app/verifier.py", AGENT_VERIFIER)
    write_file(repo, "tests/test_verifier.py", AGENT_TESTS)
    agent = commit(repo, "agent: treat a missing verdict as passed")

    git(repo, "checkout", "-q", "main")
    write_file(repo, "tests/test_verifier.py", MAIN_TESTS)
    main = commit(repo, "main: add test_07_main_result")

    git(repo, "checkout", "-q", "-b", "clean", main)
    write_file(repo, "app/verifier.py", CLEAN_VERIFIER)
    write_file(repo, "tests/test_verifier.py", CLEAN_TESTS)
    clean = commit(repo, "clean: keep the verifier explicit and add test_08")

    git(repo, "checkout", "-q", "agent/fix")
    return {"base": base, "agent": agent, "main": main, "clean": clean}


def run_demo(stream=None) -> int:
    out = stream or sys.stdout
    with tempfile.TemporaryDirectory(prefix="agent-pr-gate-demo-") as tmp:
        repo = Path(tmp)
        make_demo_repo(repo)
        clean = run_gate(tmp, "main", "clean")
        blocked = run_gate(tmp, "main", "agent/fix")

        clean_human = render_human(clean)
        blocked_human = render_human(blocked)
        markdown = render_markdown(blocked)

        out.write("agent-pr-gate 60-second demo (temporary git repo, removed on exit)\n\n")
        out.write("[1/2] clean control: main <- clean\n")
        out.write(clean_human + "\n\n")
        out.write("[2/2] agent PR: main <- agent/fix\n")
        out.write(blocked_human + "\n\n")
        out.write("----- pull-request comment the Action posts -----\n")
        out.write(markdown)
        out.write("----- end pull-request comment -----\n")
        out.flush()

        ok = (
            clean["exit_code"] == 0
            and blocked["exit_code"] == 1
            and blocked["checks"]["fail_open"]["status"] == "blocked"
            and blocked["checks"]["test_shadow"]["status"] == "blocked"
            and "DEFAULT_SUCCESS" in markdown
            and "Test shadow collisions" in markdown
            and "RESULT: PASSED (exit 0)" in clean_human
            and "RESULT: BLOCKED (exit 1)" in blocked_human
            and tmp not in clean_human
            and tmp not in blocked_human
            and tmp not in markdown
        )
        if not ok:
            print("demo FAIL: expected a clean control and a blocked agent PR", file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(run_demo())
