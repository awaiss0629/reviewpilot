"""Benchmark runner and scoring engine comparing Baseline vs Multi-Agent reviewers."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import statistics
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from reviewpilot import github_client
from reviewpilot.agent_team import review_pr_multi_agent
from reviewpilot.baseline_reviewer import configure_utf8_stdout, review_pr_baseline
from reviewpilot.benchmark_data import (
    BenchmarkPR,
    PlantedBug,
    build_pr_diff,
    build_pr_file_entries,
    select_benchmark_prs,
)
from reviewpilot.llm import MissingGeminiKeyError
from reviewpilot.mcp_server import mcp
from reviewpilot.models import ReviewComment, ReviewResult
from reviewpilot.tracing import import_eval_results_to_traces

DEFAULT_EVAL_PRIMARY_MODEL = "gemini-3.5-flash-lite"
DEFAULT_EVAL_FALLBACK_MODEL = "gemini-3.1-flash-lite"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[2] / "results"


class ScoredPRRun(BaseModel):
    """Evaluation outcome for one reviewer mode on one benchmark PR."""

    pr_id: str
    pr_number: int
    title: str
    is_clean: bool
    suite_category: str
    reviewer_mode: str
    total_planted_bugs: int
    matched_bug_ids: list[str] = Field(default_factory=list)
    missed_bug_ids: list[str] = Field(default_factory=list)
    total_comments: int = 0
    true_positive_comments: int = 0
    unmatched_comments: int = 0
    verdict: str = ""
    verdict_correct: bool = False
    latency_seconds: float = 0.0
    model_used: str = ""
    cached: bool = False
    error: str = ""
    review_result: dict[str, Any] | None = None


class ModeSummary(BaseModel):
    """Aggregate benchmark metrics for a reviewer mode."""

    reviewer_mode: str
    prs_evaluated: int
    buggy_prs: int
    clean_prs: int
    failed_prs: int
    total_planted_bugs: int
    bugs_caught: int
    bug_recall_pct: float
    total_comments: int
    true_positive_comments: int
    unmatched_comments: int
    precision_pct: float
    f1_pct: float
    clean_pr_false_comments: int
    clean_pr_approved: int
    clean_pr_approval_pct: float
    verdict_accuracy_pct: float
    avg_latency_seconds: float
    median_latency_seconds: float
    category_recall: dict[str, dict[str, Any]] = Field(default_factory=dict)


class EvalReport(BaseModel):
    """Full benchmark evaluation report saved to JSON and Markdown."""

    generated_at: str
    primary_model: str
    fallback_model: str
    total_prs: int
    summaries: dict[str, ModeSummary]
    runs: list[ScoredPRRun]


def comment_matches_bug(
    comment: ReviewComment,
    bug: PlantedBug,
    *,
    line_tolerance: int = 3,
) -> bool:
    """Return True when a review comment matches a planted bug's file, line span, and keywords."""
    if comment.file.strip().lstrip("/") != bug.file.strip().lstrip("/"):
        return False
    if not (bug.line_start - line_tolerance <= comment.line <= bug.line_end + line_tolerance):
        return False
    haystack = f"{comment.comment} {comment.suggestion}".lower()
    return any(keyword.lower() in haystack for keyword in bug.keywords)


def score_review(pr: BenchmarkPR, result: ReviewResult) -> ScoredPRRun:
    """Score one ReviewResult against a BenchmarkPR's ground-truth planted bugs."""
    matched_bugs: set[str] = set()
    tp_comments = 0
    unmatched_comments = 0

    for comment in result.comments:
        hits = [bug.bug_id for bug in pr.planted_bugs if comment_matches_bug(comment, bug)]
        if hits:
            tp_comments += 1
            matched_bugs.update(hits)
        else:
            unmatched_comments += 1

    matched_bug_ids = [b.bug_id for b in pr.planted_bugs if b.bug_id in matched_bugs]
    missed_bug_ids = [b.bug_id for b in pr.planted_bugs if b.bug_id not in matched_bugs]
    verdict_correct = (
        result.verdict == "approve"
        if pr.is_clean
        else result.verdict in {"request_changes", "comment"}
    )

    return ScoredPRRun(
        pr_id=pr.pr_id,
        pr_number=pr.pr_number,
        title=pr.title,
        is_clean=pr.is_clean,
        suite_category=pr.suite_category,
        reviewer_mode=result.reviewer_mode,
        total_planted_bugs=len(pr.planted_bugs),
        matched_bug_ids=matched_bug_ids,
        missed_bug_ids=missed_bug_ids,
        total_comments=len(result.comments),
        true_positive_comments=tp_comments,
        unmatched_comments=unmatched_comments,
        verdict=result.verdict,
        verdict_correct=verdict_correct,
        latency_seconds=result.latency_seconds,
        model_used=result.model_used,
        cached=result.cached,
        review_result=result.model_dump(),
    )


def _pct(numerator: int, denominator: int) -> float:
    return round((numerator / denominator) * 100.0, 1) if denominator > 0 else 0.0


def aggregate_metrics(mode: str, runs: list[ScoredPRRun]) -> ModeSummary:
    """Aggregate per-PR scored runs into summary metrics for one reviewer mode."""
    ok_runs = [r for r in runs if not r.error]
    failed_prs = len(runs) - len(ok_runs)

    buggy_runs = [r for r in ok_runs if not r.is_clean]
    clean_runs = [r for r in ok_runs if r.is_clean]

    total_bugs = sum(r.total_planted_bugs for r in ok_runs)
    bugs_caught = sum(len(r.matched_bug_ids) for r in ok_runs)
    total_comments = sum(r.total_comments for r in ok_runs)
    tp_comments = sum(r.true_positive_comments for r in ok_runs)
    unmatched_comments = sum(r.unmatched_comments for r in ok_runs)

    recall = _pct(bugs_caught, total_bugs)
    precision = _pct(tp_comments, total_comments)
    f1 = (
        round((2.0 * precision * recall) / (precision + recall), 1)
        if (precision + recall) > 0
        else 0.0
    )

    clean_false_comments = sum(r.total_comments for r in clean_runs)
    clean_approved = sum(1 for r in clean_runs if r.verdict == "approve")
    verdicts_correct = sum(1 for r in ok_runs if r.verdict_correct)

    latencies = [r.latency_seconds for r in ok_runs]
    avg_latency = round(statistics.mean(latencies), 2) if latencies else 0.0
    median_latency = round(statistics.median(latencies), 2) if latencies else 0.0

    category_recall: dict[str, dict[str, Any]] = {}
    categories = list(dict.fromkeys(r.suite_category for r in buggy_runs))
    for cat in categories:
        cat_runs = [r for r in buggy_runs if r.suite_category == cat]
        cat_total = sum(r.total_planted_bugs for r in cat_runs)
        cat_caught = sum(len(r.matched_bug_ids) for r in cat_runs)
        category_recall[cat] = {
            "prs": len(cat_runs),
            "caught": cat_caught,
            "total": cat_total,
            "recall_pct": _pct(cat_caught, cat_total),
        }

    return ModeSummary(
        reviewer_mode=mode,
        prs_evaluated=len(ok_runs),
        buggy_prs=len(buggy_runs),
        clean_prs=len(clean_runs),
        failed_prs=failed_prs,
        total_planted_bugs=total_bugs,
        bugs_caught=bugs_caught,
        bug_recall_pct=recall,
        total_comments=total_comments,
        true_positive_comments=tp_comments,
        unmatched_comments=unmatched_comments,
        precision_pct=precision,
        f1_pct=f1,
        clean_pr_false_comments=clean_false_comments,
        clean_pr_approved=clean_approved,
        clean_pr_approval_pct=_pct(clean_approved, len(clean_runs)),
        verdict_accuracy_pct=_pct(verdicts_correct, len(ok_runs)),
        avg_latency_seconds=avg_latency,
        median_latency_seconds=median_latency,
        category_recall=category_recall,
    )


def make_benchmark_http_handler(pr: BenchmarkPR) -> Callable[[httpx.Request], httpx.Response]:
    """Build a mock GitHub REST API handler backed by a local BenchmarkPR fixture."""
    slug = pr.pr_id.lower()
    base_prefix = f"/repos/benchmark/{slug}"
    diff_text = build_pr_diff(pr)
    files_payload = build_pr_file_entries(pr)
    contents_by_path = {bf.filename: bf.new_content for bf in pr.files}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"{base_prefix}/pulls/{pr.pr_number}":
            if "v3.diff" in request.headers.get("accept", ""):
                return httpx.Response(200, text=diff_text)
            return httpx.Response(200, json={"number": pr.pr_number, "title": pr.title})
        if path == f"{base_prefix}/pulls/{pr.pr_number}/files":
            return httpx.Response(200, json=files_payload)
        contents_prefix = f"{base_prefix}/contents/"
        if path.startswith(contents_prefix):
            rel_path = path[len(contents_prefix) :]
            if rel_path in contents_by_path:
                return httpx.Response(
                    200,
                    text=contents_by_path[rel_path],
                    headers={"content-type": "text/plain; charset=utf-8"},
                )
        return httpx.Response(404, json={"message": "Not Found"})

    return handler


async def evaluate_single_pr(
    pr: BenchmarkPR,
    *,
    mode: Literal["baseline", "multi_agent"],
    primary_model: str = DEFAULT_EVAL_PRIMARY_MODEL,
    fallback_model: str = DEFAULT_EVAL_FALLBACK_MODEL,
    use_cache: bool = True,
    llm_client: Any = None,
    cache_path: Path | None = None,
) -> ScoredPRRun:
    """Run one reviewer mode on one benchmark PR via the real MCP server and score it."""
    repo = f"benchmark/{pr.pr_id.lower()}"
    handler = make_benchmark_http_handler(pr)
    started = time.perf_counter()

    def _mock_client_factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=github_client.GITHUB_API_BASE,
            transport=httpx.MockTransport(handler),
        )

    env_patch: dict[str, str] = {}
    if not os.getenv("GITHUB_TOKEN", "").strip():
        env_patch["GITHUB_TOKEN"] = "benchmark-local-fixture-token"

    try:
        with (
            patch.dict(os.environ, env_patch, clear=False),
            patch.object(github_client, "_create_client", _mock_client_factory),
        ):
            if mode == "baseline":
                result = await review_pr_baseline(
                    repo,
                    pr.pr_number,
                    use_cache=use_cache,
                    mcp_target=mcp,
                    llm_client=llm_client,
                    cache_path=cache_path,
                    primary_model=primary_model,
                    fallback_model=fallback_model,
                )
            else:
                result = await review_pr_multi_agent(
                    repo,
                    pr.pr_number,
                    use_cache=use_cache,
                    mcp_target=mcp,
                    llm_client=llm_client,
                    cache_path=cache_path,
                    primary_model=primary_model,
                    fallback_model=fallback_model,
                )
        return score_review(pr, result)
    except MissingGeminiKeyError:
        raise
    except Exception as exc:
        elapsed = round(time.perf_counter() - started, 4)
        return ScoredPRRun(
            pr_id=pr.pr_id,
            pr_number=pr.pr_number,
            title=pr.title,
            is_clean=pr.is_clean,
            suite_category=pr.suite_category,
            reviewer_mode=mode,
            total_planted_bugs=len(pr.planted_bugs),
            missed_bug_ids=[b.bug_id for b in pr.planted_bugs],
            latency_seconds=elapsed,
            error=str(exc),
        )


def format_comparison_table(report: EvalReport) -> str:
    """Render a clean Markdown comparison table for Baseline vs Multi-Agent."""
    modes = list(report.summaries.keys())
    label_map = {
        "baseline": "Baseline (Single-Prompt)",
        "multi_agent": "Multi-Agent (LangGraph)",
    }

    lines = [
        "# ReviewPilot Benchmark Evaluation Results",
        "",
        f"- **Generated:** `{report.generated_at}`",
        f"- **Models:** `{report.primary_model}` (fallback: `{report.fallback_model}`)",
        f"- **PRs in Run:** `{report.total_prs}`",
        "",
    ]

    header = "| Metric | " + " | ".join(label_map.get(m, m) for m in modes) + " |"
    sep = "|---|" + "|".join("---:" for _ in modes) + "|"
    lines.extend([header, sep])

    def _row(name: str, getter: Callable[[ModeSummary], str]) -> str:
        vals = " | ".join(getter(report.summaries[m]) for m in modes)
        return f"| {name} | {vals} |"

    lines.extend(
        [
            _row("PRs Evaluated (Buggy / Clean)", lambda s: f"{s.prs_evaluated} ({s.buggy_prs} / {s.clean_prs})"),
            _row("Failed PR Runs", lambda s: str(s.failed_prs)),
            _row("Bugs Caught (Recall)", lambda s: f"{s.bugs_caught} / {s.total_planted_bugs} ({s.bug_recall_pct:.1f}%)"),
            _row("Comment Precision", lambda s: f"{s.precision_pct:.1f}% ({s.true_positive_comments} / {s.total_comments})"),
            _row("F1 Score", lambda s: f"{s.f1_pct:.1f}%"),
            _row("Unmatched Comments (All PRs)", lambda s: str(s.unmatched_comments)),
            _row("False Comments on Clean PRs", lambda s: str(s.clean_pr_false_comments)),
            _row("Clean PR Approval Rate", lambda s: f"{s.clean_pr_approved} / {s.clean_prs} ({s.clean_pr_approval_pct:.1f}%)"),
            _row("Verdict Accuracy (All PRs)", lambda s: f"{s.verdict_accuracy_pct:.1f}%"),
            _row("Avg Latency (s / PR)", lambda s: f"{s.avg_latency_seconds:.2f}s"),
            _row("Median Latency (s / PR)", lambda s: f"{s.median_latency_seconds:.2f}s"),
        ]
    )

    all_cats: list[str] = []
    for summary in report.summaries.values():
        for cat in summary.category_recall:
            if cat not in all_cats:
                all_cats.append(cat)

    if all_cats:
        lines.extend(
            [
                "",
                "## Bug Recall by Category",
                "",
                "| Category | " + " | ".join(label_map.get(m, m) for m in modes) + " |",
                "|---|" + "|".join("---:" for _ in modes) + "|",
            ]
        )
        for cat in all_cats:
            cells: list[str] = []
            for m in modes:
                info = report.summaries[m].category_recall.get(cat)
                if info:
                    cells.append(f"{info['caught']} / {info['total']} ({info['recall_pct']:.1f}%)")
                else:
                    cells.append("—")
            lines.append(f"| {cat} | " + " | ".join(cells) + " |")

    return "\n".join(lines)


def _save_report(report: EvalReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "eval_results.json"
    md_path = output_dir / "eval_summary.md"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_path.write_text(format_comparison_table(report) + "\n", encoding="utf-8")
    import_eval_results_to_traces(json_path, db_path=output_dir / "traces.db")
    return json_path, md_path


async def run_evaluation(
    prs: list[BenchmarkPR],
    *,
    modes: tuple[Literal["baseline", "multi_agent"], ...] = ("baseline", "multi_agent"),
    primary_model: str = DEFAULT_EVAL_PRIMARY_MODEL,
    fallback_model: str = DEFAULT_EVAL_FALLBACK_MODEL,
    use_cache: bool = True,
    delay_seconds: float = 1.0,
    output_dir: Path | None = DEFAULT_OUTPUT_DIR,
    llm_client: Any = None,
    cache_path: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> EvalReport:
    """Execute the benchmark evaluation across modes and persist incremental reports."""
    runs: list[ScoredPRRun] = []
    total_steps = len(prs) * len(modes)
    step = 0

    def _build_report() -> EvalReport:
        summaries = {
            mode: aggregate_metrics(mode, [r for r in runs if r.reviewer_mode == mode])
            for mode in modes
        }
        return EvalReport(
            generated_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            primary_model=primary_model,
            fallback_model=fallback_model,
            total_prs=len(prs),
            summaries=summaries,
            runs=list(runs),
        )

    for pr in prs:
        for mode in modes:
            step += 1
            scored = await evaluate_single_pr(
                pr,
                mode=mode,
                primary_model=primary_model,
                fallback_model=fallback_model,
                use_cache=use_cache,
                llm_client=llm_client,
                cache_path=cache_path,
            )
            runs.append(scored)

            if progress_cb is not None:
                if scored.error:
                    progress_cb(
                        f"[{step}/{total_steps}] {pr.pr_id} ({mode}): ERROR — {scored.error[:100]}"
                    )
                elif pr.is_clean:
                    progress_cb(
                        f"[{step}/{total_steps}] {pr.pr_id} ({mode}, clean): "
                        f"verdict={scored.verdict}, false_comments={scored.total_comments}, "
                        f"cached={scored.cached}, {scored.latency_seconds:.2f}s"
                    )
                else:
                    progress_cb(
                        f"[{step}/{total_steps}] {pr.pr_id} ({mode}, {pr.suite_category}): "
                        f"caught={len(scored.matched_bug_ids)}/{scored.total_planted_bugs}, "
                        f"unmatched={scored.unmatched_comments}, verdict={scored.verdict}, "
                        f"cached={scored.cached}, {scored.latency_seconds:.2f}s"
                    )

            if output_dir is not None:
                _save_report(_build_report(), output_dir)

            if delay_seconds > 0 and not scored.cached and not scored.error and step < total_steps:
                await asyncio.sleep(delay_seconds)

    final_report = _build_report()
    if output_dir is not None:
        _save_report(final_report, output_dir)
    return final_report


def cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running the Phase 5 ReviewPilot benchmark evaluation."""
    configure_utf8_stdout()
    load_dotenv()
    for noisy in ("httpx", "httpcore", "google_genai", "google.genai", "reviewpilot.mcp_server"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(
        description="Evaluate ReviewPilot Baseline vs Multi-Agent on the 35-PR benchmark."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional number of PRs to evaluate (balanced buggy+clean subset; default: all 35).",
    )
    parser.add_argument(
        "--mode",
        choices=("both", "baseline", "multi_agent"),
        default="both",
        help="Which reviewer mode(s) to evaluate (default: both).",
    )
    parser.add_argument(
        "--primary-model",
        default=DEFAULT_EVAL_PRIMARY_MODEL,
        help=f"Primary Gemini model for both modes (default: {DEFAULT_EVAL_PRIMARY_MODEL}).",
    )
    parser.add_argument(
        "--fallback-model",
        default=DEFAULT_EVAL_FALLBACK_MODEL,
        help=f"Fallback Gemini model for both modes (default: {DEFAULT_EVAL_FALLBACK_MODEL}).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Seconds to pause between uncached PR runs to respect free-tier RPM (default: 1.0).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory to write eval_results.json and eval_summary.md (default: results).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass the SQLite LLM cache and force fresh Gemini API calls.",
    )
    args = parser.parse_args(argv)

    modes: tuple[Literal["baseline", "multi_agent"], ...] = (
        ("baseline", "multi_agent")
        if args.mode == "both"
        else (args.mode,)
    )

    try:
        selected_prs = select_benchmark_prs(args.limit)
        out_dir = Path(args.output_dir)
        print(
            f"Starting ReviewPilot evaluation: {len(selected_prs)} PR(s) "
            f"({sum(not p.is_clean for p in selected_prs)} buggy, "
            f"{sum(p.is_clean for p in selected_prs)} clean) | "
            f"modes={','.join(modes)} | primary={args.primary_model} | fallback={args.fallback_model}"
        )
        report = asyncio.run(
            run_evaluation(
                selected_prs,
                modes=modes,
                primary_model=args.primary_model,
                fallback_model=args.fallback_model,
                use_cache=not args.no_cache,
                delay_seconds=max(0.0, args.delay),
                output_dir=out_dir,
                progress_cb=print,
            )
        )
    except (MissingGeminiKeyError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print("\n" + format_comparison_table(report))
    print(f"\nSaved full results to: {out_dir / 'eval_results.json'}")
    print(f"Saved summary table to: {out_dir / 'eval_summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
