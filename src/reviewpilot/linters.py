"""Static analysis runner (ruff + bandit) for ReviewPilot PR files."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from reviewpilot.github_client import fetch_file_content, fetch_pr_files
from reviewpilot.models import LinterIssue, Severity

_BANDIT_SEVERITY_MAP: dict[str, Severity] = {
    "HIGH": "high",
    "MEDIUM": "medium",
    "LOW": "low",
}


def _normalize_temp_file_path(raw_path: str, temp_root: Path) -> str:
    """Convert an absolute or temp-relative linter path to a repo-relative POSIX path."""
    candidate = Path(raw_path)
    resolved = candidate.resolve() if candidate.is_absolute() else (temp_root / candidate).resolve()
    try:
        return resolved.relative_to(temp_root).as_posix()
    except ValueError:
        return Path(raw_path).as_posix()


def _map_ruff_severity(code: str) -> Severity:
    """Map a Ruff rule code to a ReviewPilot severity level."""
    if code == "SYNTAX" or code.startswith(("E9", "F821", "B")):
        return "high"
    if code.startswith("F"):
        return "medium"
    return "low"


def _run_subprocess_json(cmd: list[str], cwd: Path, tool_name: str) -> Any:
    """Run a linter subprocess safely (with stdin=DEVNULL) and parse its JSON stdout."""
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    stdout = proc.stdout.strip()
    if not stdout:
        if proc.returncode not in (0, 1):
            raise RuntimeError(
                f"{tool_name} exited with code {proc.returncode}: {proc.stderr.strip()}"
            )
        return None

    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Failed to parse {tool_name} JSON output (exit {proc.returncode}): "
            f"{proc.stderr.strip() or stdout[:200]}"
        ) from exc


def _run_ruff(temp_root: Path) -> list[LinterIssue]:
    """Execute ruff against all Python files inside temp_root."""
    payload = _run_subprocess_json(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--select",
            "E4,E7,E9,F,B",
            "--output-format",
            "json",
            ".",
        ],
        cwd=temp_root,
        tool_name="ruff",
    )
    if not isinstance(payload, list):
        return []

    issues: list[LinterIssue] = []
    for item in payload:
        code = str(item.get("code") or "SYNTAX")
        location = item.get("location") or {}
        issues.append(
            LinterIssue(
                tool="ruff",
                file=_normalize_temp_file_path(str(item.get("filename", "")), temp_root),
                line=max(1, int(location.get("row", 1))),
                column=max(1, int(location.get("column", 1))),
                code=code,
                severity=_map_ruff_severity(code),
                message=str(item.get("message", "")),
            )
        )
    return issues


def _run_bandit(temp_root: Path) -> list[LinterIssue]:
    """Execute bandit security scanner against all Python files inside temp_root."""
    payload = _run_subprocess_json(
        [sys.executable, "-m", "bandit", "-r", ".", "-f", "json", "-q"],
        cwd=temp_root,
        tool_name="bandit",
    )
    if not isinstance(payload, dict):
        return []

    results = payload.get("results") or []
    issues: list[LinterIssue] = []
    for item in results:
        raw_sev = str(item.get("issue_severity", "")).upper()
        issues.append(
            LinterIssue(
                tool="bandit",
                file=_normalize_temp_file_path(str(item.get("filename", "")), temp_root),
                line=max(1, int(item.get("line_number", 1))),
                column=max(1, int(item.get("col_offset", 0)) + 1),
                code=str(item.get("test_id", "BANDIT")),
                severity=_BANDIT_SEVERITY_MAP.get(raw_sev, "medium"),
                message=str(item.get("issue_text", "")),
            )
        )
    return issues


def lint_python_files(files_map: dict[str, str]) -> list[LinterIssue]:
    """Write Python source files to a safe temp directory and run ruff + bandit."""
    if not files_map:
        return []

    with tempfile.TemporaryDirectory(prefix="reviewpilot_lint_") as td:
        temp_root = Path(td).resolve()
        for rel_path, content in files_map.items():
            cleaned = rel_path.strip().lstrip("/")
            if not cleaned:
                raise ValueError("Empty file path passed to lint_python_files.")
            rel = Path(cleaned)
            if rel.is_absolute():
                raise ValueError(f"Absolute file path not allowed: '{rel_path}'.")
            target = (temp_root / rel).resolve()
            if not target.is_relative_to(temp_root):
                raise ValueError(f"Path traversal detected in '{rel_path}'.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        issues = _run_ruff(temp_root) + _run_bandit(temp_root)

    issues.sort(key=lambda issue: (issue.file, issue.line, issue.tool, issue.code))
    return issues


async def lint_pr_files(
    repo: str,
    pr_number: int,
    paths: list[str] | None = None,
) -> list[LinterIssue]:
    """Fetch changed Python files for a PR and run ruff + bandit on them."""
    pr_files = await fetch_pr_files(repo=repo, pr_number=pr_number)
    allowed_paths = {p.strip().lstrip("/") for p in paths if p.strip()} if paths else None

    targets = [
        item
        for item in pr_files
        if item.get("status") != "removed"
        and str(item.get("filename", "")).endswith(".py")
        and (allowed_paths is None or item["filename"] in allowed_paths)
    ]
    if not targets:
        return []

    contents = await asyncio.gather(
        *[
            fetch_file_content(
                repo=repo,
                path=str(item["filename"]),
                ref=str(item.get("ref", "")),
            )
            for item in targets
        ]
    )
    files_map = {
        str(item["filename"]): content
        for item, content in zip(targets, contents, strict=True)
    }
    return await asyncio.to_thread(lint_python_files, files_map)
