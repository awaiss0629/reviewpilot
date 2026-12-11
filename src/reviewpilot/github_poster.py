"""GitHub PR review formatter, diff-hunk mapper, and GitHub Actions runner."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv

from reviewpilot.agent_team import review_pr_multi_agent
from reviewpilot.baseline_reviewer import configure_utf8_stdout, review_pr_baseline
from reviewpilot.github_client import fetch_pr_diff, submit_github_pr_review
from reviewpilot.llm import MissingGeminiKeyError
from reviewpilot.models import ReviewComment, ReviewResult, Verdict

_PLACEHOLDER_REPO = "your-username/reviewpilot-sandbox"
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_diff_right_lines(diff_text: str) -> dict[str, set[int]]:
    """Parse a unified git diff and return valid 1-based RIGHT-side line numbers per file."""
    lines_by_file: dict[str, set[int]] = {}
    current_file: str | None = None
    in_hunk = False
    right_line = 0

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current_file = None
            in_hunk = False
            continue
        if line.startswith("+++ b/"):
            current_file = line[len("+++ b/") :].strip()
            in_hunk = False
            continue
        if line.startswith("+++ /dev/null"):
            current_file = None
            in_hunk = False
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            right_line = int(hunk_match.group(1))
            right_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            in_hunk = right_count > 0
            continue

        if not (in_hunk and current_file):
            continue

        if line.startswith("+") and not line.startswith("+++"):
            lines_by_file.setdefault(current_file, set()).add(right_line)
            right_line += 1
        elif line.startswith(" "):
            lines_by_file.setdefault(current_file, set()).add(right_line)
            right_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif line.startswith("\\"):
            continue
        else:
            in_hunk = False

    return lines_by_file


def verdict_to_github_event(verdict: Verdict) -> str:
    """Map a ReviewResult verdict to GitHub's pull request review event enum."""
    return {
        "approve": "APPROVE",
        "request_changes": "REQUEST_CHANGES",
        "comment": "COMMENT",
    }.get(verdict, "COMMENT")


def _format_comment_markdown(comment: ReviewComment, *, include_location: bool) -> str:
    """Render a ReviewComment as GitHub-flavored Markdown."""
    prefix = f"`{comment.file}:{comment.line}` — " if include_location else ""
    return (
        f"{prefix}**[{comment.severity.upper()} | {comment.category}]** {comment.comment}\n\n"
        f"**Suggestion:** {comment.suggestion}"
    )


def _render_review_body(
    result: ReviewResult,
    extra_comments: list[ReviewComment],
    *,
    section_title: str,
) -> str:
    """Build the top-level Markdown review body."""
    verdict_label = result.verdict.upper().replace("_", " ")
    sections = [
        "## 🤖 ReviewPilot AI Code Review",
        (
            f"**Verdict:** `{verdict_label}` | "
            f"**Mode:** `{result.reviewer_mode}` | "
            f"**Model:** `{result.model_used}` | "
            f"**Latency:** `{result.latency_seconds:.2f}s`"
        ),
        f"### Summary\n{result.summary}",
    ]

    if result.linter_issues:
        linter_lines = [
            f"- `[{issue.tool}:{issue.code} | {issue.severity}]` "
            f"`{issue.file}:{issue.line}` — {issue.message}"
            for issue in result.linter_issues
        ]
        sections.append(
            f"### Static Linter Findings ({len(result.linter_issues)})\n"
            + "\n".join(linter_lines)
        )

    if extra_comments:
        rendered = [
            f"- {_format_comment_markdown(c, include_location=True)}"
            for c in extra_comments
        ]
        sections.append(f"### {section_title} ({len(extra_comments)})\n" + "\n\n".join(rendered))

    sections.append(
        "---\n*Automated review by [ReviewPilot](https://github.com/awaiss0629/reviewpilot) "
        "(MCP + LangGraph + ruff + bandit)*"
    )
    return "\n\n".join(sections)


def build_github_review_payload(result: ReviewResult, diff_text: str) -> dict[str, Any]:
    """Build a GitHub PR review payload routing in-hunk comments inline and others to body."""
    valid_lines = parse_diff_right_lines(diff_text)
    inline_comments: list[dict[str, Any]] = []
    summary_comments: list[ReviewComment] = []

    for comment in result.comments:
        if comment.line in valid_lines.get(comment.file, set()):
            inline_comments.append(
                {
                    "path": comment.file,
                    "line": comment.line,
                    "side": "RIGHT",
                    "body": _format_comment_markdown(comment, include_location=False),
                }
            )
        else:
            summary_comments.append(comment)

    body = _render_review_body(
        result,
        summary_comments,
        section_title="Additional Findings",
    )
    fallback_body = _render_review_body(
        result,
        result.comments,
        section_title="Review Comments",
    )

    return {
        "event": verdict_to_github_event(result.verdict),
        "body": body,
        "comments": inline_comments,
        "fallback_body": fallback_body,
    }


def _read_pr_number_from_event(event_path: str) -> int | None:
    """Extract a pull request number from a GitHub Actions event JSON file."""
    path = Path(event_path)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None

    for key in ("pull_request", "issue"):
        nested = payload.get(key)
        if isinstance(nested, dict) and isinstance(nested.get("number"), int):
            return nested["number"]
    number = payload.get("number")
    return number if isinstance(number, int) else None


def resolve_repo_and_pr(
    explicit_repo: str | None = None,
    explicit_pr: int | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, int]:
    """Resolve target repository and PR number from CLI args, GitHub Actions env, or .env."""
    environ = env if env is not None else os.environ

    repo = (explicit_repo or "").strip()
    if not repo:
        repo = environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        sandbox_repo = environ.get("SANDBOX_REPO", "").strip()
        if sandbox_repo and sandbox_repo != _PLACEHOLDER_REPO:
            repo = sandbox_repo
    if not repo:
        raise ValueError(
            "Repository not specified. Pass --repo owner/repo, run inside GitHub Actions, "
            "or set SANDBOX_REPO in .env."
        )

    pr_number = explicit_pr
    if pr_number is None:
        event_path = environ.get("GITHUB_EVENT_PATH", "").strip()
        if event_path:
            pr_number = _read_pr_number_from_event(event_path)
    if pr_number is None:
        raw_pr = environ.get("SANDBOX_PR_NUMBER", "").strip()
        if raw_pr.isdigit():
            pr_number = int(raw_pr)
    if pr_number is None or pr_number < 1:
        raise ValueError(
            "Pull request number not found. Pass --pr <number>, run on a pull_request "
            "GitHub Actions event, or set SANDBOX_PR_NUMBER in .env."
        )

    return repo, pr_number


async def run_and_post_review(
    *,
    repo: str,
    pr_number: int,
    mode: Literal["multi_agent", "baseline"] = "multi_agent",
    dry_run: bool = False,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Run ReviewPilot on a PR and optionally post the review to GitHub."""
    if mode == "baseline":
        result = await review_pr_baseline(repo=repo, pr_number=pr_number, use_cache=use_cache)
    else:
        result = await review_pr_multi_agent(repo=repo, pr_number=pr_number, use_cache=use_cache)

    diff_text = await fetch_pr_diff(repo=repo, pr_number=pr_number)
    payload = build_github_review_payload(result, diff_text)

    if dry_run:
        return {
            "dry_run": True,
            "repo": repo,
            "pr_number": pr_number,
            "review_result": result.model_dump(),
            "github_payload": {
                "event": payload["event"],
                "body": payload["body"],
                "comments": payload["comments"],
            },
        }

    post_info = await submit_github_pr_review(
        repo=repo,
        pr_number=pr_number,
        body=payload["body"],
        event=payload["event"],
        comments=payload["comments"],
        fallback_body=payload["fallback_body"],
    )
    return {
        **post_info,
        "dry_run": False,
        "repo": repo,
        "pr_number": pr_number,
        "verdict": result.verdict,
    }


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running ReviewPilot and posting PR reviews on GitHub."""
    configure_utf8_stdout()
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Run ReviewPilot on a pull request and post review comments to GitHub."
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="GitHub repo in 'owner/repo' format (auto-detected in GitHub Actions or .env).",
    )
    parser.add_argument(
        "--pr",
        type=int,
        default=None,
        help="Pull request number (auto-detected in GitHub Actions or .env).",
    )
    parser.add_argument(
        "--mode",
        choices=("multi_agent", "baseline"),
        default="multi_agent",
        help="Reviewer mode to run (default: multi_agent).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate the GitHub review payload without posting to GitHub.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the SQLite LLM cache and force fresh Gemini API calls.",
    )
    args = parser.parse_args(argv)

    try:
        repo, pr_number = resolve_repo_and_pr(args.repo, args.pr)
        outcome = asyncio.run(
            run_and_post_review(
                repo=repo,
                pr_number=pr_number,
                mode=args.mode,
                dry_run=args.dry_run,
                use_cache=not args.no_cache,
            )
        )
    except (MissingGeminiKeyError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(json.dumps(outcome, indent=2))
    else:
        print(
            f"Posted ReviewPilot review ({outcome['posted_event']}, "
            f"{outcome['inline_comments_posted']} inline comment(s)): "
            f"{outcome.get('html_url') or f'{repo}#{pr_number}'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
