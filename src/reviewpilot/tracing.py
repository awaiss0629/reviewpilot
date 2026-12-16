"""SQLite execution trace store for ReviewPilot runs and per-node agent spans."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from reviewpilot.models import ReviewResult

DEFAULT_TRACE_DB_PATH = Path(__file__).resolve().parents[2] / "results" / "traces.db"
_VERIFIER_DETAIL_RE = re.compile(
    r"Kept\s+(\d+)/(\d+)\s+\(stage_a_dropped=(\d+),\s*llm_dropped=(\d+)\)"
)


class TracedSpan(BaseModel):
    """Single agent node execution span persisted in SQLite."""

    step_order: int
    node: str
    duration_seconds: float
    model_used: str = ""
    cached: bool = False
    detail: str = ""


class TracedRun(BaseModel):
    """Complete PR review run with its ordered per-node execution spans."""

    run_id: str
    created_at: str
    source: str
    repo: str
    pr_number: int
    reviewer_mode: str
    verdict: str
    summary: str
    model_used: str
    cached: bool
    latency_seconds: float
    comments: list[dict[str, Any]] = Field(default_factory=list)
    linter_issues: list[dict[str, Any]] = Field(default_factory=list)
    spans: list[TracedSpan] = Field(default_factory=list)


class SQLiteTraceStore:
    """Lightweight local SQLite store for review runs and LangGraph node spans."""

    def __init__(self, db_path: Path = DEFAULT_TRACE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS review_runs (
                        run_id TEXT PRIMARY KEY,
                        created_at TEXT NOT NULL,
                        source TEXT NOT NULL,
                        repo TEXT NOT NULL,
                        pr_number INTEGER NOT NULL,
                        reviewer_mode TEXT NOT NULL,
                        verdict TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        model_used TEXT NOT NULL,
                        cached INTEGER NOT NULL,
                        latency_seconds REAL NOT NULL,
                        comments_json TEXT NOT NULL,
                        linter_issues_json TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS node_spans (
                        span_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id TEXT NOT NULL,
                        step_order INTEGER NOT NULL,
                        node TEXT NOT NULL,
                        duration_seconds REAL NOT NULL,
                        model_used TEXT NOT NULL,
                        cached INTEGER NOT NULL,
                        detail TEXT NOT NULL,
                        FOREIGN KEY (run_id) REFERENCES review_runs(run_id)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_node_spans_run_id ON node_spans(run_id)"
                )
        finally:
            conn.close()

    def record_review(
        self,
        result: ReviewResult,
        *,
        source: str = "cli",
        run_id: str | None = None,
        created_at: str | None = None,
    ) -> str:
        """Persist a ReviewResult and all of its node spans into SQLite."""
        rid = run_id or f"{source}-{uuid.uuid4().hex[:12]}"
        timestamp = created_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        spans: list[TracedSpan] = []
        if result.agent_trace:
            for idx, item in enumerate(result.agent_trace, start=1):
                spans.append(
                    TracedSpan(
                        step_order=idx,
                        node=item.node,
                        duration_seconds=item.duration_seconds,
                        model_used=item.model_used,
                        cached=item.cached,
                        detail=item.detail,
                    )
                )
        else:
            spans.append(
                TracedSpan(
                    step_order=1,
                    node="single_prompt_baseline",
                    duration_seconds=result.latency_seconds,
                    model_used=result.model_used,
                    cached=result.cached,
                    detail=f"Verdict={result.verdict}, comments={len(result.comments)}",
                )
            )

        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM node_spans WHERE run_id = ?", (rid,))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO review_runs (
                        run_id, created_at, source, repo, pr_number, reviewer_mode,
                        verdict, summary, model_used, cached, latency_seconds,
                        comments_json, linter_issues_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        timestamp,
                        source,
                        result.repo,
                        result.pr_number,
                        result.reviewer_mode,
                        result.verdict,
                        result.summary,
                        result.model_used,
                        1 if result.cached else 0,
                        result.latency_seconds,
                        json.dumps([c.model_dump() for c in result.comments]),
                        json.dumps([i.model_dump() for i in result.linter_issues]),
                    ),
                )
                conn.executemany(
                    """
                    INSERT INTO node_spans (
                        run_id, step_order, node, duration_seconds, model_used, cached, detail
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            rid,
                            s.step_order,
                            s.node,
                            s.duration_seconds,
                            s.model_used,
                            1 if s.cached else 0,
                            s.detail,
                        )
                        for s in spans
                    ],
                )
        finally:
            conn.close()
        return rid

    def _hydrate_run(self, row: sqlite3.Row, spans: list[TracedSpan]) -> TracedRun:
        return TracedRun(
            run_id=str(row["run_id"]),
            created_at=str(row["created_at"]),
            source=str(row["source"]),
            repo=str(row["repo"]),
            pr_number=int(row["pr_number"]),
            reviewer_mode=str(row["reviewer_mode"]),
            verdict=str(row["verdict"]),
            summary=str(row["summary"]),
            model_used=str(row["model_used"]),
            cached=bool(row["cached"]),
            latency_seconds=float(row["latency_seconds"]),
            comments=json.loads(str(row["comments_json"])),
            linter_issues=json.loads(str(row["linter_issues_json"])),
            spans=spans,
        )

    def _fetch_spans_map(
        self, conn: sqlite3.Connection, run_ids: list[str]
    ) -> dict[str, list[TracedSpan]]:
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        rows = conn.execute(
            f"""
            SELECT run_id, step_order, node, duration_seconds, model_used, cached, detail
            FROM node_spans
            WHERE run_id IN ({placeholders})
            ORDER BY run_id, step_order ASC
            """,
            run_ids,
        ).fetchall()
        grouped: dict[str, list[TracedSpan]] = {rid: [] for rid in run_ids}
        for r in rows:
            grouped[str(r["run_id"])].append(
                TracedSpan(
                    step_order=int(r["step_order"]),
                    node=str(r["node"]),
                    duration_seconds=float(r["duration_seconds"]),
                    model_used=str(r["model_used"]),
                    cached=bool(r["cached"]),
                    detail=str(r["detail"]),
                )
            )
        return grouped

    def list_runs(
        self,
        *,
        mode: str | None = None,
        source: str | None = None,
        limit: int = 200,
    ) -> list[TracedRun]:
        """List stored review runs with their ordered node spans."""
        clauses: list[str] = []
        params: list[Any] = []
        if mode:
            clauses.append("reviewer_mode = ?")
            params.append(mode)
        if source:
            clauses.append("source = ?")
            params.append(source)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, limit))

        conn = self._connect()
        try:
            rows = conn.execute(
                f"""
                SELECT * FROM review_runs
                {where_sql}
                ORDER BY created_at DESC, pr_number ASC, reviewer_mode ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
            run_ids = [str(r["run_id"]) for r in rows]
            spans_map = self._fetch_spans_map(conn, run_ids)
            return [self._hydrate_run(r, spans_map.get(str(r["run_id"]), [])) for r in rows]
        finally:
            conn.close()

    def get_run(self, run_id: str) -> TracedRun | None:
        """Fetch a single traced run and its spans by run_id."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM review_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            spans_map = self._fetch_spans_map(conn, [run_id])
            return self._hydrate_run(row, spans_map.get(run_id, []))
        finally:
            conn.close()


def record_review_trace(
    result: ReviewResult,
    *,
    source: str = "cli",
    db_path: Path | None = None,
    run_id: str | None = None,
    created_at: str | None = None,
) -> str:
    """Convenience helper to write a ReviewResult trace to SQLite."""
    store = SQLiteTraceStore(db_path or DEFAULT_TRACE_DB_PATH)
    return store.record_review(result, source=source, run_id=run_id, created_at=created_at)


def import_eval_results_to_traces(
    eval_json_path: Path,
    db_path: Path | None = None,
) -> int:
    """Import all completed runs from an eval_results.json file into SQLite traces."""
    path = Path(eval_json_path)
    if not path.is_file():
        return 0

    payload = json.loads(path.read_text(encoding="utf-8"))
    generated_at = str(
        payload.get("generated_at") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    store = SQLiteTraceStore(db_path or DEFAULT_TRACE_DB_PATH)
    imported = 0
    for run in payload.get("runs", []):
        raw_result = run.get("review_result")
        if not raw_result:
            continue
        result = ReviewResult.model_validate(raw_result)
        pr_id = str(run.get("pr_id", f"pr-{result.pr_number}")).lower()
        rid = f"eval-{pr_id}-{result.reviewer_mode}"
        store.record_review(
            result,
            source="eval",
            run_id=rid,
            created_at=generated_at,
        )
        imported += 1
    return imported


def compute_verifier_stats(runs: list[TracedRun]) -> dict[str, int | float]:
    """Aggregate kept/dropped draft counts across all multi-agent verifier spans."""
    kept = 0
    drafts = 0
    stage_a_dropped = 0
    llm_dropped = 0
    audited_runs = 0

    for run in runs:
        if run.reviewer_mode != "multi_agent":
            continue
        for span in run.spans:
            if span.node != "verifier":
                continue
            match = _VERIFIER_DETAIL_RE.search(span.detail)
            if match:
                audited_runs += 1
                kept += int(match.group(1))
                drafts += int(match.group(2))
                stage_a_dropped += int(match.group(3))
                llm_dropped += int(match.group(4))

    dropped = max(0, drafts - kept)
    reduction_pct = round((dropped / drafts) * 100.0, 1) if drafts > 0 else 0.0
    return {
        "audited_runs": audited_runs,
        "drafts": drafts,
        "kept": kept,
        "dropped": dropped,
        "stage_a_dropped": stage_a_dropped,
        "llm_dropped": llm_dropped,
        "reduction_pct": reduction_pct,
    }
