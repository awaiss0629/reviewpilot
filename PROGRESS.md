# PROGRESS
## Current phase: All Phases Complete (Phases 1–7 Done)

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
- Verified Phase 3 checkpoint live on `awaiss0629/reviewpilot-sandbox#1`: `62.77s` uncached structured JSON -> `12.26s` cached `--pretty`.

#### Phase 4 (Completed)
- Built `submit_github_pr_review` (`github_client.py`), diff-hunk inline comment mapper (`github_poster.py`), reusable Composite Action (`action.yml`), and workflow templates (`.github/workflows/reviewpilot.yml`, `examples/sandbox-reviewpilot-workflow.yml`).
- Published `awaiss0629/reviewpilot` (`main` at `7a33a5f`), configured `GEMINI_API_KEY` and workflow in `awaiss0629/reviewpilot-sandbox`, and verified live on `awaiss0629/reviewpilot-sandbox#2` (`github-actions[bot]` posted `CHANGES_REQUESTED` with 3 inline comments on `auth_helper.py:1, 5, 9`).

#### Phase 5 (Completed)
- Created the 35-PR benchmark dataset (`src/reviewpilot/benchmark_data.py`, `benchmarks/dataset.json`: 25 buggy PRs / 28 planted bugs + 10 clean PRs with 0 ruff/bandit warnings) and evaluation engine (`src/reviewpilot/evaluator.py`, `scripts/run_eval.py`).
- Verified Phase 5 live on all 35 PRs (`gemini-3.5-flash-lite` primary, `gemini-3.1-flash-lite` fallback; `results/eval_results.json` and `results/eval_summary.md`):
  - **Baseline (Single-Prompt):** 28/28 recall (100.0%), 86.5% precision (32/37), 92.8% F1, 3 clean-PR false comments (70.0% clean approval), 5.24s avg latency.
  - **Multi-Agent (LangGraph):** 28/28 recall (100.0%), 73.9% precision (34/46), 85.0% F1, 3 clean-PR false comments (70.0% clean approval), 20.09s avg latency; `verifier` dropped 20/66 draft comments (`30.3%` noise reduction) with zero recall loss.

#### Phase 6 (Completed)
- Added `streamlit>=1.40.0` (`streamlit==1.68.0`, `altair==6.4.0`, `pandas==3.1.2`) to `pyproject.toml` and installed in `.venv`.
- Created SQLite trace store `src/reviewpilot/tracing.py` (`review_runs` + `node_spans` tables in `results/traces.db`) wired into `baseline_reviewer.py`, `agent_team.py`, and `evaluator.py`, backfilling all 70 Phase 5 benchmark runs.
- Built the 3-tab Streamlit observability dashboard (`src/reviewpilot/dashboard.py`, `scripts/run_dashboard.py`) and verified both headless `AppTest` (`3.47s`, `0` exceptions) and live browser inspection.

#### Phase 7 (Completed)
- Created portfolio `README.md` with Mermaid architecture diagram, live GitHub Actions PR #2 proof, real 35-PR benchmark tables, honest error analysis, PowerShell quickstart, and project structure.
- Updated `pyproject.toml` (`readme = "README.md"`) and `.gitignore` (added `.vscode/`).
- Created 90-second recording script `docs/DEMO_VIDEO_SCRIPT.md` and two ready-to-publish LinkedIn drafts in `docs/LINKEDIN_POST.md`.
- Verified all `README.md` numbers match `results/eval_results.json` and `results/traces.db`, verified `ruff check`, and created a clean local Git commit for Phases 5–7.

### How to run
```powershell
# MCP tools check
.\.venv\Scripts\python.exe scripts\test_mcp_client.py --list-only

# Baseline vs Multi-Agent review on sandbox PR
.\.venv\Scripts\python.exe scripts\run_baseline.py
.\.venv\Scripts\python.exe scripts\run_agent_team.py --pretty

# 35-PR Benchmark evaluation
.\.venv\Scripts\python.exe scripts\run_eval.py

# Streamlit dashboard (eval metrics + SQLite traces)
.\.venv\Scripts\python.exe scripts\run_dashboard.py
```

### Problems / notes
- System default `python` is 3.14.7; always run commands with `.\.venv\Scripts\python.exe` (Python 3.12.9).
- All 7 phases are complete and committed locally; run `git push` whenever you're ready to publish Phases 5–7 to `https://github.com/awaiss0629/reviewpilot`.
