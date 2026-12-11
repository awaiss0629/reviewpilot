# PROGRESS
## Current phase: Phase 4 — GitHub Action (Awaiting your sandbox repo PR checkpoint)

### Done
#### Phase 1 (Completed)
- Initialized local Git repository (`git init`), `.gitignore`, `.env.example`, and `.env`.
- Created Python 3.12.9 `.venv` and editable package `reviewpilot==0.1.0`.
- Built `src/reviewpilot/github_client.py`, `src/reviewpilot/mcp_server.py`, and `scripts/test_mcp_client.py`.
- Verified Phase 1 checkpoint against live sandbox PR `awaiss0629/reviewpilot-sandbox#1`.

#### Phase 2 (Completed)
- Added `run_linters` (`ruff==0.17.6` + `bandit==1.9.4`) to `src/reviewpilot/linters.py` and `src/reviewpilot/mcp_server.py`.
- Built `src/reviewpilot/models.py`, `src/reviewpilot/llm.py`, `src/reviewpilot/baseline_reviewer.py`, and `scripts/run_baseline.py`.
- Verified Phase 2 checkpoint live on `awaiss0629/reviewpilot-sandbox#1`: `17.11s` (`cached=False`) -> `8.97s` (`cached=True`).

#### Phase 3 (Completed)
- Installed `langgraph==1.2.25`, added multi-agent schemas in `src/reviewpilot/models.py`, and built the 6-node parallel LangGraph team in `src/reviewpilot/agent_team.py` + `scripts/run_agent_team.py`.
- Verified Phase 3 checkpoint live on `awaiss0629/reviewpilot-sandbox#1`: `62.77s` uncached structured JSON -> `12.26s` cached `--pretty` (verifier filtered 3 candidates down to 2 high-severity zero-division bugs).

#### Phase 4 (Code & local dry-run complete; awaiting live sandbox PR checkpoint)
- Polished `src/reviewpilot/llm.py` (`PerDay` daily-quota immediate fallback + `DEFAULT_TERTIARY_MODEL = "gemini-3.6-flash"`) and `src/reviewpilot/agent_team.py` (`unwrap_exception_group` for clean AnyIO errors).
- Added `submit_github_pr_review` to `src/reviewpilot/github_client.py` with automatic HTTP `422` self-review (`COMMENT`) and inline diff-hunk fallbacks.
- Created `src/reviewpilot/github_poster.py` (unified diff-hunk parser `parse_diff_right_lines`, Markdown formatter, GitHub Actions `$GITHUB_EVENT_PATH` auto-detection, and `--dry-run` / CLI runner) plus `scripts/post_pr_review.py` and `reviewpilot-action` CLI entrypoint in `pyproject.toml`.
- Created reusable Composite GitHub Action `action.yml`, self-review workflow `.github/workflows/reviewpilot.yml`, and sandbox repo workflow template `examples/sandbox-reviewpilot-workflow.yml`.
- Verified `ruff` self-check, YAML validation, Phase 4 unit tests (`ALL_PHASE4_UNIT_TESTS_PASSED`), and live `scripts\post_pr_review.py --dry-run` on `awaiss0629/reviewpilot-sandbox#1` (`event="REQUEST_CHANGES"`, 2 inline `RIGHT` comments).

### How to run
1. Preview the exact GitHub PR review payload locally without posting:
   ```powershell
   .\.venv\Scripts\python.exe scripts\post_pr_review.py --dry-run
   ```
2. After pushing `reviewpilot` to GitHub (`awaiss0629/reviewpilot`), adding `GEMINI_API_KEY` to `awaiss0629/reviewpilot-sandbox` Actions Secrets, and adding `examples/sandbox-reviewpilot-workflow.yml` to `.github/workflows/reviewpilot.yml` in `awaiss0629/reviewpilot-sandbox`, open a new PR in `awaiss0629/reviewpilot-sandbox` to trigger automated review comments.

### Problems / notes
- System default `python` is 3.14.7; always run commands with `.\.venv\Scripts\python.exe` (Python 3.12.9).
- GitHub REST API blocks `APPROVE` / `REQUEST_CHANGES` on your own PR when using a personal token (`422`) and rejects inline comments outside diff hunks; `submit_github_pr_review` and `parse_diff_right_lines` handle both automatically.
- Awaiting Awais's GitHub Actions live PR checkpoint in `awaiss0629/reviewpilot-sandbox` before moving to Phase 5 (Benchmark + Eval).
