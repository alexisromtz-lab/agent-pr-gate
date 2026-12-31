"""Command line entry point: ``agent-pr-gate --base origin/main``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .demo import run_demo
from .gate import GateError, run_gate
from .render import render_human, render_json, render_markdown
from .selftest import run_self_test


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-pr-gate",
        description=(
            "One static gate for AI-agent pull requests: block Python that reads a missing "
            "measurement as success, or test methods that collide in the same class."
        ),
    )
    parser.add_argument(
        "--repo",
        default=".",
        help="path to the git repository (default: current directory)",
    )
    parser.add_argument(
        "--base",
        help="base branch, tag, or commit to compare against (for example origin/main)",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="head branch, tag, or commit to check (default: HEAD)",
    )
    parser.add_argument(
        "--path",
        default=".",
        help="relative directory or file inside the repository to scope the fail-open check",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="scan the checked-out tree instead of only production Python changed by the PR",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="promote fail-open stratum 2 (except-true, vacuous all, except-pass, assert)",
    )
    parser.add_argument(
        "--include-tests",
        action="store_true",
        help="also measure test directories with the fail-open audit",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="DIR",
        help="directory name to skip in the fail-open audit (repeatable)",
    )
    parser.add_argument(
        "--extra-ref",
        action="append",
        default=[],
        metavar="REF",
        help="extra local ref to compare in the test-shadow check (repeatable)",
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON on stdout")
    parser.add_argument(
        "--markdown", action="store_true", help="print the pull-request comment Markdown on stdout"
    )
    parser.add_argument("--json-out", metavar="FILE", help="write the JSON result to a file")
    parser.add_argument(
        "--markdown-out", metavar="FILE", help="write the pull-request Markdown to a file"
    )
    parser.add_argument(
        "--post-comment",
        metavar="PR_NUMBER",
        help=(
            "create or update the gate comment on this pull request using GITHUB_TOKEN and "
            "GITHUB_REPOSITORY (or --repo-slug); a comment failure never changes the gate verdict"
        ),
    )
    parser.add_argument(
        "--repo-slug",
        metavar="OWNER/REPO",
        help="GitHub repository slug for --post-comment (default: GITHUB_REPOSITORY)",
    )
    parser.add_argument("--demo", action="store_true", help="run the 60-second local demo")
    parser.add_argument("--self-test", action="store_true", help="run the built-in checks")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _write_text(path: str, content: str) -> None:
    target = Path(path).expanduser()
    if target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    if not content.endswith("\n"):
        content += "\n"
    target.write_text(content, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    if args.demo:
        return run_demo()
    if not args.base:
        parser.error("--base is required (for example: --base origin/main)")

    if args.post_comment is not None:
        from .comment import CommentError, validate_pr_number

        try:
            validate_pr_number(args.post_comment)
        except CommentError as exc:
            parser.error(str(exc))

    try:
        result = run_gate(
            args.repo,
            args.base,
            args.head,
            path=args.path,
            full=args.full,
            strict=args.strict,
            include_tests=args.include_tests,
            excludes=args.exclude,
            extra_refs=args.extra_ref,
        )
    except GateError as exc:
        print(f"agent-pr-gate: {exc}", file=sys.stderr)
        return exc.rc

    markdown = render_markdown(result)
    payload = render_json(result)

    try:
        if args.json_out:
            _write_text(args.json_out, payload)
        if args.markdown_out:
            _write_text(args.markdown_out, markdown)
    except OSError as exc:
        print(f"agent-pr-gate: could not write report: {exc}", file=sys.stderr)
        return 2

    if args.post_comment is not None:
        from .comment import CommentError, post_from_env

        try:
            action = post_from_env(
                markdown,
                args.post_comment,
                repo_slug=args.repo_slug,
            )
        except CommentError as exc:
            print(f"agent-pr-gate: PR comment skipped: {exc}", file=sys.stderr)
        else:
            print(f"agent-pr-gate: PR comment {action}", file=sys.stderr)

    if args.json:
        print(payload)
    elif args.markdown:
        print(markdown, end="" if markdown.endswith("\n") else "\n")
    else:
        print(render_human(result))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
