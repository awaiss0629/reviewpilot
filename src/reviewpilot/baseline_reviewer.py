"""Single-prompt baseline PR reviewer powered by the ReviewPilot MCP server and Gemini."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult

from reviewpilot.llm import MissingGeminiKeyError, agenerate_structured
from reviewpilot.models import LinterIssue, LLMReviewOutput, ReviewResult
from reviewpilot.tracing import record_review_trace

_PLACEHOLDER_REPO = "your-username/reviewpilot-sandbox"
_MAX_CONTEXT_FILES = 5
_MAX_FILE_LINES = 400

_BASELINE_SYSTEM_PROMPT = """You are a senior software engineer reviewing a GitHub pull request.
Carefully inspect the changed files, unified diff, numbered file contents, and static linter results.
Focus on real defects in four areas:
1. Security (injection, unsafe eval/exec, hardcoded secrets, path traversal, auth bypass)
2. Logic & Bugs (division by zero, empty/null inputs, off-by-one errors, wrong conditions, unhandled exceptions)
3. Missing or broken tests for critical behavior
4. Meaningful readability or maintainability issues

Rules:
- Only cite file paths and 1-based line numbers directly supported by the provided diff or numbered file contents.
- Avoid trivial style nitpicks unless flagged by a linter or causing real confusion.
- Choose verdict='request_changes' for critical/high bugs or security risks, 'comment' for medium/low issues, and 'approve' if clean."""


def default_mcp_target() -> StdioServerParameters:
    """Build stdio launch parameters for the ReviewPilot MCP server."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "reviewpilot.mcp_server"],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def extract_mcp_text(result: CallToolResult) -> str:
    """Extract concatenated text blocks from an MCP CallToolResult."""
    parts = [
        block.text
        for block in result.content
        if getattr(block, "text", None) is not None
    ]
    if parts:
        return "\n".join(parts)
    if result.structured_content is not None:
        return json.dumps(result.structured_content, indent=2)
    return ""


def extract_mcp_list(result: CallToolResult) -> list[dict[str, Any]]:
    """Extract a list of dicts from an MCP CallToolResult."""
    structured = result.structured_content
    if isinstance(structured, dict) and isinstance(structured.get("result"), list):
        return structured["result"]
    if isinstance(structured, list):
        return structured

    raw_text = extract_mcp_text(result).strip()
    if not raw_text:
        return []
    parsed = json.loads(raw_text)
    if isinstance(parsed, dict) and isinstance(parsed.get("result"), list):
        return parsed["result"]
    if isinstance(parsed, list):
        return parsed
    return [parsed]


async def call_tool_or_raise(
    client: Client,
    name: str,
    arguments: dict[str, Any],
) -> CallToolResult:
    """Invoke an MCP tool and raise a clear RuntimeError if the tool returned an error."""
    result = await client.call_tool(name, arguments)
    if result.is_error:
        detail = extract_mcp_text(result) or f"Tool '{name}' failed."
        raise RuntimeError(detail)
    return result


def format_numbered_source(content: str) -> str:
    """Prefix each source line with its 1-based line number."""
    return "\n".join(
        f"{idx:4d} | {line}" for idx, line in enumerate(content.splitlines(), start=1)
    )


def _build_baseline_prompt(
    *,
    repo: str,
    pr_number: int,
    files: list[dict[str, Any]],
    diff_text: str,
    linter_issues: list[LinterIssue],
    numbered_files: dict[str, str],
) -> str:
    """Assemble the full single-prompt context sent to Gemini."""
    file_summary_lines = [
        f"- {item.get('filename')} [{item.get('status')}] "
        f"(+{item.get('additions', 0)} / -{item.get('deletions', 0)})"
        for item in files
    ]
    linter_lines = (
        [
            f"- [{issue.tool}:{issue.code} | {issue.severity}] "
            f"{issue.file}:{issue.line} — {issue.message}"
            for issue in linter_issues
        ]
        if linter_issues
        else ["- No ruff or bandit issues detected."]
    )

    numbered_sections = [
        f"### {path}\n```\n{format_numbered_source(source)}\n```"
        for path, source in numbered_files.items()
    ]

    sections = [
        f"## Pull Request: {repo}#{pr_number}",
        "## Changed Files\n" + ("\n".join(file_summary_lines) or "- (none)"),
        "## Static Linter Findings (ruff + bandit)\n" + "\n".join(linter_lines),
        f"## Unified Git Diff\n```diff\n{diff_text.strip() or '(empty diff)'}\n```",
    ]
    if numbered_sections:
        sections.append("## Numbered File Contents (1-based line numbers)\n" + "\n\n".join(numbered_sections))
    return "\n\n".join(sections)


async def _gather_pr_context(
    *,
    repo: str,
    pr_number: int,
    mcp_target: Any,
) -> tuple[list[dict[str, Any]], str, list[LinterIssue], dict[str, str]]:
    """Fetch PR files, diff, linter findings, and numbered source snippets via MCP."""
    target = mcp_target if mcp_target is not None else default_mcp_target()
    async with Client(target) as client:
        files_res = await call_tool_or_raise(
            client, "list_pr_files", {"repo": repo, "pr_number": pr_number}
        )
        diff_res = await call_tool_or_raise(
            client, "get_pr_diff", {"repo": repo, "pr_number": pr_number}
        )
        lint_res = await call_tool_or_raise(
            client, "run_linters", {"repo": repo, "pr_number": pr_number}
        )

        files = extract_mcp_list(files_res)
        diff_text = extract_mcp_text(diff_res)
        raw_lints = extract_mcp_list(lint_res)
        linter_issues = [LinterIssue.model_validate(item) for item in raw_lints]

        numbered_files: dict[str, str] = {}
        readable = [
            item
            for item in files
            if item.get("status") != "removed" and item.get("filename")
        ][:_MAX_CONTEXT_FILES]
        for item in readable:
            path = str(item["filename"])
            read_args: dict[str, Any] = {"repo": repo, "path": path}
            if item.get("ref"):
                read_args["ref"] = str(item["ref"])
            file_res = await call_tool_or_raise(client, "read_file", read_args)
            content = extract_mcp_text(file_res)
            if len(content.splitlines()) <= _MAX_FILE_LINES:
                numbered_files[path] = content

    return files, diff_text, linter_issues, numbered_files


async def review_pr_baseline(
    repo: str,
    pr_number: int,
    *,
    use_cache: bool = True,
    mcp_target: Any = None,
    llm_client: Any = None,
    cache_path: Path | None = None,
    primary_model: str | None = None,
    fallback_model: str | None = None,
) -> ReviewResult:
    """Run the single-prompt baseline reviewer on a GitHub pull request."""
    started = time.perf_counter()
    files, diff_text, linter_issues, numbered_files = await _gather_pr_context(
        repo=repo,
        pr_number=pr_number,
        mcp_target=mcp_target,
    )
    prompt = _build_baseline_prompt(
        repo=repo,
        pr_number=pr_number,
        files=files,
        diff_text=diff_text,
        linter_issues=linter_issues,
        numbered_files=numbered_files,
    )
    llm_output, meta = await agenerate_structured(
        prompt,
        LLMReviewOutput,
        system_prompt=_BASELINE_SYSTEM_PROMPT,
        use_cache=use_cache,
        primary_model=primary_model,
        fallback_model=fallback_model,
        client=llm_client,
        cache_path=cache_path,
    )
    total_latency = round(time.perf_counter() - started, 4)

    return ReviewResult(
        repo=repo,
        pr_number=pr_number,
        reviewer_mode="baseline",
        verdict=llm_output.verdict,
        summary=llm_output.summary,
        comments=llm_output.comments,
        linter_issues=linter_issues,
        model_used=meta.model_used,
        cached=meta.cached,
        latency_seconds=total_latency,
    )


def format_review_report(result: ReviewResult) -> str:
    """Format a ReviewResult into a readable terminal report."""
    lines = [
        f"=== ReviewPilot ({result.reviewer_mode}) : {result.repo}#{result.pr_number} ===",
        f"Verdict : {result.verdict.upper()}",
        f"Model   : {result.model_used} (cached={result.cached}, {result.latency_seconds:.2f}s)",
        "",
        "Summary:",
        f"  {result.summary}",
        "",
        f"Linter Issues ({len(result.linter_issues)}):",
    ]
    if not result.linter_issues:
        lines.append("  (none)")
    else:
        for issue in result.linter_issues:
            lines.append(
                f"  - [{issue.tool}:{issue.code} | {issue.severity}] "
                f"{issue.file}:{issue.line} — {issue.message}"
            )

    lines.append("")
    lines.append(f"AI Review Comments ({len(result.comments)}):")
    if not result.comments:
        lines.append("  (none)")
    else:
        for idx, comment in enumerate(result.comments, start=1):
            lines.append(
                f"  {idx}. [{comment.severity.upper()} | {comment.category}] "
                f"{comment.file}:{comment.line}"
            )
            lines.append(f"     Issue     : {comment.comment}")
            lines.append(f"     Suggestion: {comment.suggestion}")
    return "\n".join(lines)


def configure_utf8_stdout() -> None:
    """Ensure Windows PowerShell stdout handles Unicode diffs/reviews safely."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def parse_default_pr(raw: str | None) -> int | None:
    """Parse SANDBOX_PR_NUMBER from environment/.env when valid."""
    if not raw or not raw.strip().isdigit():
        return None
    pr_num = int(raw.strip())
    return pr_num if pr_num >= 1 else None


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the ReviewPilot baseline reviewer."""
    configure_utf8_stdout()
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Run the Phase 2 single-prompt baseline PR reviewer."
    )
    parser.add_argument(
        "--repo",
        default=os.getenv("SANDBOX_REPO", ""),
        help="GitHub repo in 'owner/repo' format (defaults to SANDBOX_REPO in .env).",
    )
    parser.add_argument(
        "--pr",
        type=int,
        default=parse_default_pr(os.getenv("SANDBOX_PR_NUMBER")),
        help="Pull request number (defaults to SANDBOX_PR_NUMBER in .env).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full ReviewResult as formatted JSON.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the SQLite LLM cache and force a fresh Gemini API call.",
    )
    args = parser.parse_args(argv)

    repo = (args.repo or "").strip()
    if not repo or repo == _PLACEHOLDER_REPO:
        print(
            "No sandbox repo configured. Set SANDBOX_REPO in .env or pass --repo owner/repo.",
            file=sys.stderr,
        )
        return 1
    if args.pr is None or args.pr < 1:
        print(
            "Invalid or missing PR number. Set SANDBOX_PR_NUMBER in .env or pass --pr <number>.",
            file=sys.stderr,
        )
        return 1

    try:
        result = asyncio.run(
            review_pr_baseline(
                repo=repo,
                pr_number=args.pr,
                use_cache=not args.no_cache,
            )
        )
    except (MissingGeminiKeyError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        record_review_trace(result, source="cli")
    except Exception:
        pass

    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(format_review_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
