# Agent PR Gate

[![CI](https://github.com/alexisromtz-lab/agent-pr-gate/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/alexisromtz-lab/agent-pr-gate/actions/workflows/ci.yml)

**Your agent's pull request can pass every test and still make your code less safe.**

Two failures hide especially well in AI-generated Python:

1. **A missing measurement is read as success.**
   `record.get("passed", True)` looks harmless. If the key disappears, the check
   silently passes instead of failing.
2. **A test disappears in a clean merge.**
   Your branch adds `test_07_result`; `main` adds `test_07_check` in the same
   class. Git merges without a conflict, Python keeps only the last method, and
   your suite stays green with a test missing.

Agent PR Gate is one static GitHub Action (and one CLI command) that blocks both
patterns on pull requests. It reads the AST and git objects only. **It never
executes PR code.**

<img src="docs/demo.gif" alt="agent-pr-gate --demo: a clean control PR passes while an agent PR is blocked for a fail-open default and colliding test slots" width="920">

## 60-second demo

```sh
uvx --from git+https://github.com/alexisromtz-lab/agent-pr-gate@v0.1.0 agent-pr-gate --demo
```

The demo builds a throwaway git repository, checks a clean PR (exit `0`), then
checks an agent PR whose verifier defaults to `True` and whose new test collides
with a test added on `main` (exit `1`). It prints the terminal verdict and the
exact pull-request comment the Action posts. The temporary repository is removed
on exit; no network or configuration is used.

Expected shape:

```text
[1/2] clean control: main <- clean
fail-open             clean  1 of 1 .py source(s) scanned
test-shadow           clean  1 new test method(s) measured across compared refs; 0 collisions
RESULT: PASSED (exit 0)

[2/2] agent PR: main <- agent/fix
fail-open           blocked  1 blocking default(s)
  app/verifier.py:2  DEFAULT_SUCCESS  default="success default"
      return record.get("passed", True)
test-shadow         blocked  1 collision(s) in new test methods
  tests/test_verifier.py::TestVerifier.test_07_main_result  vs  tests/test_verifier.py::TestVerifier.test_07_agent_result
      same numbered slot (7) in the same class on both sides
RESULT: BLOCKED (exit 1)
```

If you already have the repository checked out, `./demo/run.sh` runs the same
demo.

## Add the GitHub Action

Create `.github/workflows/agent-pr-gate.yml` in your repository:

```yaml
name: Agent PR Gate

on: pull_request

permissions:
  contents: read
  pull-requests: write

jobs:
  agent-pr-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          # Check out the actual PR head, not GitHub's synthetic merge commit.
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0
      - uses: alexisromtz-lab/agent-pr-gate@v0.1.0
        with:
          base: ${{ github.event.pull_request.base.sha }}
          head: ${{ github.event.pull_request.head.sha }}
```

Why the explicit checkout? GitHub's default `pull_request` checkout tests a
merge commit. That changes the merge-base and can hide a collision between a
test added on `main` and a test added on the PR branch. Checking out the head
with full history lets the gate compare the two real branch tips.

The Action writes a Markdown summary to the job page and creates or updates one
pull-request comment marked with `<!-- agent-pr-gate:comment -->`. On pull
requests from forks the token may be read-only; in that case the comment is
skipped, but the check still passes or fails with the gate verdict. The workflow
uses `pull_request` (not `pull_request_target`) and does not execute code from
the PR.

### Action inputs

| Input | Default | Purpose |
| --- | --- | --- |
| `base` | PR base SHA on `pull_request`, else `origin/$GITHUB_BASE_REF` | Base branch, tag, or commit to compare against. |
| `head` | PR head SHA on `pull_request`, else `HEAD` | Head branch, tag, or commit to check. |
| `path` | `.` | Relative directory or file to scope the fail-open check. |
| `full` | `false` | Scan the whole checked-out tree instead of production Python changed by the PR. |
| `strict` | `false` | Promote stratum-2 fail-open patterns (exception-to-true, vacuous `all()`, swallowed exceptions, `assert`) to blocking. |
| `include-tests` | `false` | Also run the fail-open audit on test directories. |
| `exclude` | empty | Comma-separated directory names to skip in the fail-open audit. |
| `extra-refs` | empty | Comma- or space-separated local refs to include in the test-shadow comparison (fetch them in an earlier step). |
| `comment` | `true` | Create or update the PR comment when a PR number is available. |
| `token` | `github.token` | Token override for the comment API call. |
| `python-version` | `3.12` | Python interpreter used for the gate. |

### Action outputs

| Output | Meaning |
| --- | --- |
| `exit-code` | `0` passed, `1` blocked, `2` could not measure, `3` partial measurement, `20` invalid `path`. |
| `result` | Human label: `passed`, `blocked`, `error`, or `partial`. |

## Use the CLI

Inside a git repository with the base branch fetched:

```sh
uvx --from git+https://github.com/alexisromtz-lab/agent-pr-gate@v0.1.0 \
  agent-pr-gate --base origin/main
```

Useful invocations:

```sh
# Check a specific PR head against its base.
agent-pr-gate --base origin/main --head HEAD

# Only audit changed production Python under src/.
agent-pr-gate --base origin/main --path src

# Machine-readable result and a saved PR comment.
agent-pr-gate --base origin/main --json-out gate.json --markdown-out comment.md

# Also compare an in-flight branch for test collisions.
agent-pr-gate --base origin/main --extra-ref origin/other-agent

# Run the built-in checks (no network once installed).
agent-pr-gate --self-test
```

| Option | Description |
| --- | --- |
| `--repo PATH` | Repository to inspect (default `.`). |
| `--base REF` | Base branch, tag, or commit (required unless `--demo`/`--self-test`). |
| `--head REF` | Head ref (default `HEAD`). |
| `--path PATH` | Relative path inside the repository for the fail-open check. |
| `--full` | Scan the checked-out tree instead of only changed files. |
| `--strict` | Promote stratum-2 fail-open patterns to blocking. |
| `--include-tests` | Measure test directories with the fail-open audit. |
| `--exclude DIR` | Skip repeated directory names in the fail-open audit. |
| `--extra-ref REF` | Add a local ref to the test-shadow comparison; repeatable. |
| `--json` | Print the `agent-pr-gate/1` JSON result on stdout. |
| `--markdown` | Print the PR comment Markdown on stdout. |
| `--json-out FILE` | Write the JSON result to a file. |
| `--markdown-out FILE` | Write the PR comment Markdown to a file. |
| `--post-comment PR` | Create or update the PR comment using `GITHUB_TOKEN` and `GITHUB_REPOSITORY` (or `--repo-slug`). |
| `--repo-slug OWNER/REPO` | Repository slug for `--post-comment`. |
| `--demo` | Run the local 60-second demo. |
| `--self-test` | Run the built-in network-free checks. |

Exit codes are the contract:

| Code | Meaning |
| --- | --- |
| `0` | Passed: no blocking finding. |
| `1` | Blocked: fail-open default or test-shadow collision found. |
| `2` | Could not measure (bad ref, unreadable source, internal error). Fails closed. |
| `3` | Partial measurement: some source could not be parsed; the result is a lower bound. |
| `20` | Usage error, such as a path outside the repository. |

## What gets blocked

### Fail-open defaults

The gate runs the pinned [`fail-open-ast-audit`](https://github.com/alexisromtz-lab/fail-open-ast-audit)
analyzer on the changed production Python files copied from the head commit into
a temporary tree. By default it blocks:

- `DEFAULT_SUCCESS`: a missing verdict key is read as success
  (`passed = record.get("passed", True)`).
- `ERROR_NEGADO`: an absent error list is read as no errors
  (`if not report.get("errors", []): return True`).
- `COLLAPSE`: an unmeasured value becomes a plausible zero
  (`score = data.get("score", 0)`).

With `--strict`, it also blocks stratum-2 patterns: exception handlers returning
success, `all()` over a possibly empty collection, swallowed exceptions, and
`assert` used as validation. Test directories are skipped by default; add
`--include-tests` to measure them too.

### Test-shadow collisions

The gate runs the pinned [`py-test-shadow-guard`](https://github.com/alexisromtz-lab/py-test-shadow-guard)
against the merge-base and both branch tips. It blocks when changed test methods
collide on the same `(file, class)`:

- two different methods on the same numbered slot, such as
  `test_07_main_result` and `test_07_agent_result`;
- two definitions with the same method name in the same class.

An exact duplicate with an identical body is reported as informational, not
blocked, because the test is repeated rather than lost. A collision that already
exists inside the PR head is also blocked.

## How the PR comment looks

The comment always carries a hidden marker, so subsequent runs update the same
comment instead of spamming the pull request. On a real GitHub pull request the
blocked comment looks like this (see the closed
[demo PR #1](https://github.com/alexisromtz-lab/agent-pr-gate/pull/1), which
blocked at commit `c55c396` and then updated the same comment to `passed` after
the fix in commit `16b5e3f`):

<img src="docs/pr-blocked.png" alt="Agent PR Gate comment on a real pull request showing both checks blocked" width="760">

```markdown
<!-- agent-pr-gate:comment -->

## Agent PR Gate — blocked

| Check | Result | Detail |
| --- | --- | --- |
| Fail-open defaults | **blocked** | 1 blocking default(s) |
| Test shadow collisions | **blocked** | 1 collision(s) in new test methods |

### Fail-open defaults

- `app/verifier.py:2` — **DEFAULT_SUCCESS** (F1), default `"success default"`: a missing verdict key is read as success.
  > `return record.get("passed", True)`

### Test shadow collisions

- `tests/test_verifier.py::TestVerifier.test_07_main_result` vs `tests/test_verifier.py::TestVerifier.test_07_agent_result`
  - same numbered slot (7) in the same class on both sides
```

The comment is posted only by the Action or by `--post-comment`; the static
checks never use the network. A failed comment call is printed as a warning and
does not change the gate's exit code.

## Limits

- Python 3.11+ and Python sources only. Other languages are ignored.
- Static AST checks catch specific failure shapes; they do not replace tests,
  type checking, or a full security review.
- The fail-open check covers production Python changed between the merge-base
  and the PR head by default. Use `--full` for the entire checked-out tree or
  `--include-tests` for test directories.
- Test-shadow checks methods whose names start with `test` in files named
  `test_*.py` or `*_test.py`. It is a branch-collision check, not a coverage
  measurement. A method that repeats a name that already existed before the
  merge-base is not reported by the bundled shadow guard, and deleted tests are
  not flagged; pair it with a test-count or coverage check if you need that.
- The gate does not execute PR code. A syntax error is never treated as a clean
  result: it becomes `partial` (exit `3`) or `error` (exit `2`).

## Development

```sh
uvx --from . agent-pr-gate --self-test
uvx --from . agent-pr-gate --demo
uv run python -m unittest discover -s tests -v
uv build
```

The repository is MIT licensed. Source lives at
[alexisromtz-lab/agent-pr-gate](https://github.com/alexisromtz-lab/agent-pr-gate).
