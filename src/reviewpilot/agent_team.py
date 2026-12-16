"""LangGraph multi-agent PR reviewer orchestrated over the ReviewPilot MCP server."""

from __future__ import annotations

import argparse
import asyncio
import operator
import os
import sys
import time
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from dotenv import load_dotenv
from langgraph.graph import END, START, StateGraph
from mcp import Client

from reviewpilot.baseline_reviewer import (
    call_tool_or_raise,
    configure_utf8_stdout,
    default_mcp_target,
    extract_mcp_list,
    extract_mcp_text,
    format_numbered_source,
    format_review_report,
    parse_default_pr,
)
from reviewpilot.llm import DEFAULT_PRIMARY_MODEL, MissingGeminiKeyError, agenerate_structured
from reviewpilot.models import (
    AgentNodeTrace,
    Category,
    DraftComment,
    FormatterOutput,
    LinterIssue,
    LLMCallMetadata,
    ReviewComment,
    ReviewResult,
    SpecialistOutput,
    TriageOutput,
    Verdict,
    VerifierOutput,
)
from reviewpilot.tracing import record_review_trace

_PLACEHOLDER_REPO = "your-username/reviewpilot-sandbox"
_MAX_CONTEXT_FILES = 8
_MAX_FILE_LINES = 500

_TRIAGE_SYSTEM_PROMPT = """You are the Triage lead for an AI code review team.
Classify every changed file by risk ('high', 'medium', or 'low'), decide whether it needs code review (review=true for source code/tests/configs, false for lockfiles/generated artifacts), and summarize the PR in 1-2 sentences."""

_SECURITY_SYSTEM_PROMPT = """You are the Security specialist reviewer on a code review team.
Inspect ONLY security issues: injection, unsafe eval/exec, subprocess shell=True, hardcoded secrets, path traversal, auth/permission flaws, and Bandit findings.
Rules:
- Only cite file paths and 1-based line numbers directly visible in the numbered source or diff.
- Provide an exact code snippet from that line in 'evidence'.
- Always use category='security'.
- If there are NO real security issues, return comments=[]. Do NOT invent issues."""

_LOGIC_SYSTEM_PROMPT = """You are the Logic & Bugs specialist reviewer on a code review team.
Inspect ONLY correctness and runtime bugs: division by zero, empty/null/None inputs, off-by-one errors, inverted conditions, state corruption, unhandled exceptions, and Ruff bugbear/undefined-name errors.
Rules:
- Only cite file paths and 1-based line numbers directly visible in the numbered source or diff.
- Provide an exact code snippet from that line in 'evidence'.
- Always use category='bug'.
- If there are NO real logic bugs, return comments=[]. Do NOT invent issues."""

_TESTS_READABILITY_SYSTEM_PROMPT = """You are the Tests & Readability specialist reviewer on a code review team.
Inspect ONLY missing/weak test coverage for important changed logic and substantive readability or maintainability issues (such as confusing naming, dead code, or misleading control flow).
Rules:
- Only cite file paths and 1-based line numbers directly visible in the numbered source or diff.
- Provide an exact code snippet from that line in 'evidence'.
- Use category='tests' or category='readability'.
- Avoid trivial formatting nitpicks. If test coverage and readability are solid, return comments=[]."""

_VERIFIER_SYSTEM_PROMPT = """You are the Verifier auditing candidate comments from specialist reviewers.
For each indexed candidate comment [0..N-1], verify against the numbered file contents, diff, and linter findings:
1. Does the cited file and 1-based line number actually contain the quoted code evidence?
2. Is this a genuine defect rather than a hallucination, speculative nitpick, or false positive?
3. If two candidates point to the exact same bug on the same lines, keep only the clearest one and set keep=false on the duplicate.
Set keep=true only for well-evidenced, accurate findings, and correct 'corrected_line' if it is off by 1-2 lines."""

_FORMATTER_SYSTEM_PROMPT = """You are the Formatter producing the final PR verdict and concise executive summary.
Base your summary strictly on the triage overview, verified review comments, and static linter findings.
Choose verdict='request_changes' if there are critical/high bugs or security risks, 'comment' for medium/low issues, or 'approve' if clean."""


class ReviewGraphState(TypedDict, total=False):
    """Shared state passed across the 6-node LangGraph PR review pipeline."""

    repo: str
    pr_number: int
    pr_files: list[dict[str, Any]]
    diff_text: str
    linter_issues: list[LinterIssue]
    numbered_files: dict[str, str]
    file_line_counts: dict[str, int]
    triage: TriageOutput
    draft_comments: Annotated[list[DraftComment], operator.add]
    llm_calls: Annotated[list[LLMCallMetadata], operator.add]
    agent_trace: Annotated[list[AgentNodeTrace], operator.add]
    verified_comments: list[ReviewComment]
    verdict: Verdict
    summary: str


def _format_linters_block(linter_issues: list[LinterIssue]) -> str:
    if not linter_issues:
        return "- No ruff or bandit issues detected."
    return "\n".join(
        f"- [{issue.tool}:{issue.code} | {issue.severity}] "
        f"{issue.file}:{issue.line} — {issue.message}"
        for issue in linter_issues
    )


def _format_numbered_files_block(numbered_files: dict[str, str]) -> str:
    if not numbered_files:
        return "(no readable source files)"
    return "\n\n".join(
        f"### {path}\n```\n{format_numbered_source(source)}\n```"
        for path, source in numbered_files.items()
    )


def _filter_linters_for_agent(
    agent_name: Literal["security", "logic", "tests_readability"],
    linter_issues: list[LinterIssue],
) -> list[LinterIssue]:
    if agent_name == "security":
        return [i for i in linter_issues if i.tool == "bandit"]
    if agent_name == "logic":
        return [i for i in linter_issues if i.tool == "ruff"]
    return linter_issues


def _reviewable_paths(state: ReviewGraphState) -> list[str]:
    """Resolve non-removed reviewable file paths from triage or PR metadata."""
    pr_files = state.get("pr_files", [])
    removed = {str(f["filename"]) for f in pr_files if f.get("status") == "removed"}
    triage = state.get("triage")
    if triage and triage.files:
        selected = [
            f.filename
            for f in triage.files
            if f.review and f.filename and f.filename not in removed
        ]
        if selected:
            return selected
    return [
        str(f["filename"])
        for f in pr_files
        if f.get("status") != "removed" and f.get("filename")
    ]


def _make_specialist_node(
    *,
    agent_name: Literal["security", "logic", "tests_readability"],
    node_name: str,
    system_prompt: str,
    allowed_categories: tuple[Category, ...],
    use_cache: bool,
    llm_client: Any,
    cache_path: Path | None,
    primary_model: str | None = None,
    fallback_model: str | None = None,
):
    """Create a parallel specialist reviewer node parameterized by domain."""

    async def specialist_node(state: ReviewGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        repo = state["repo"]
        pr_number = state["pr_number"]
        diff_text = state.get("diff_text", "")
        reviewable = _reviewable_paths(state)

        if not reviewable and not diff_text.strip():
            elapsed = round(time.perf_counter() - started, 4)
            return {
                "draft_comments": [],
                "llm_calls": [],
                "agent_trace": [
                    AgentNodeTrace(
                        node=node_name,
                        duration_seconds=elapsed,
                        detail="Skipped (no reviewable files or diff)",
                    )
                ],
            }

        triage = state.get("triage")
        triage_lines = (
            [f"- {f.filename}: risk={f.risk}, review={f.review} ({f.reason})" for f in triage.files]
            if triage and triage.files
            else ["- (none)"]
        )
        all_numbered = state.get("numbered_files", {})
        scoped_numbered = {
            path: all_numbered[path] for path in reviewable if path in all_numbered
        } or all_numbered
        domain_linters = _filter_linters_for_agent(
            agent_name, state.get("linter_issues", [])
        )

        prompt = "\n\n".join(
            [
                f"## Pull Request: {repo}#{pr_number}",
                f"## Triage Overview\n{triage.pr_overview if triage else ''}\n"
                + "\n".join(triage_lines),
                "## Relevant Static Linter Findings\n" + _format_linters_block(domain_linters),
                f"## Unified Git Diff\n```diff\n{diff_text.strip() or '(empty diff)'}\n```",
                "## Numbered File Contents (1-based line numbers)\n"
                + _format_numbered_files_block(scoped_numbered),
            ]
        )

        output, meta = await agenerate_structured(
            prompt,
            SpecialistOutput,
            system_prompt=system_prompt,
            use_cache=use_cache,
            primary_model=primary_model,
            fallback_model=fallback_model,
            client=llm_client,
            cache_path=cache_path,
        )

        drafts: list[DraftComment] = []
        for item in output.comments:
            category: Category = (
                item.category
                if item.category in allowed_categories
                else allowed_categories[0]
            )
            drafts.append(
                DraftComment(
                    agent=agent_name,
                    file=item.file.strip(),
                    line=item.line,
                    severity=item.severity,
                    category=category,
                    evidence=item.evidence.strip(),
                    comment=item.comment.strip(),
                    suggestion=item.suggestion.strip(),
                )
            )

        elapsed = round(time.perf_counter() - started, 4)
        return {
            "draft_comments": drafts,
            "llm_calls": [meta],
            "agent_trace": [
                AgentNodeTrace(
                    node=node_name,
                    duration_seconds=elapsed,
                    model_used=meta.model_used,
                    cached=meta.cached,
                    detail=f"Produced {len(drafts)} draft comment(s)",
                )
            ],
        }

    return specialist_node


def _filter_drafts_stage_a(
    drafts: list[DraftComment],
    valid_files: set[str],
    file_line_counts: dict[str, int],
) -> tuple[list[DraftComment], int]:
    """Deterministically drop drafts with invalid files, out-of-bounds lines, or empty evidence."""
    kept: list[DraftComment] = []
    seen: set[tuple[str, int, str, str]] = set()
    dropped = 0

    for draft in drafts:
        if draft.file not in valid_files:
            dropped += 1
            continue
        max_lines = file_line_counts.get(draft.file)
        if draft.line < 1 or (max_lines is not None and max_lines > 0 and draft.line > max_lines):
            dropped += 1
            continue
        if not draft.evidence.strip() or not draft.comment.strip():
            dropped += 1
            continue
        dedup_key = (draft.file, draft.line, draft.category, draft.comment.strip().lower())
        if dedup_key in seen:
            dropped += 1
            continue
        seen.add(dedup_key)
        kept.append(draft)

    return kept, dropped


def _resolve_final_verdict(
    llm_verdict: Verdict,
    verified_comments: list[ReviewComment],
    linter_issues: list[LinterIssue],
) -> Verdict:
    """Enforce deterministic safety bounds on the final PR verdict."""
    has_severe_comment = any(c.severity in {"critical", "high"} for c in verified_comments)
    has_severe_bandit = any(
        i.tool == "bandit" and i.severity in {"critical", "high"} for i in linter_issues
    )
    if has_severe_comment or has_severe_bandit:
        return "request_changes"
    if not verified_comments and not linter_issues:
        return "approve"
    if llm_verdict == "approve":
        return "comment"
    return llm_verdict


def build_review_graph(
    *,
    mcp_client: Client,
    use_cache: bool = True,
    llm_client: Any = None,
    cache_path: Path | None = None,
    primary_model: str | None = None,
    fallback_model: str | None = None,
):
    """Compile the 6-node LangGraph multi-agent PR review workflow."""

    async def triage_node(state: ReviewGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        repo = state["repo"]
        pr_number = state["pr_number"]

        files_res = await call_tool_or_raise(
            mcp_client, "list_pr_files", {"repo": repo, "pr_number": pr_number}
        )
        diff_res = await call_tool_or_raise(
            mcp_client, "get_pr_diff", {"repo": repo, "pr_number": pr_number}
        )
        lint_res = await call_tool_or_raise(
            mcp_client, "run_linters", {"repo": repo, "pr_number": pr_number}
        )

        pr_files = extract_mcp_list(files_res)
        diff_text = extract_mcp_text(diff_res)
        linter_issues = [LinterIssue.model_validate(item) for item in extract_mcp_list(lint_res)]

        numbered_files: dict[str, str] = {}
        file_line_counts: dict[str, int] = {}
        readable = [
            item for item in pr_files if item.get("status") != "removed" and item.get("filename")
        ][:_MAX_CONTEXT_FILES]
        for item in readable:
            path = str(item["filename"])
            read_args: dict[str, Any] = {"repo": repo, "path": path}
            if item.get("ref"):
                read_args["ref"] = str(item["ref"])
            file_res = await call_tool_or_raise(mcp_client, "read_file", read_args)
            content = extract_mcp_text(file_res)
            lines = content.splitlines()
            file_line_counts[path] = len(lines)
            if len(lines) <= _MAX_FILE_LINES:
                numbered_files[path] = content

        if not pr_files:
            elapsed = round(time.perf_counter() - started, 4)
            triage_out = TriageOutput(pr_overview="No changed files in PR.", files=[])
            return {
                "pr_files": pr_files,
                "diff_text": diff_text,
                "linter_issues": linter_issues,
                "numbered_files": numbered_files,
                "file_line_counts": file_line_counts,
                "triage": triage_out,
                "llm_calls": [],
                "agent_trace": [
                    AgentNodeTrace(
                        node="triage",
                        duration_seconds=elapsed,
                        detail="No changed files in PR",
                    )
                ],
            }

        file_lines = [
            f"- {f.get('filename')} [{f.get('status')}] "
            f"(+{f.get('additions', 0)} / -{f.get('deletions', 0)})"
            for f in pr_files
        ]
        prompt = "\n\n".join(
            [
                f"## Pull Request: {repo}#{pr_number}",
                "## Changed Files\n" + "\n".join(file_lines),
                "## Static Linter Findings\n" + _format_linters_block(linter_issues),
                f"## Unified Git Diff (truncated if huge)\n```diff\n{diff_text[:12000].strip() or '(empty diff)'}\n```",
            ]
        )
        triage_out, meta = await agenerate_structured(
            prompt,
            TriageOutput,
            system_prompt=_TRIAGE_SYSTEM_PROMPT,
            use_cache=use_cache,
            primary_model=primary_model,
            fallback_model=fallback_model,
            client=llm_client,
            cache_path=cache_path,
        )
        elapsed = round(time.perf_counter() - started, 4)
        return {
            "pr_files": pr_files,
            "diff_text": diff_text,
            "linter_issues": linter_issues,
            "numbered_files": numbered_files,
            "file_line_counts": file_line_counts,
            "triage": triage_out,
            "llm_calls": [meta],
            "agent_trace": [
                AgentNodeTrace(
                    node="triage",
                    duration_seconds=elapsed,
                    model_used=meta.model_used,
                    cached=meta.cached,
                    detail=f"Triaged {len(pr_files)} file(s), {len(linter_issues)} linter issue(s)",
                )
            ],
        }

    async def verifier_node(state: ReviewGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        pr_files = state.get("pr_files", [])
        valid_files = {str(f["filename"]) for f in pr_files if f.get("filename")}
        file_line_counts = state.get("file_line_counts", {})
        drafts = state.get("draft_comments", [])

        candidates, stage_a_dropped = _filter_drafts_stage_a(
            drafts, valid_files, file_line_counts
        )
        if not candidates:
            elapsed = round(time.perf_counter() - started, 4)
            return {
                "verified_comments": [],
                "llm_calls": [],
                "agent_trace": [
                    AgentNodeTrace(
                        node="verifier",
                        duration_seconds=elapsed,
                        detail=f"Stage A dropped {stage_a_dropped}; 0 candidates to audit",
                    )
                ],
            }

        candidates_text = "\n\n".join(
            f"[{idx}] agent={c.agent} | file={c.file}:{c.line} | "
            f"severity={c.severity} | category={c.category}\n"
            f"    evidence  : {c.evidence}\n"
            f"    comment   : {c.comment}\n"
            f"    suggestion: {c.suggestion}"
            for idx, c in enumerate(candidates)
        )
        prompt = "\n\n".join(
            [
                f"## Candidate Comments ({len(candidates)})\n{candidates_text}",
                "## Static Linter Findings\n"
                + _format_linters_block(state.get("linter_issues", [])),
                f"## Unified Git Diff\n```diff\n{state.get('diff_text', '').strip() or '(empty diff)'}\n```",
                "## Numbered File Contents (1-based line numbers)\n"
                + _format_numbered_files_block(state.get("numbered_files", {})),
            ]
        )
        verifier_out, meta = await agenerate_structured(
            prompt,
            VerifierOutput,
            system_prompt=_VERIFIER_SYSTEM_PROMPT,
            use_cache=use_cache,
            primary_model=primary_model,
            fallback_model=fallback_model,
            client=llm_client,
            cache_path=cache_path,
        )

        verified: list[ReviewComment] = []
        seen_indices: set[int] = set()
        for decision in verifier_out.decisions:
            idx = decision.index
            if idx < 0 or idx >= len(candidates) or idx in seen_indices:
                continue
            seen_indices.add(idx)
            if not decision.keep:
                continue

            cand = candidates[idx]
            max_lines = file_line_counts.get(cand.file)
            line_valid = decision.corrected_line >= 1 and (
                max_lines is None or max_lines <= 0 or decision.corrected_line <= max_lines
            )
            final_line = decision.corrected_line if line_valid else cand.line
            verified.append(
                ReviewComment(
                    file=cand.file,
                    line=final_line,
                    severity=decision.severity,
                    category=cand.category,
                    comment=cand.comment,
                    suggestion=cand.suggestion,
                )
            )

        verified.sort(key=lambda c: (c.file, c.line, c.category))
        elapsed = round(time.perf_counter() - started, 4)
        llm_dropped = len(candidates) - len(verified)
        return {
            "verified_comments": verified,
            "llm_calls": [meta],
            "agent_trace": [
                AgentNodeTrace(
                    node="verifier",
                    duration_seconds=elapsed,
                    model_used=meta.model_used,
                    cached=meta.cached,
                    detail=(
                        f"Kept {len(verified)}/{len(drafts)} "
                        f"(stage_a_dropped={stage_a_dropped}, llm_dropped={llm_dropped})"
                    ),
                )
            ],
        }

    async def formatter_node(state: ReviewGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        pr_files = state.get("pr_files", [])
        verified = state.get("verified_comments", [])
        linter_issues = state.get("linter_issues", [])
        triage = state.get("triage")

        if not pr_files and not verified and not linter_issues:
            elapsed = round(time.perf_counter() - started, 4)
            return {
                "verdict": "approve",
                "summary": "No changed files or review issues were detected in this pull request.",
                "llm_calls": [],
                "agent_trace": [
                    AgentNodeTrace(
                        node="formatter",
                        duration_seconds=elapsed,
                        detail="Clean empty PR approved",
                    )
                ],
            }

        verified_block = (
            "\n".join(
                f"- [{c.severity} | {c.category}] {c.file}:{c.line} — {c.comment}"
                for c in verified
            )
            if verified
            else "- No verified review issues."
        )
        prompt = "\n\n".join(
            [
                f"## Pull Request: {state['repo']}#{state['pr_number']}",
                f"## Triage Overview\n{triage.pr_overview if triage else ''}",
                f"## Verified Review Comments ({len(verified)})\n{verified_block}",
                "## Static Linter Findings\n" + _format_linters_block(linter_issues),
            ]
        )
        fmt_out, meta = await agenerate_structured(
            prompt,
            FormatterOutput,
            system_prompt=_FORMATTER_SYSTEM_PROMPT,
            use_cache=use_cache,
            primary_model=primary_model,
            fallback_model=fallback_model,
            client=llm_client,
            cache_path=cache_path,
        )
        final_verdict = _resolve_final_verdict(fmt_out.verdict, verified, linter_issues)
        elapsed = round(time.perf_counter() - started, 4)
        return {
            "verdict": final_verdict,
            "summary": fmt_out.summary.strip(),
            "llm_calls": [meta],
            "agent_trace": [
                AgentNodeTrace(
                    node="formatter",
                    duration_seconds=elapsed,
                    model_used=meta.model_used,
                    cached=meta.cached,
                    detail=f"Verdict={final_verdict}, comments={len(verified)}",
                )
            ],
        }

    security_node = _make_specialist_node(
        agent_name="security",
        node_name="security_reviewer",
        system_prompt=_SECURITY_SYSTEM_PROMPT,
        allowed_categories=("security",),
        use_cache=use_cache,
        llm_client=llm_client,
        cache_path=cache_path,
        primary_model=primary_model,
        fallback_model=fallback_model,
    )
    logic_node = _make_specialist_node(
        agent_name="logic",
        node_name="logic_reviewer",
        system_prompt=_LOGIC_SYSTEM_PROMPT,
        allowed_categories=("bug",),
        use_cache=use_cache,
        llm_client=llm_client,
        cache_path=cache_path,
        primary_model=primary_model,
        fallback_model=fallback_model,
    )
    tests_node = _make_specialist_node(
        agent_name="tests_readability",
        node_name="tests_readability_reviewer",
        system_prompt=_TESTS_READABILITY_SYSTEM_PROMPT,
        allowed_categories=("tests", "readability"),
        use_cache=use_cache,
        llm_client=llm_client,
        cache_path=cache_path,
        primary_model=primary_model,
        fallback_model=fallback_model,
    )

    builder = StateGraph(ReviewGraphState)
    builder.add_node("triage", triage_node)
    builder.add_node("security_reviewer", security_node)
    builder.add_node("logic_reviewer", logic_node)
    builder.add_node("tests_readability_reviewer", tests_node)
    builder.add_node("verifier", verifier_node)
    builder.add_node("formatter", formatter_node)

    builder.add_edge(START, "triage")
    builder.add_edge("triage", "security_reviewer")
    builder.add_edge("triage", "logic_reviewer")
    builder.add_edge("triage", "tests_readability_reviewer")
    builder.add_edge(
        ["security_reviewer", "logic_reviewer", "tests_readability_reviewer"],
        "verifier",
    )
    builder.add_edge("verifier", "formatter")
    builder.add_edge("formatter", END)

    return builder.compile()


def unwrap_exception_group(exc: BaseException) -> BaseException:
    """Unwrap single-child BaseExceptionGroup wrappers raised by AnyIO task groups."""
    current = exc
    while isinstance(current, BaseExceptionGroup) and len(current.exceptions) == 1:
        current = current.exceptions[0]
    return current


async def review_pr_multi_agent(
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
    """Run the 6-node LangGraph multi-agent reviewer over one shared MCP session."""
    started = time.perf_counter()
    target = mcp_target if mcp_target is not None else default_mcp_target()

    try:
        async with Client(target) as mcp_client:
            graph = build_review_graph(
                mcp_client=mcp_client,
                use_cache=use_cache,
                llm_client=llm_client,
                cache_path=cache_path,
                primary_model=primary_model,
                fallback_model=fallback_model,
            )
            final_state = await graph.ainvoke(
                {"repo": repo, "pr_number": pr_number},
                config={"max_concurrency": 3},
            )
    except BaseExceptionGroup as exc:
        unwrapped = unwrap_exception_group(exc)
        if isinstance(unwrapped, Exception):
            raise unwrapped from None
        raise

    llm_calls: list[LLMCallMetadata] = final_state.get("llm_calls", [])
    models_used = list(dict.fromkeys(c.model_used for c in llm_calls if c.model_used))
    model_summary = ", ".join(models_used) if models_used else DEFAULT_PRIMARY_MODEL
    all_cached = bool(llm_calls) and all(c.cached for c in llm_calls)
    total_latency = round(time.perf_counter() - started, 4)

    return ReviewResult(
        repo=repo,
        pr_number=pr_number,
        reviewer_mode="multi_agent",
        verdict=final_state.get("verdict", "comment"),
        summary=final_state.get("summary", ""),
        comments=final_state.get("verified_comments", []),
        linter_issues=final_state.get("linter_issues", []),
        model_used=model_summary,
        cached=all_cached,
        latency_seconds=total_latency,
        agent_trace=final_state.get("agent_trace", []),
    )


def format_multi_agent_report(result: ReviewResult) -> str:
    """Format a multi-agent ReviewResult with per-node trace telemetry."""
    base = format_review_report(result)
    if not result.agent_trace:
        return base
    trace_lines = ["", f"Agent Trace ({len(result.agent_trace)} nodes):"]
    for item in result.agent_trace:
        model_info = f"model={item.model_used}, cached={item.cached}, " if item.model_used else ""
        trace_lines.append(
            f"  - {item.node}: {item.duration_seconds:.2f}s "
            f"({model_info}{item.detail})"
        )
    return base + "\n" + "\n".join(trace_lines)


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the ReviewPilot Phase 3 LangGraph agent team."""
    configure_utf8_stdout()
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Run the Phase 3 LangGraph multi-agent PR reviewer."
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
        "--pretty",
        action="store_true",
        help="Print a human-readable terminal summary instead of structured JSON.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the SQLite LLM cache and force fresh Gemini API calls.",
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
            review_pr_multi_agent(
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

    if args.pretty:
        print(format_multi_agent_report(result))
    else:
        print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
