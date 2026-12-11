"""Async GitHub REST API client for ReviewPilot Phase 1."""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
_PLACEHOLDER_TOKEN = "github_pat_replace_me"
_warned_missing_token = False


def normalize_repo(repo: str) -> str:
    """Validate and normalize a GitHub repository identifier to 'owner/name'."""
    cleaned = repo.strip()
    for prefix in ("https://github.com/", "http://github.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    cleaned = cleaned.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]

    parts = cleaned.split("/")
    if (
        len(parts) != 2
        or not all(parts)
        or any(" " in p or ".." in p for p in parts)
    ):
        raise ValueError(
            f"Invalid repo '{repo}'. Expected 'owner/repo' (e.g. 'octocat/Hello-World')."
        )
    return f"{parts[0]}/{parts[1]}"


def _build_headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    """Build GitHub REST API request headers using GITHUB_TOKEN if configured."""
    global _warned_missing_token

    headers = {
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ReviewPilot-MCP/0.1",
    }

    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token and token != _PLACEHOLDER_TOKEN:
        headers["Authorization"] = f"Bearer {token}"
    elif not _warned_missing_token:
        _warned_missing_token = True
        logger.warning(
            "GITHUB_TOKEN is missing or still set to the placeholder value. "
            "Unauthenticated requests only work on public repos and are rate-limited to 60 req/hr."
        )

    return headers


def _raise_for_github_error(response: httpx.Response, context: str) -> None:
    """Translate HTTP error responses from GitHub into actionable RuntimeErrors."""
    if not response.is_error:
        return

    detail = ""
    try:
        payload = response.json()
        if isinstance(payload, dict) and payload.get("message"):
            detail = str(payload["message"])
    except ValueError:
        detail = response.text.strip()[:200]

    status = response.status_code
    if status == 401:
        raise RuntimeError(
            f"GitHub authentication failed (401) while {context}. "
            "Check that GITHUB_TOKEN in .env is valid and not expired."
        )
    if status == 403:
        remaining = response.headers.get("X-RateLimit-Remaining", "")
        hint = (
            "GitHub API rate limit exceeded."
            if remaining == "0"
            else "Missing permission (check that GITHUB_TOKEN has Read access to Contents and Read/Write access to Pull requests when posting reviews)."
        )
        raise RuntimeError(f"GitHub access forbidden (403) while {context}. {hint} {detail}".strip())
    if status == 404:
        raise RuntimeError(
            f"GitHub returned 404 Not Found while {context}. "
            "Verify the repo name, PR number/file path, and token access if the repo is private."
        )
    raise RuntimeError(f"GitHub API error ({status}) while {context}: {detail or response.reason_phrase}")


def _create_client() -> httpx.AsyncClient:
    """Create a configured AsyncClient for the GitHub REST API."""
    return httpx.AsyncClient(
        base_url=GITHUB_API_BASE,
        timeout=30.0,
        follow_redirects=True,
    )


def _extract_ref_from_contents_url(contents_url: str) -> str:
    """Extract the 'ref' commit SHA query parameter from a GitHub contents_url."""
    if not contents_url:
        return ""
    query = parse_qs(urlparse(contents_url).query)
    refs = query.get("ref")
    return refs[0] if refs else ""


async def fetch_pr_diff(repo: str, pr_number: int) -> str:
    """Fetch the unified git diff string for a GitHub pull request."""
    normalized = normalize_repo(repo)
    if pr_number < 1:
        raise ValueError(f"pr_number must be >= 1, got {pr_number}.")

    headers = _build_headers(accept="application/vnd.github.v3.diff")
    async with _create_client() as client:
        response = await client.get(f"/repos/{normalized}/pulls/{pr_number}", headers=headers)

    _raise_for_github_error(response, f"fetching diff for {normalized}#{pr_number}")
    return response.text


async def fetch_pr_files(repo: str, pr_number: int) -> list[dict[str, Any]]:
    """Fetch metadata and per-file patches for all changed files in a pull request."""
    normalized = normalize_repo(repo)
    if pr_number < 1:
        raise ValueError(f"pr_number must be >= 1, got {pr_number}.")

    headers = _build_headers(accept="application/vnd.github+json")
    files: list[dict[str, Any]] = []

    async with _create_client() as client:
        for page in range(1, 11):
            response = await client.get(
                f"/repos/{normalized}/pulls/{pr_number}/files",
                headers=headers,
                params={"per_page": 100, "page": page},
            )
            _raise_for_github_error(response, f"listing files for {normalized}#{pr_number}")

            batch = response.json()
            if not isinstance(batch, list):
                raise RuntimeError(f"Unexpected GitHub API response format for {normalized}#{pr_number} files.")

            for item in batch:
                files.append(
                    {
                        "filename": item.get("filename", ""),
                        "status": item.get("status", ""),
                        "additions": item.get("additions", 0),
                        "deletions": item.get("deletions", 0),
                        "changes": item.get("changes", 0),
                        "ref": _extract_ref_from_contents_url(item.get("contents_url", "")),
                        "patch": item.get("patch", ""),
                    }
                )

            if len(batch) < 100:
                break

    return files


async def fetch_file_content(repo: str, path: str, ref: str = "") -> str:
    """Fetch raw UTF-8 text content of a repository file at an optional branch or commit SHA."""
    normalized = normalize_repo(repo)
    cleaned_path = path.strip().lstrip("/")
    if not cleaned_path:
        raise ValueError("File path cannot be empty.")

    encoded_path = quote(cleaned_path, safe="/")
    headers = _build_headers(accept="application/vnd.github.raw+json")
    params = {"ref": ref.strip()} if ref.strip() else None

    async with _create_client() as client:
        response = await client.get(
            f"/repos/{normalized}/contents/{encoded_path}",
            headers=headers,
            params=params,
        )

    _raise_for_github_error(
        response,
        f"reading '{cleaned_path}' from {normalized}" + (f" at ref '{ref.strip()}'" if ref.strip() else ""),
    )

    content_type = response.headers.get("content-type", "").lower()
    if content_type.startswith("application/json"):
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, list):
            raise ValueError(f"'{path}' is a directory, not a file.")

    return response.text


async def submit_github_pr_review(
    repo: str,
    pr_number: int,
    *,
    body: str,
    event: str = "COMMENT",
    comments: list[dict[str, Any]] | None = None,
    fallback_body: str | None = None,
) -> dict[str, Any]:
    """Post a pull request review (summary + optional inline comments) to GitHub."""
    normalized = normalize_repo(repo)
    if pr_number < 1:
        raise ValueError(f"pr_number must be >= 1, got {pr_number}.")

    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token or token == _PLACEHOLDER_TOKEN:
        raise RuntimeError("GITHUB_TOKEN is required to post a PR review.")

    active_event = event.strip().upper()
    if active_event not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
        raise ValueError(f"Invalid GitHub review event '{event}'.")

    active_comments = list(comments or [])
    active_body = body
    inline_posted = len(active_comments)
    headers = _build_headers(accept="application/vnd.github+json")

    async with _create_client() as client:

        async def _post(ev: str, bd: str, cmts: list[dict[str, Any]]) -> httpx.Response:
            payload: dict[str, Any] = {"body": bd, "event": ev}
            if cmts:
                payload["comments"] = cmts
            return await client.post(
                f"/repos/{normalized}/pulls/{pr_number}/reviews",
                headers=headers,
                json=payload,
            )

        response = await _post(active_event, active_body, active_comments)

        # Fallback A: GitHub blocks APPROVE / REQUEST_CHANGES on your own PR.
        if (
            response.status_code == 422
            and active_event != "COMMENT"
            and "own pull request" in response.text.lower()
        ):
            logger.warning(
                "GitHub rejected %s on your own PR; retrying as COMMENT.",
                active_event,
            )
            active_event = "COMMENT"
            response = await _post(active_event, active_body, active_comments)

        # Fallback B: If inline comment coordinates are rejected (422), post in body.
        if response.status_code == 422 and active_comments:
            if "own pull request" in response.text.lower():
                active_event = "COMMENT"
            logger.warning(
                "GitHub rejected inline comments (422); retrying with summary-only body."
            )
            active_body = fallback_body or active_body
            active_comments = []
            inline_posted = 0
            response = await _post(active_event, active_body, [])

    _raise_for_github_error(response, f"posting review on {normalized}#{pr_number}")
    data = response.json()
    return {
        "id": data.get("id"),
        "html_url": data.get("html_url", ""),
        "state": data.get("state", ""),
        "posted_event": active_event,
        "inline_comments_posted": inline_posted,
    }
