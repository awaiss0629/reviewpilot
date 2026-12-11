"""Shared Pydantic schemas for ReviewPilot linters, LLM output, and PR reviews."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["critical", "high", "medium", "low"]
Category = Literal["security", "bug", "tests", "readability"]
Verdict = Literal["approve", "comment", "request_changes"]
RiskLevel = Literal["high", "medium", "low"]
AgentRole = Literal[
    "triage",
    "security",
    "logic",
    "tests_readability",
    "verifier",
    "formatter",
]


class LinterIssue(BaseModel):
    """A single static analysis finding emitted by ruff or bandit."""

    tool: Literal["ruff", "bandit"]
    file: str
    line: int
    column: int = 1
    code: str
    severity: Severity
    message: str


class ReviewComment(BaseModel):
    """A single actionable line-level code review comment."""

    file: str = Field(description="Relative repository file path, e.g. 'calculator.py'")
    line: int = Field(description="1-based line number in the new version of the file")
    severity: Severity = Field(description="Severity level: critical, high, medium, or low")
    category: Category = Field(description="Category: security, bug, tests, or readability")
    comment: str = Field(description="Clear explanation of the bug, risk, or issue")
    suggestion: str = Field(description="Concrete code fix or actionable improvement")


class LLMReviewOutput(BaseModel):
    """Structured review schema returned by Gemini for the baseline reviewer."""

    verdict: Verdict = Field(
        description="Overall PR verdict: approve, comment, or request_changes"
    )
    summary: str = Field(
        description="Concise 2-4 sentence summary of the PR and key findings"
    )
    comments: list[ReviewComment] = Field(
        description="Line-specific code review comments"
    )


class FileRisk(BaseModel):
    """Risk classification for one changed file in a PR."""

    filename: str = Field(description="Relative repository file path")
    risk: RiskLevel = Field(description="Risk level: high, medium, or low")
    review: bool = Field(
        description="True if this file warrants code review, False for lockfiles or trivial non-code files"
    )
    reason: str = Field(description="Brief justification for the risk rating")


class TriageOutput(BaseModel):
    """Structured triage plan produced by the Triage node."""

    pr_overview: str = Field(description="Concise 1-2 sentence overview of the PR changes")
    files: list[FileRisk] = Field(description="Risk assessment for each changed file")


class SpecialistFinding(BaseModel):
    """A candidate code review finding produced by a specialist reviewer."""

    file: str = Field(description="Relative repository file path")
    line: int = Field(description="1-based line number in the new version of the file")
    severity: Severity = Field(description="Severity: critical, high, medium, or low")
    category: Category = Field(description="Category: security, bug, tests, or readability")
    evidence: str = Field(description="Exact short code snippet from that line proving the issue")
    comment: str = Field(description="Clear explanation of the defect and its impact")
    suggestion: str = Field(description="Concrete fix or actionable code recommendation")


class SpecialistOutput(BaseModel):
    """Structured output returned by each parallel specialist reviewer."""

    comments: list[SpecialistFinding] = Field(
        description="Findings in your specialist domain, or empty list if none"
    )


class DraftComment(BaseModel):
    """Internal candidate comment tagged with its originating specialist agent."""

    agent: Literal["security", "logic", "tests_readability"]
    file: str
    line: int
    severity: Severity
    category: Category
    evidence: str
    comment: str
    suggestion: str


class VerifierDecision(BaseModel):
    """Audit decision for a single candidate comment."""

    index: int = Field(description="0-based index of the candidate comment being evaluated")
    keep: bool = Field(
        description="True only if accurate, non-duplicate, and directly supported by code evidence"
    )
    corrected_line: int = Field(description="Verified 1-based line number in the new file")
    severity: Severity = Field(description="Calibrated severity level")
    reason: str = Field(description="Brief reason for keeping or dropping this comment")


class VerifierOutput(BaseModel):
    """Structured verification output auditing all candidate comments."""

    decisions: list[VerifierDecision] = Field(
        description="Verification decision for each candidate comment"
    )


class FormatterOutput(BaseModel):
    """Final executive summary and verdict returned by the Formatter node."""

    verdict: Verdict = Field(
        description="Overall PR verdict: approve, comment, or request_changes"
    )
    summary: str = Field(
        description="Concise 2-4 sentence executive summary of the PR and verified findings"
    )


class AgentNodeTrace(BaseModel):
    """Execution trace telemetry for a single agent node."""

    node: str
    duration_seconds: float
    model_used: str = ""
    cached: bool = True
    detail: str = ""


class LLMCallMetadata(BaseModel):
    """Telemetry returned alongside every llm.py response."""

    model_used: str
    cached: bool
    latency_seconds: float
    attempts: int = 1


class ReviewResult(BaseModel):
    """Complete PR review report produced by baseline or multi-agent reviewers."""

    repo: str
    pr_number: int
    reviewer_mode: str
    verdict: Verdict
    summary: str
    comments: list[ReviewComment]
    linter_issues: list[LinterIssue]
    model_used: str
    cached: bool
    latency_seconds: float
    agent_trace: list[AgentNodeTrace] = Field(default_factory=list)
