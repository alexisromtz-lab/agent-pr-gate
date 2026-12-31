"""Built-in, network-free self-test for agent-pr-gate."""

from __future__ import annotations

import io
import json
import tempfile
import urllib.error
from pathlib import Path

from .comment import CommentError, upsert_comment, validate_pr_number, validate_slug
from .demo import commit, git, make_demo_repo, write_file
from .gate import GateError, combine_rc, run_gate
from .render import MARKER, _code, render_human, render_json, render_markdown

SAFE_SERVICE = '''def describe():
    return "service"
'''

FAIL_OPEN_SERVICE = '''def describe():
    return "service"


def check(row):
    return row.get("passed", True)
'''

STRICT_SERVICE = '''def describe():
    return "service"


def check():
    try:
        return 1
    except Exception:
        return True
'''

BASE_TESTS = '''import unittest


class TestService(unittest.TestCase):
    def test_01_base(self):
        self.assertTrue(True)
'''

AGENT_TESTS = BASE_TESTS + '''
    def test_07_agent_result(self):
        self.assertTrue(True)
'''

MAIN_TESTS = BASE_TESTS + '''
    def test_07_main_result(self):
        self.assertTrue(True)
'''


def _base_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    write_file(repo, "app/service.py", SAFE_SERVICE)
    write_file(repo, "tests/test_service.py", BASE_TESTS)
    commit(repo, "base")


def _write_commit(repo: Path, files: dict[str, str], message: str) -> None:
    for relative, content in files.items():
        write_file(repo, relative, content)
    commit(repo, message)


class _FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeOpener:
    def __init__(self, responses: list[tuple[int, str]]):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, request, timeout=None):
        payload = json.loads(request.data.decode("utf-8")) if request.data else None
        self.calls.append((request.get_method(), request.full_url, payload))
        if not self.responses:
            raise AssertionError("unexpected HTTP call")
        status, body = self.responses.pop(0)
        return _FakeResponse(status, body)


def _run() -> list[str]:
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        if not condition:
            failures.append(f"{name}: {detail}" if detail else name)

    # 1. The public demo fixture: clean control passes, agent PR blocks both checks.
    with tempfile.TemporaryDirectory() as tmp:
        make_demo_repo(Path(tmp))
        clean = run_gate(tmp, "main", "clean")
        blocked = run_gate(tmp, "main", "agent/fix")
        clean_md = render_markdown(clean)
        blocked_md = render_markdown(blocked)
        check("demo clean rc", clean["exit_code"] == 0, str(clean["exit_code"]))
        check("demo clean fail-open", clean["checks"]["fail_open"]["status"] == "clean")
        check("demo clean shadow", clean["checks"]["test_shadow"]["status"] == "clean")
        check("demo blocked rc", blocked["exit_code"] == 1, str(blocked["exit_code"]))
        check("demo blocked fail-open", blocked["checks"]["fail_open"]["status"] == "blocked")
        check("demo blocked shadow", blocked["checks"]["test_shadow"]["status"] == "blocked")
        check("demo clean marker", MARKER in clean_md)
        check("demo blocked kind", "DEFAULT_SUCCESS" in blocked_md)
        check("demo blocked collision", "Test shadow collisions" in blocked_md)
        check("demo hidden temp path", tmp not in blocked_md and tmp not in render_human(blocked))
        parsed = json.loads(render_json(blocked))
        check("json schema", parsed["schema"] == "agent-pr-gate/1")
        check("json exit", parsed["exit_code"] == 1)

    # 2. Fail-open finding only.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "failopen")
        _write_commit(repo, {"app/service.py": FAIL_OPEN_SERVICE}, "fail-open")
        result = run_gate(tmp, "main", "failopen")
        md = render_markdown(result)
        check("fail-open only rc", result["exit_code"] == 1)
        check("fail-open only check", result["checks"]["fail_open"]["status"] == "blocked")
        check("fail-open only shadow", result["checks"]["test_shadow"]["status"] == "not_applicable")
        check("fail-open only markdown", "Fail-open defaults" in md and "DEFAULT_SUCCESS" in md)
        check("fail-open only no shadow section", "### Test shadow collisions" not in md)

    # 3. Shadow collision only, with a real advanced base branch.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "shadow-agent")
        _write_commit(
            repo,
            {
                "app/service.py": SAFE_SERVICE + "\n\ndef extra():\n    return 1\n",
                "tests/test_service.py": AGENT_TESTS,
            },
            "agent test",
        )
        git(repo, "checkout", "-q", "main")
        _write_commit(repo, {"tests/test_service.py": MAIN_TESTS}, "main test")
        result = run_gate(tmp, "main", "shadow-agent")
        md = render_markdown(result)
        check("shadow only rc", result["exit_code"] == 1)
        check("shadow only fail-open clean", result["checks"]["fail_open"]["status"] == "clean")
        check("shadow only shadow", result["checks"]["test_shadow"]["status"] == "blocked")
        check("shadow only markdown", "### Test shadow collisions" in md and "slot (7)" in md)
        check("shadow only no fail-open section", "### Fail-open defaults" not in md)

    # 4. Stratum-2 default is reported, promoted only by strict.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "strict")
        _write_commit(repo, {"app/service.py": STRICT_SERVICE}, "strict case")
        default = run_gate(tmp, "main", "strict")
        promoted = run_gate(tmp, "main", "strict", strict=True)
        default_md = render_markdown(default)
        promoted_md = render_markdown(promoted)
        check("strict default rc", default["exit_code"] == 0, str(default["exit_code"]))
        check(
            "strict default records stratum 2",
            "stratum-2 site(s) recorded, not blocking" in default_md,
        )
        check("strict promoted rc", promoted["exit_code"] == 1)
        check("strict promoted kind", "EXCEPT_TRUE" in promoted_md)

    # 5. A syntax error is unmeasured, never a silent zero.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "syntax")
        _write_commit(
            repo,
            {
                "app/service.py": SAFE_SERVICE + "\n\ndef extra():\n    return 1\n",
                "app/broken.py": "def broken(:\n    pass\n",
            },
            "syntax error beside a readable source",
        )
        result = run_gate(tmp, "main", "syntax")
        md = render_markdown(result)
        check("unparsed rc", result["exit_code"] == 3, str(result["exit_code"]))
        check("unparsed fail-open", result["checks"]["fail_open"]["status"] == "partial")
        check("unparsed markdown", "Sources that could not be parsed" in md)
        check("unparsed title", "partial measurement" in md)

        git(repo, "checkout", "-q", "-b", "all-broken", "main")
        _write_commit(repo, {"app/broken.py": "def broken(:\n    pass\n"}, "only broken")
        only = run_gate(tmp, "main", "all-broken")
        only_md = render_markdown(only)
        check("all broken rc", only["exit_code"] == 2, str(only["exit_code"]))
        check("all broken status", only["checks"]["fail_open"]["status"] == "error")
        check("all broken markdown", "Sources that could not be parsed" in only_md)

    # 6. Duplicate test definitions inside the same PR branch are red.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "duplicate")
        duplicate_tests = BASE_TESTS + '''
    def test_07_first(self):
        self.assertTrue(True)

    def test_07_second(self):
        self.assertTrue(True)
'''
        _write_commit(repo, {"tests/test_service.py": duplicate_tests}, "duplicate tests")
        result = run_gate(tmp, "main", "duplicate")
        md = render_markdown(result)
        check("duplicate rc", result["exit_code"] == 1)
        check("duplicate check", result["checks"]["test_shadow"]["status"] == "blocked")
        check(
            "duplicate translated reason",
            "duplicate test definition inside" in md,
            md,
        )

    # 7. Tests are excluded from fail-open by default, included on request.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "test-only")
        test_payload = BASE_TESTS + '''

def helper(row):
    return row.get("passed", True)
'''
        _write_commit(repo, {"tests/test_service.py": test_payload}, "test helper")
        default = run_gate(tmp, "main", "test-only")
        included = run_gate(tmp, "main", "test-only", include_tests=True)
        check("tests default rc", default["exit_code"] == 0, str(default["exit_code"]))
        check(
            "tests default skip",
            default["checks"]["fail_open"]["status"] == "not_applicable",
        )
        check("tests included rc", included["exit_code"] == 1)
        check("tests included blocked", included["checks"]["fail_open"]["status"] == "blocked")

    # 8. Path scoping, unsafe paths, and invalid refs.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "scoped")
        _write_commit(repo, {"app/other.py": FAIL_OPEN_SERVICE}, "other fail-open")
        outside = run_gate(tmp, "main", "scoped", path="app/service.py")
        inside = run_gate(tmp, "main", "scoped", path="app/other.py")
        check("scope outside rc", outside["exit_code"] == 0, str(outside["exit_code"]))
        check(
            "scope outside skipped",
            outside["checks"]["fail_open"]["status"] == "not_applicable",
        )
        check("scope inside rc", inside["exit_code"] == 1)
        check("scope inside blocked", inside["checks"]["fail_open"]["status"] == "blocked")
        try:
            run_gate(tmp, "main", "scoped", path="../outside")
        except GateError as exc:
            check("scope traversal rc", exc.rc == 20, str(exc.rc))
        else:
            check("scope traversal rejected", False)
        try:
            run_gate(tmp, "no-such-base", "scoped")
        except GateError as exc:
            check("invalid base rc", exc.rc == 2, str(exc.rc))
        else:
            check("invalid base rejected", False)
        try:
            run_gate(tmp, "main", "scoped", extra_refs=["no-such-extra"])
        except GateError as exc:
            check("invalid extra rc", exc.rc == 2, str(exc.rc))
        else:
            check("invalid extra rejected", False)

    # 9. Full scope reads the checked-out tree, not just the diff.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "full")
        _write_commit(repo, {"app/service.py": FAIL_OPEN_SERVICE}, "full case")
        result = run_gate(tmp, "main", "full", full=True)
        check("full rc", result["exit_code"] == 1)
        check("full scope", result["scope"] == "full")
        check("full blocked", result["checks"]["fail_open"]["status"] == "blocked")

    # 10. A brand-new test file is measurable, not a partial measurement.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "new-test-file")
        new_tests = '''import unittest


class TestBrandNew(unittest.TestCase):
    def test_01_first(self):
        self.assertTrue(True)
'''
        _write_commit(repo, {"tests/test_brand_new.py": new_tests}, "new test file")
        result = run_gate(tmp, "main", "new-test-file")
        md = render_markdown(result)
        check("new test file rc", result["exit_code"] == 0, str(result["exit_code"]))
        check("new test file shadow", result["checks"]["test_shadow"]["status"] == "clean")
        check(
            "new test file absence tracked",
            len(result["checks"]["test_shadow"]["report"]["absent_in_base"]) == 1,
        )
        check("new test file markdown", "### Test shadow collisions" not in md)

        git(repo, "checkout", "-q", "-b", "new-test-collision", "main")
        colliding = new_tests + '''
    def test_01_second(self):
        self.assertTrue(True)
'''
        _write_commit(
            repo, {"tests/test_brand_new.py": colliding}, "new file with duplicate slot"
        )
        bad = run_gate(tmp, "main", "new-test-collision")
        check("new test collision rc", bad["exit_code"] == 1, str(bad["exit_code"]))
        check(
            "new test collision shadow",
            bad["checks"]["test_shadow"]["status"] == "blocked",
        )

    # 11. Extra refs let the gate see another branch in flight.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        _base_repo(repo)
        git(repo, "checkout", "-q", "-b", "left")
        _write_commit(repo, {"tests/test_service.py": AGENT_TESTS}, "left test")
        git(repo, "checkout", "-q", "-b", "right", "main")
        _write_commit(repo, {"tests/test_service.py": MAIN_TESTS}, "right test")
        alone = run_gate(tmp, "main", "left")
        together = run_gate(tmp, "main", "left", extra_refs=["right"])
        check("parallel alone rc", alone["exit_code"] == 0, str(alone["exit_code"]))
        check("parallel together rc", together["exit_code"] == 1)
        check("parallel shadow blocked", together["checks"]["test_shadow"]["status"] == "blocked")
        check("parallel extra metadata", len(together["extra_refs"]) == 1)

    # 12. Pure helpers and exit-code priority.
    check("combine clean", combine_rc({"a": {"rc": 0}, "b": {"rc": 0}}) == 0)
    check("combine blocking wins", combine_rc({"a": {"rc": 2}, "b": {"rc": 1}}) == 1)
    check("combine error over partial", combine_rc({"a": {"rc": 3}, "b": {"rc": 2}}) == 2)
    check("combine partial", combine_rc({"a": {"rc": 0}, "b": {"rc": 3}}) == 3)
    check("code backtick safe", _code("x ` y").startswith("``"), _code("x ` y"))
    for bad in ("", "not-a-slug", "owner/repo/extra", "owner repo/x"):
        try:
            validate_slug(bad)
        except CommentError:
            pass
        else:
            check(f"slug rejected {bad!r}", False)
    for bad in ("0", "-1", "1.5", "abc"):
        try:
            validate_pr_number(bad)
        except CommentError:
            pass
        else:
            check(f"pr rejected {bad!r}", False)

    # 13. Comment upsert with a fake transport: create, update, and HTTP errors.
    updated = _FakeOpener(
        [
            (200, json.dumps([{"id": 7, "body": "hello"}, {"id": 9, "body": MARKER + "\nold"}])),
            (200, json.dumps({"id": 9})),
        ]
    )
    action = upsert_comment("owner/repo", "42", MARKER + "\nnew", "secret-token", opener=updated)
    check("comment updated", action == "updated", action)
    check(
        "comment update method",
        [call[0] for call in updated.calls] == ["GET", "PATCH"],
        str([call[0] for call in updated.calls]),
    )
    check("comment update payload", updated.calls[1][2] == {"body": MARKER + "\nnew"})
    created = _FakeOpener([(200, "[]"), (201, json.dumps({"id": 1}))])
    action = upsert_comment("owner/repo", 42, "fresh body", "secret-token", opener=created)
    check("comment created", action == "created", action)
    check("comment created payload marker", MARKER in created.calls[1][2]["body"])
    try:
        upsert_comment("owner/repo", 1, "x", "")
    except CommentError:
        pass
    else:
        check("comment missing token rejected", False)

    def _forbidden(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"message":"Resource not accessible by integration"}'),
        )

    try:
        upsert_comment("owner/repo", 1, "x", "secret-token", opener=_forbidden)
    except CommentError as exc:
        check("comment 403", "HTTP 403" in str(exc), str(exc))
        check("comment does not leak token", "secret-token" not in str(exc), str(exc))
    else:
        check("comment 403 raised", False)

    return failures


def run_self_test(stream=None) -> int:
    failures = _run()
    out = stream or __import__("sys").stdout
    if failures:
        for failure in failures:
            print(f"self-test FAIL: {failure}", file=out)
        print(f"agent-pr-gate self-test: {len(failures)} failure(s)", file=out)
        return 1
    print("agent-pr-gate self-test: demo, fail-open, shadow, strict, unparsed, "
          "scope, full, extra-refs, comments OK", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_self_test())
