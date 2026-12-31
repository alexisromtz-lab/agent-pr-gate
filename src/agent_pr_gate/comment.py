"""Create or update the pull-request comment through the GitHub REST API.

This is the only network code in the package. It runs only when the caller
explicitly asks for a comment (``--post-comment`` in the CLI or the Action
input). The static checks themselves never touch the network.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .render import MARKER

API = "https://api.github.com"
_SLUG = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class CommentError(Exception):
    """A comment could not be posted. The caller keeps the gate verdict."""


def validate_slug(slug: str) -> str:
    slug = str(slug or "").strip()
    if not _SLUG.fullmatch(slug):
        raise CommentError("repository slug must look like owner/repo")
    return slug


def validate_pr_number(value: int | str) -> int:
    text = str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise CommentError("pull request number must be a positive integer")
    return int(text)


def _request(
    url: str,
    token: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    opener=None,
) -> tuple[int, str]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "agent-pr-gate")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=20) as response:
            body = response.read().decode("utf-8", errors="replace")
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            return int(status), body
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        exc.close()
        raise CommentError(f"GitHub API returned HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CommentError(f"GitHub API request failed: {exc}") from None


def _find_existing(
    slug: str,
    pr_number: int,
    token: str,
    opener=None,
) -> int | None:
    for page in range(1, 21):
        url = (
            f"{API}/repos/{slug}/issues/{pr_number}/comments"
            f"?per_page=100&page={page}"
        )
        status, raw = _request(url, token, opener=opener)
        if status != 200:
            raise CommentError(f"GitHub API returned HTTP {status} while listing comments")
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            raise CommentError("GitHub API returned non-JSON while listing comments") from None
        if not isinstance(items, list):
            raise CommentError("GitHub API returned an unexpected comment list")
        for item in items:
            if not isinstance(item, dict):
                continue
            if MARKER in str(item.get("body") or "") and isinstance(item.get("id"), int):
                return item["id"]
        if len(items) < 100:
            break
    return None


def upsert_comment(
    slug: str,
    pr_number: int | str,
    body: str,
    token: str,
    *,
    opener=None,
) -> str:
    """Post a new comment or update the one carrying the gate marker.

    Returns ``"created"`` or ``"updated"``. Raises ``CommentError`` on any
    failure; callers must never turn that into a different gate verdict.
    """
    slug = validate_slug(slug)
    number = validate_pr_number(pr_number)
    if not str(token or "").strip():
        raise CommentError("GITHUB_TOKEN is not set")
    text = str(body or "")
    if MARKER not in text:
        text = f"{MARKER}\n\n{text}"

    existing = _find_existing(slug, number, token, opener=opener)
    if existing is None:
        status, _ = _request(
            f"{API}/repos/{slug}/issues/{number}/comments",
            token,
            method="POST",
            payload={"body": text},
            opener=opener,
        )
        if status not in (200, 201):
            raise CommentError(f"GitHub API returned HTTP {status} while creating the comment")
        return "created"

    status, _ = _request(
        f"{API}/repos/{slug}/issues/comments/{existing}",
        token,
        method="PATCH",
        payload={"body": text},
        opener=opener,
    )
    if status != 200:
        raise CommentError(f"GitHub API returned HTTP {status} while updating the comment")
    return "updated"


def post_from_env(
    markdown: str,
    pr_number: int | str,
    *,
    repo_slug: str | None = None,
    token: str | None = None,
    opener=None,
) -> str:
    """Resolve credentials from the standard GitHub Actions environment."""
    resolved_token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    resolved_slug = repo_slug or os.environ.get("GITHUB_REPOSITORY")
    if not resolved_token:
        raise CommentError("GITHUB_TOKEN is not set")
    if not resolved_slug:
        raise CommentError("GITHUB_REPOSITORY is not set")
    return upsert_comment(resolved_slug, pr_number, markdown, resolved_token, opener=opener)
