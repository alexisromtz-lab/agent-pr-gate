"""Public CLI contract tests. Run with `python -m unittest discover -s tests`."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_pr_gate.cli import main
from agent_pr_gate.demo import make_demo_repo


def run_cli(argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    full_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GITHUB_TOKEN", "GH_TOKEN", "GITHUB_REPOSITORY"}
    }
    if env:
        full_env.update(env)
    with patch.dict(os.environ, full_env, clear=True):
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 2
    return code, stdout.getvalue(), stderr.getvalue()


class CliContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        make_demo_repo(self.repo)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_clean_and_blocked_json(self) -> None:
        code, out, _ = run_cli(
            ["--repo", self.tmp.name, "--base", "main", "--head", "clean", "--json"]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["schema"], "agent-pr-gate/1")
        self.assertEqual(payload["exit_code"], 0)

        code, out, _ = run_cli(
            ["--repo", self.tmp.name, "--base", "main", "--head", "agent/fix", "--json"]
        )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["exit_code"], 1)
        self.assertEqual(payload["checks"]["fail_open"]["status"], "blocked")
        self.assertEqual(payload["checks"]["test_shadow"]["status"], "blocked")

    def test_markdown_and_json_files(self) -> None:
        json_out = self.repo / "out" / "result.json"
        markdown_out = self.repo / "out" / "comment.md"
        code, out, _ = run_cli(
            [
                "--repo",
                self.tmp.name,
                "--base",
                "main",
                "--head",
                "agent/fix",
                "--markdown",
                "--json-out",
                str(json_out),
                "--markdown-out",
                str(markdown_out),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("## Agent PR Gate — blocked", out)
        self.assertEqual(json.loads(json_out.read_text(encoding="utf-8"))["exit_code"], 1)
        self.assertEqual(markdown_out.read_text(encoding="utf-8"), out)

    def test_comment_failure_never_changes_verdict(self) -> None:
        code, _, err = run_cli(
            [
                "--repo",
                self.tmp.name,
                "--base",
                "main",
                "--head",
                "agent/fix",
                "--post-comment",
                "7",
                "--repo-slug",
                "owner/repo",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("PR comment skipped", err)
        self.assertIn("GITHUB_TOKEN is not set", err)

    def test_invalid_pr_number_is_a_usage_error(self) -> None:
        code, _, err = run_cli(
            [
                "--repo",
                self.tmp.name,
                "--base",
                "main",
                "--head",
                "agent/fix",
                "--post-comment",
                "zero",
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn("positive integer", err)

    def test_missing_base_is_a_usage_error(self) -> None:
        code, _, err = run_cli(["--repo", self.tmp.name])
        self.assertEqual(code, 2)
        self.assertIn("--base is required", err)

    def test_bad_ref_and_path_exit_codes(self) -> None:
        code, _, err = run_cli(
            ["--repo", self.tmp.name, "--base", "does-not-exist", "--head", "clean"]
        )
        self.assertEqual(code, 2)
        self.assertIn("cannot resolve base reference", err)

        code, _, err = run_cli(
            [
                "--repo",
                self.tmp.name,
                "--base",
                "main",
                "--head",
                "clean",
                "--path",
                "../outside",
            ]
        )
        self.assertEqual(code, 20)
        self.assertIn("relative path", err)

    def test_self_test_entry_point(self) -> None:
        with patch("agent_pr_gate.cli.run_self_test", return_value=0) as mock_run:
            code, _, _ = run_cli(["--self-test"])
        self.assertEqual(code, 0)
        mock_run.assert_called_once_with()

    def test_demo_entry_point(self) -> None:
        with patch("agent_pr_gate.cli.run_demo", return_value=0) as mock_run:
            code, _, _ = run_cli(["--demo"])
        self.assertEqual(code, 0)
        mock_run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
