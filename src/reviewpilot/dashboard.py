"""Interactive Streamlit dashboard for ReviewPilot evaluation metrics and agent traces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st
from pydantic import BaseModel, Field

from reviewpilot.benchmark_data import BENCHMARK_PRS
from reviewpilot.tracing import (
    DEFAULT_TRACE_DB_PATH,
    SQLiteTraceStore,
    TracedRun,
    compute_verifier_stats,
    import_eval_results_to_traces,
)

DEFAULT_EVAL_JSON = Path(__file__).resolve().parents[2] / "results" / "eval_results.json"


class ModeSummaryView(BaseModel):
    """Lightweight read-only view of ModeSummary (avoids importing LLM/LangGraph deps)."""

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


class ScoredPRRunView(BaseModel):
    """Lightweight read-only view of ScoredPRRun."""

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


class EvalReportView(BaseModel):
    """Lightweight read-only view of EvalReport."""

    generated_at: str
    primary_model: str
    fallback_model: str
    total_prs: int
    summaries: dict[str, ModeSummaryView]
    runs: list[ScoredPRRunView]

_MODE_LABELS = {
    "baseline": "Baseline (Single-Prompt)",
    "multi_agent": "Multi-Agent (LangGraph)",
}

_VERDICT_BADGES = {
    "approve": "🟢 APPROVE",
    "comment": "🟡 COMMENT",
    "request_changes": "🔴 REQUEST CHANGES",
}

_SEVERITY_BADGES = {
    "critical": "🔴 CRITICAL",
    "high": "🟠 HIGH",
    "medium": "🟡 MEDIUM",
    "low": "🔵 LOW",
}


def load_eval_report(eval_json_path: Path) -> EvalReportView | None:
    """Load and validate an EvalReport from JSON if present."""
    if not eval_json_path.is_file():
        return None
    raw = json.loads(eval_json_path.read_text(encoding="utf-8"))
    return EvalReportView.model_validate(raw)


def _render_overview_tab(report: EvalReportView, traced_runs: list[TracedRun]) -> None:
    """Render Tab 1: High-level KPI cards, comparison table, and charts."""
    baseline = report.summaries.get("baseline")
    multi = report.summaries.get("multi_agent")
    verifier_stats = compute_verifier_stats(traced_runs)

    st.subheader("Benchmark Snapshot")
    col1, col2, col3, col4, col5 = st.columns(5)

    if multi and baseline:
        col1.metric(
            "Multi-Agent Recall",
            f"{multi.bug_recall_pct:.1f}%",
            delta=f"{multi.bugs_caught}/{multi.total_planted_bugs} bugs",
        )
        col2.metric(
            "Baseline F1",
            f"{baseline.f1_pct:.1f}%",
            delta=f"Prec {baseline.precision_pct:.1f}%",
        )
        col3.metric(
            "Multi-Agent F1",
            f"{multi.f1_pct:.1f}%",
            delta=f"{multi.f1_pct - baseline.f1_pct:+.1f} pts vs baseline",
        )
        col4.metric(
            "Verifier Noise Cut",
            f"{verifier_stats['reduction_pct']:.1f}%",
            delta=f"-{verifier_stats['dropped']}/{verifier_stats['drafts']} drafts",
        )
        col5.metric(
            "Avg Latency (MA vs Base)",
            f"{multi.avg_latency_seconds:.1f}s",
            delta=f"{multi.avg_latency_seconds - baseline.avg_latency_seconds:+.1f}s",
            delta_color="inverse",
        )
    else:
        active = multi or baseline
        if active:
            col1.metric("Bug Recall", f"{active.bug_recall_pct:.1f}%")
            col2.metric("Precision", f"{active.precision_pct:.1f}%")
            col3.metric("F1 Score", f"{active.f1_pct:.1f}%")
            col4.metric("Clean Approval", f"{active.clean_pr_approval_pct:.1f}%")
            col5.metric("Avg Latency", f"{active.avg_latency_seconds:.2f}s")

    st.divider()
    st.subheader("Baseline vs. Multi-Agent Metrics Table")
    modes = list(report.summaries.keys())
    metric_rows: list[dict[str, Any]] = [
        {
            "Metric": "PRs Evaluated (Buggy / Clean)",
            **{
                _MODE_LABELS.get(m, m): (
                    f"{report.summaries[m].prs_evaluated} "
                    f"({report.summaries[m].buggy_prs} / {report.summaries[m].clean_prs})"
                )
                for m in modes
            },
        },
        {
            "Metric": "Failed PR Runs",
            **{_MODE_LABELS.get(m, m): str(report.summaries[m].failed_prs) for m in modes},
        },
        {
            "Metric": "Bugs Caught (Recall)",
            **{
                _MODE_LABELS.get(m, m): (
                    f"{report.summaries[m].bugs_caught} / {report.summaries[m].total_planted_bugs} "
                    f"({report.summaries[m].bug_recall_pct:.1f}%)"
                )
                for m in modes
            },
        },
        {
            "Metric": "Comment Precision",
            **{
                _MODE_LABELS.get(m, m): (
                    f"{report.summaries[m].precision_pct:.1f}% "
                    f"({report.summaries[m].true_positive_comments} / {report.summaries[m].total_comments})"
                )
                for m in modes
            },
        },
        {
            "Metric": "F1 Score",
            **{_MODE_LABELS.get(m, m): f"{report.summaries[m].f1_pct:.1f}%" for m in modes},
        },
        {
            "Metric": "Unmatched Comments (All PRs)",
            **{_MODE_LABELS.get(m, m): str(report.summaries[m].unmatched_comments) for m in modes},
        },
        {
            "Metric": "False Comments on Clean PRs",
            **{
                _MODE_LABELS.get(m, m): str(report.summaries[m].clean_pr_false_comments)
                for m in modes
            },
        },
        {
            "Metric": "Clean PR Approval Rate",
            **{
                _MODE_LABELS.get(m, m): (
                    f"{report.summaries[m].clean_pr_approved} / {report.summaries[m].clean_prs} "
                    f"({report.summaries[m].clean_pr_approval_pct:.1f}%)"
                )
                for m in modes
            },
        },
        {
            "Metric": "Verdict Accuracy (All PRs)",
            **{
                _MODE_LABELS.get(m, m): f"{report.summaries[m].verdict_accuracy_pct:.1f}%"
                for m in modes
            },
        },
        {
            "Metric": "Avg Latency (s / PR)",
            **{
                _MODE_LABELS.get(m, m): f"{report.summaries[m].avg_latency_seconds:.2f}s"
                for m in modes
            },
        },
        {
            "Metric": "Median Latency (s / PR)",
            **{
                _MODE_LABELS.get(m, m): f"{report.summaries[m].median_latency_seconds:.2f}s"
                for m in modes
            },
        },
    ]
    st.dataframe(pd.DataFrame(metric_rows), width="stretch", hide_index=True)

    chart_left, chart_right = st.columns(2)
    with chart_left:
        st.markdown("#### Quality Metrics (%)")
        quality_records: list[dict[str, Any]] = []
        for mode_key in modes:
            s = report.summaries[mode_key]
            label = _MODE_LABELS.get(mode_key, mode_key)
            for metric_name, val in [
                ("Bug Recall", s.bug_recall_pct),
                ("Precision", s.precision_pct),
                ("F1 Score", s.f1_pct),
                ("Clean Approval", s.clean_pr_approval_pct),
                ("Verdict Acc.", s.verdict_accuracy_pct),
            ]:
                quality_records.append(
                    {"Metric": metric_name, "Mode": label, "Score (%)": val}
                )
        q_df = pd.DataFrame(quality_records)
        q_chart = (
            alt.Chart(q_df)
            .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
            .encode(
                x=alt.X("Metric:N", title=""),
                xOffset="Mode:N",
                y=alt.Y("Score (%):Q", scale=alt.Scale(domain=[0, 100])),
                color=alt.Color("Mode:N", legend=alt.Legend(orient="bottom")),
                tooltip=["Metric", "Mode", "Score (%)"],
            )
            .properties(height=300)
        )
        st.altair_chart(q_chart, width="stretch")

    with chart_right:
        st.markdown("#### Latency Comparison (Seconds / PR)")
        latency_records: list[dict[str, Any]] = []
        for mode_key in modes:
            s = report.summaries[mode_key]
            label = _MODE_LABELS.get(mode_key, mode_key)
            latency_records.append(
                {"Stat": "Average", "Mode": label, "Seconds": s.avg_latency_seconds}
            )
            latency_records.append(
                {"Stat": "Median", "Mode": label, "Seconds": s.median_latency_seconds}
            )
        lat_df = pd.DataFrame(latency_records)
        lat_chart = (
            alt.Chart(lat_df)
            .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
            .encode(
                x=alt.X("Stat:N", title=""),
                xOffset="Mode:N",
                y=alt.Y("Seconds:Q", title="Seconds"),
                color=alt.Color("Mode:N", legend=alt.Legend(orient="bottom")),
                tooltip=["Stat", "Mode", "Seconds"],
            )
            .properties(height=300)
        )
        st.altair_chart(lat_chart, width="stretch")

    if verifier_stats["drafts"] > 0:
        st.info(
            f"**Verifier Impact:** Across {verifier_stats['audited_runs']} audited multi-agent runs, "
            f"the Verifier kept **{verifier_stats['kept']} / {verifier_stats['drafts']}** specialist "
            f"draft comments and dropped **{verifier_stats['dropped']}** "
            f"({verifier_stats['reduction_pct']:.1f}% noise reduction; "
            f"Stage A deterministic={verifier_stats['stage_a_dropped']}, "
            f"LLM audit={verifier_stats['llm_dropped']})."
        )

    cat_records: list[dict[str, Any]] = []
    for mode_key in modes:
        label = _MODE_LABELS.get(mode_key, mode_key)
        for cat, info in report.summaries[mode_key].category_recall.items():
            cat_records.append(
                {
                    "Category": cat,
                    "Mode": label,
                    "Caught": f"{info['caught']}/{info['total']}",
                    "Recall (%)": info["recall_pct"],
                }
            )
    if cat_records:
        st.subheader("Bug Recall by Defect Category")
        st.dataframe(pd.DataFrame(cat_records), width="stretch", hide_index=True)


def _render_pr_comparison_tab(report: EvalReportView) -> None:
    """Render Tab 2: Per-PR table and side-by-side comment comparison."""
    st.subheader("Per-PR Breakdown & Error Analysis")

    by_pr_id = {pr.pr_id: pr for pr in BENCHMARK_PRS}
    runs_by_pr: dict[str, dict[str, Any]] = {}
    for run in report.runs:
        runs_by_pr.setdefault(run.pr_id, {})[run.reviewer_mode] = run

    all_categories = sorted({run.suite_category for run in report.runs})
    filter_col1, filter_col2 = st.columns([3, 2])
    selected_cats = filter_col1.multiselect(
        "Filter by suite category",
        options=all_categories,
        default=all_categories,
    )
    only_issues = filter_col2.checkbox(
        "Only show PRs with unmatched comments, missed bugs, or clean-PR non-approvals",
        value=False,
    )

    rows: list[dict[str, Any]] = []
    filtered_ids: list[str] = []
    for pr_id, mode_map in runs_by_pr.items():
        sample = next(iter(mode_map.values()))
        if sample.suite_category not in selected_cats:
            continue
        has_flag = any(
            r.unmatched_comments > 0
            or len(r.missed_bug_ids) > 0
            or (r.is_clean and r.verdict != "approve")
            for r in mode_map.values()
        )
        if only_issues and not has_flag:
            continue

        filtered_ids.append(pr_id)
        base = mode_map.get("baseline")
        multi = mode_map.get("multi_agent")
        rows.append(
            {
                "PR": pr_id,
                "Category": sample.suite_category,
                "Title": sample.title,
                "Planted Bugs": sample.total_planted_bugs,
                "Base Caught": f"{len(base.matched_bug_ids)}/{base.total_planted_bugs}" if base else "—",
                "Base Unmatched": base.unmatched_comments if base else "—",
                "Base Verdict": base.verdict if base else "—",
                "Base (s)": round(base.latency_seconds, 2) if base else None,
                "MA Caught": f"{len(multi.matched_bug_ids)}/{multi.total_planted_bugs}" if multi else "—",
                "MA Unmatched": multi.unmatched_comments if multi else "—",
                "MA Verdict": multi.verdict if multi else "—",
                "MA (s)": round(multi.latency_seconds, 2) if multi else None,
            }
        )

    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    if not filtered_ids:
        st.warning("No PRs match the selected filter.")
        return

    st.divider()
    selected_pr_id = st.selectbox(
        "Inspect side-by-side review comments for PR",
        options=filtered_ids,
        format_func=lambda pid: f"{pid} — {runs_by_pr[pid][next(iter(runs_by_pr[pid]))].title}",
    )

    fixture = by_pr_id.get(selected_pr_id)
    if fixture:
        if fixture.planted_bugs:
            st.markdown("**Ground-Truth Planted Bugs:**")
            for bug in fixture.planted_bugs:
                st.markdown(
                    f"- `{bug.bug_id}` (`{bug.file}:{bug.line_start}`–`{bug.line_end}`, "
                    f"**{bug.severity.upper()} | {bug.category}**): {bug.description}"
                )
        else:
            st.success("Clean PR — 0 planted bugs (expected verdict: `approve`, 0 comments).")

    col_base, col_ma = st.columns(2)
    for col, mode_key in [(col_base, "baseline"), (col_ma, "multi_agent")]:
        with col:
            st.markdown(f"#### {_MODE_LABELS[mode_key]}")
            run = runs_by_pr[selected_pr_id].get(mode_key)
            if not run:
                st.caption("Not evaluated in this mode.")
                continue
            st.caption(
                f"Verdict: {_VERDICT_BADGES.get(run.verdict, run.verdict)} | "
                f"Latency: {run.latency_seconds:.2f}s | Model: `{run.model_used}`"
            )
            res = run.review_result or {}
            comments = res.get("comments", [])
            if not comments:
                st.write("No review comments emitted.")
            for c in comments:
                sev_badge = _SEVERITY_BADGES.get(c.get("severity", ""), c.get("severity", ""))
                st.markdown(
                    f"- {sev_badge} `{c.get('category')}` — `{c.get('file')}:{c.get('line')}`\n"
                    f"  - **Issue:** {c.get('comment')}\n"
                    f"  - **Suggestion:** {c.get('suggestion')}"
                )


def _render_trace_inspector_tab(traced_runs: list[TracedRun]) -> None:
    """Render Tab 3: Full SQLite agent trace viewer for any recorded PR review."""
    st.subheader("Agent Trace Inspector (`results/traces.db`)")
    if not traced_runs:
        st.warning(
            "No traces found in SQLite yet. Run `scripts/run_agent_team.py`, "
            "`scripts/run_eval.py`, or click **Sync Eval Results -> SQLite Traces** in the sidebar."
        )
        return

    f1, f2 = st.columns(2)
    modes_available = ["all"] + sorted({r.reviewer_mode for r in traced_runs})
    sources_available = ["all"] + sorted({r.source for r in traced_runs})
    default_mode_idx = modes_available.index("multi_agent") if "multi_agent" in modes_available else 0

    chosen_mode = f1.selectbox("Filter by mode", options=modes_available, index=default_mode_idx)
    chosen_source = f2.selectbox("Filter by source", options=sources_available, index=0)

    visible_runs = [
        r
        for r in traced_runs
        if (chosen_mode == "all" or r.reviewer_mode == chosen_mode)
        and (chosen_source == "all" or r.source == chosen_source)
    ]
    if not visible_runs:
        st.warning("No traced runs match those filters.")
        return

    run_by_id = {r.run_id: r for r in visible_runs}
    selected_run_id = st.selectbox(
        "Select a traced run",
        options=[r.run_id for r in visible_runs],
        format_func=lambda rid: (
            f"{run_by_id[rid].repo}#{run_by_id[rid].pr_number} | "
            f"{run_by_id[rid].reviewer_mode} | {run_by_id[rid].verdict} | "
            f"{run_by_id[rid].latency_seconds:.2f}s ({run_by_id[rid].source})"
        ),
    )
    run = run_by_id[selected_run_id]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Verdict", _VERDICT_BADGES.get(run.verdict, run.verdict))
    c2.metric("Total Latency", f"{run.latency_seconds:.2f}s")
    c3.metric("Comments / Lints", f"{len(run.comments)} / {len(run.linter_issues)}")
    c4.metric("Cached", "Yes" if run.cached else "No")
    st.caption(
        f"Run ID: `{run.run_id}` | Models: `{run.model_used}` | Recorded: `{run.created_at}`"
    )

    st.markdown("#### Executive Summary")
    st.write(run.summary or "(no summary)")

    st.markdown("#### Per-Node Execution Timeline")
    span_rows = [
        {
            "Step": s.step_order,
            "Node": s.node,
            "Duration (s)": round(s.duration_seconds, 3),
            "Model": s.model_used or "—",
            "Cached": "Yes" if s.cached else "No",
            "Detail": s.detail,
        }
        for s in run.spans
    ]
    span_df = pd.DataFrame(span_rows)

    if not span_df.empty:
        timeline_chart = (
            alt.Chart(span_df)
            .mark_bar(cornerRadiusTopRight=4, cornerRadiusBottomRight=4)
            .encode(
                y=alt.Y("Node:N", sort=alt.SortField(field="Step", order="ascending"), title="Agent Node"),
                x=alt.X("Duration (s):Q", title="Duration (seconds)"),
                color=alt.Color("Cached:N", title="Cache Hit"),
                tooltip=["Step", "Node", "Duration (s)", "Model", "Cached", "Detail"],
            )
            .properties(height=max(160, len(span_df) * 42))
        )
        st.altair_chart(timeline_chart, width="stretch")
        st.dataframe(span_df, width="stretch", hide_index=True)

    with st.expander(f"Static Linter Findings ({len(run.linter_issues)})", expanded=bool(run.linter_issues)):
        if not run.linter_issues:
            st.caption("No ruff or bandit issues reported.")
        else:
            for issue in run.linter_issues:
                st.markdown(
                    f"- `[{issue.get('tool')}:{issue.get('code')} | {issue.get('severity')}]` "
                    f"`{issue.get('file')}:{issue.get('line')}` — {issue.get('message')}"
                )

    with st.expander(f"Verified Review Comments ({len(run.comments)})", expanded=True):
        if not run.comments:
            st.caption("No review comments emitted.")
        else:
            for idx, comment in enumerate(run.comments, start=1):
                sev = _SEVERITY_BADGES.get(comment.get("severity", ""), comment.get("severity", ""))
                st.markdown(
                    f"**{idx}. {sev} `{comment.get('category')}` — "
                    f"`{comment.get('file')}:{comment.get('line')}`**\n\n"
                    f"{comment.get('comment')}\n\n"
                    f"> **Suggestion:** {comment.get('suggestion')}"
                )

    with st.expander("Raw Trace Payload (JSON)", expanded=False):
        st.json(run.model_dump())


def render_dashboard(
    *,
    eval_json_path: Path = DEFAULT_EVAL_JSON,
    trace_db_path: Path = DEFAULT_TRACE_DB_PATH,
) -> None:
    """Render the full ReviewPilot Streamlit dashboard."""
    st.set_page_config(
        page_title="ReviewPilot — Eval & Agent Trace Dashboard",
        page_icon="🛡️",
        layout="wide",
    )

    st.title("🛡️ ReviewPilot — Evaluation & Agent Trace Dashboard")
    st.caption("MCP + LangGraph Multi-Agent PR Code Reviewer Observability")

    store = SQLiteTraceStore(trace_db_path)
    traced_runs = store.list_runs(limit=500)
    if not traced_runs and eval_json_path.is_file():
        import_eval_results_to_traces(eval_json_path, db_path=trace_db_path)
        traced_runs = store.list_runs(limit=500)

    report = load_eval_report(eval_json_path)

    with st.sidebar:
        st.header("Data Sources")
        st.caption(f"Eval JSON: `{eval_json_path}`")
        st.caption(f"Trace DB: `{trace_db_path}`")
        st.metric("Traced Runs in SQLite", len(traced_runs))

        if report:
            st.caption(f"Eval generated: `{report.generated_at}`")
            st.caption(f"Primary: `{report.primary_model}`")
            st.caption(f"Fallback: `{report.fallback_model}`")

        if eval_json_path.is_file() and st.button("Sync Eval Results -> SQLite Traces"):
            count = import_eval_results_to_traces(eval_json_path, db_path=trace_db_path)
            st.success(f"Synced {count} run(s) into SQLite.")
            traced_runs = store.list_runs(limit=500)

    tab_overview, tab_prs, tab_traces = st.tabs(
        ["📊 Benchmark Overview", "🔍 PR-by-PR Comparison", "🧵 Agent Trace Inspector"]
    )

    with tab_overview:
        if report is None:
            st.warning(
                f"No evaluation report found at `{eval_json_path}`. "
                "Run `scripts/run_eval.py` first to generate benchmark metrics."
            )
        else:
            _render_overview_tab(report, traced_runs)

    with tab_prs:
        if report is None:
            st.warning("Run `scripts/run_eval.py` first to inspect per-PR comparisons.")
        else:
            _render_pr_comparison_tab(report)

    with tab_traces:
        _render_trace_inspector_tab(traced_runs)


if __name__ == "__main__":
    render_dashboard()
