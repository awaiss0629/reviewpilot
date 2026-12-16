# ReviewPilot

**An AI Pull Request Code Reviewer powered by MCP (Python SDK v2), LangGraph, Ruff + Bandit, Gemini Free Tier, GitHub Actions, SQLite Tracing, and Streamlit.**

ReviewPilot decouples GitHub + static analysis tools inside a standalone **Model Context Protocol (MCP) server** and orchestrates a **6-node parallel LangGraph agent team** to review pull requests, verify its own comments to cut noise, post inline reviews via GitHub Actions, and benchmark itself against a single-prompt baseline across 35 pull requests.

> **100% Free Stack:** Python 3.12 · MCP Python SDK v2 (`MCPServer`) · LangGraph · Gemini API (Free Tier) · Ruff · Bandit · GitHub Actions (public repos) · SQLite · Streamlit

---

## Architecture

```mermaid
flowchart TD
    Trigger["GitHub PR / CLI / 35-PR Eval Runner"] --> Client["Shared MCP Client (stdio)"]

    subgraph MCP["MCP Server v2 (src/reviewpilot/mcp_server.py)"]
        T1["list_pr_files"]
        T2["get_pr_diff"]
        T3["read_file"]
        T4["run_linters (ruff + bandit)"]
    end

    Client <-->|"JSON-RPC over stdio"| MCP

    subgraph LG["6-Node LangGraph Team (src/reviewpilot/agent_team.py)"]
        N1["1. Triage Agent (risk ranking)"]
        N2["2a. Security Reviewer"]
        N3["2b. Logic & Bugs Reviewer"]
        N4["2c. Tests & Readability Reviewer"]
        N5["3. Two-Stage Verifier (Bounds Check + LLM Audit)"]
        N6["4. Formatter (Verdict + Summary)"]

        N1 --> N2
        N1 --> N3
        N1 --> N4
        N2 --> N5
        N3 --> N5
        N4 --> N5
        N5 --> N6
    end

    Client --> N1
    LG --> LLM["Centralized LLM Gateway (src/reviewpilot/llm.py)\nSQLite SHA-256 Cache · Exponential Backoff · Model Failover"]
    LLM --> Gemini["Google Gemini API (Free Tier)"]

    N6 --> Out1["GitHub Action Inline PR Review (action.yml)"]
    N6 --> Out2["SQLite Run & Span Traces (results/traces.db)"]
    Out2 --> Out3["Streamlit Observability Dashboard (dashboard.py)"]
```

### Key Engineering Decisions
- **Tool Decoupling with MCP SDK v2:** `src/reviewpilot/mcp_server.py` uses `from mcp.server.mcpserver import MCPServer` over `stdio` (logging strictly to `stderr` so `stdout` carries clean JSON-RPC). Both the Baseline reviewer and LangGraph team consume the exact same 4 tools (`list_pr_files`, `get_pr_diff`, `read_file`, `run_linters`) over a single shared MCP client session per review.
- **Deterministic Static Analysis First:** `run_linters` writes changed `.py` files into a path-traversal-guarded `TemporaryDirectory` and executes `ruff` + `bandit` (`stdin=subprocess.DEVNULL`) so known bugs and security flaws get exact line numbers before LLM calls.
- **Parallel Fan-Out & State Reducers:** After `triage`, three specialist reviewers (`security_reviewer`, `logic_reviewer`, `tests_readability_reviewer`) execute concurrently in one LangGraph super-step, merging candidate comments safely via `Annotated[list[DraftComment], operator.add]`.
- **Two-Stage Verifier:** Stage A runs zero-token guardrails (dropping nonexistent files, out-of-bounds line numbers, empty evidence, and exact duplicates). Stage B audits remaining drafts against numbered source code to drop duplicates and weak claims.
- **Resilient Free-Tier LLM Gateway (`llm.py`):** Every Gemini call flows through one module featuring a SHA-256 SQLite response cache (`.cache/llm_cache.db`), 45s HTTP timeouts, exponential-backoff retries, immediate failover on `404` / `limit: 0` / daily `PerDay` quotas, and automatic model fallback.
- **Production GitHub Review Posting (`github_poster.py`):** Parses unified diff hunks (`@@ -old +new @@`) so in-hunk comments attach inline (`side: "RIGHT"`) while out-of-hunk comments move cleanly to the review body, plus automatic `HTTP 422` fallbacks for self-review restrictions.

---

## Live GitHub Action Proof

Opening a PR in the companion sandbox repository ([`awaiss0629/reviewpilot-sandbox#2`](https://github.com/awaiss0629/reviewpilot-sandbox/pull/2)) automatically triggered **ReviewPilot PR Review** via the reusable Composite Action (`uses: awaiss0629/reviewpilot@main`):
- **`github-actions[bot]`** submitted **`CHANGES_REQUESTED`** with **3 exact inline comments** on `auth_helper.py`:
  - `auth_helper.py:1` — `[LOW | readability]` unused `import os`
  - `auth_helper.py:5` — `[CRITICAL | security]` arbitrary code execution via `eval()`
  - `auth_helper.py:9` — `[HIGH | bug]` empty-list `IndexError` on `admins[0]`

---

## Real 35-PR Benchmark Results

Both reviewers were evaluated on the exact same version-controlled 35-PR Python benchmark ([`benchmarks/dataset.json`](benchmarks/dataset.json): **25 buggy PRs** containing **28 planted bugs** across 5 defect categories + **10 clean PRs** with proper validation, `unittest` suites, and `0` ruff/bandit warnings). Every number below comes directly from running `scripts/run_eval.py` ([`results/eval_summary.md`](results/eval_summary.md), run `2026-12-15T13:22:57Z`, models: `gemini-3.5-flash-lite` primary / `gemini-3.1-flash-lite` fallback):

| Metric | Baseline (Single-Prompt) | Multi-Agent (LangGraph) |
|---|---:|---:|
| PRs Evaluated (Buggy / Clean) | 35 (25 / 10) | 35 (25 / 10) |
| Failed PR Runs | 0 | 0 |
| Bugs Caught (Recall) | **28 / 28 (100.0%)** | **28 / 28 (100.0%)** |
| Comment Precision | **86.5%** (32 / 37) | 73.9% (34 / 46) |
| F1 Score | **92.8%** | 85.0% |
| Unmatched Comments (All PRs) | 5 | 12 |
| False Comments on Clean PRs | 3 | 3 |
| Clean PR Approval Rate | 7 / 10 (70.0%) | 7 / 10 (70.0%) |
| Verdict Accuracy (All PRs) | 91.4% | 91.4% |
| Avg Latency (s / PR) | **5.24s** | 20.09s |
| Median Latency (s / PR) | **5.19s** | 18.02s |

### Bug Recall by Category

| Category | Baseline (Single-Prompt) | Multi-Agent (LangGraph) |
|---|---:|---:|
| `security` (SQLi, `eval`, `shell=True`, path traversal, MD5, `pickle`) | 6 / 6 (100.0%) | 6 / 6 (100.0%) |
| `logic` (ZeroDiv, mutable default, off-by-one, inverted auth, etc.) | 7 / 7 (100.0%) | 7 / 7 (100.0%) |
| `edge_cases` (`None` deref, bounds, redirect bypass, recursion, index) | 5 / 5 (100.0%) | 5 / 5 (100.0%) |
| `api_resources` (truthy HTTP status, file leak, missing timeout, token log) | 4 / 4 (100.0%) | 4 / 4 (100.0%) |
| `multi_file` (2-file PRs with 2 distinct bugs each) | 6 / 6 (100.0%) | 6 / 6 (100.0%) |

### Honest Error Analysis & Takeaways
1. **The Verifier measurably cut noise:** Across the 29 multi-agent runs that produced candidate drafts, the 3 parallel specialists emitted **66** draft comments; the `verifier` node dropped **20** noisy/duplicate drafts (`46/66` kept — a **30.3% reduction**) while preserving **100.0% bug recall (`28/28`)**.
2. **Why Multi-Agent had 12 unmatched comments vs. Baseline's 5:** Inspecting `results/eval_results.json` revealed that **11 of the 12** unmatched Multi-Agent comments came from the dedicated `tests_readability_reviewer` flagging missing unit tests on buggy PRs or missing edge-case test assertions on clean PRs (e.g., `test_safe_pagination.py` did not test `page_size < 1`). Because ground truth only scored the 28 planted security/logic defects, those extra test suggestions lowered raw precision.
3. **Architecture trade-off:** On compact 1–2 file PRs, a well-structured single-prompt baseline paired with MCP static linters (`5.24s`, `92.8% F1`) is **3.8x faster** and higher-precision than a 6-node multi-agent graph (`20.09s`, `85.0% F1`). Multi-agent architectures earn their latency when you need domain-isolated auditing (dedicated security + test reviewers), explicit verification traces, or larger multi-file PRs.

---

## Quickstart (Windows PowerShell)

### 1. Clone & Install (Python 3.12)
```powershell
git clone https://github.com/awaiss0629/reviewpilot.git
cd reviewpilot
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e .
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` (`.env` is gitignored) and fill in your free keys:
```powershell
Copy-Item .env.example .env
```
Required in `.env`:
- `GITHUB_TOKEN`: Fine-grained GitHub PAT (`Contents: Read-only`, `Pull requests: Read-only`; upgrade `Pull requests` to `Read and write` only if posting reviews from your local CLI)
- `GEMINI_API_KEY`: Free API key from [Google AI Studio](https://aistudio.google.com/apikey)
- `SANDBOX_REPO` & `SANDBOX_PR_NUMBER`: Default `owner/repo` and PR `#` for CLI commands

### 3. Run Every Component

```powershell
# Phase 1 & 2: List all 4 MCP tools over stdio & inspect a PR
.\.venv\Scripts\python.exe scripts\test_mcp_client.py --list-only
.\.venv\Scripts\python.exe scripts\test_mcp_client.py

# Phase 2: Single-prompt baseline reviewer
.\.venv\Scripts\python.exe scripts\run_baseline.py

# Phase 3: 6-node LangGraph multi-agent reviewer (JSON by default, or --pretty)
.\.venv\Scripts\python.exe scripts\run_agent_team.py
.\.venv\Scripts\python.exe scripts\run_agent_team.py --pretty

# Phase 4: Preview GitHub PR inline review payload without posting
.\.venv\Scripts\python.exe scripts\post_pr_review.py --dry-run

# Phase 5: Run the 35-PR benchmark (or --limit 4 for a quick sanity run)
.\.venv\Scripts\python.exe scripts\run_eval.py --limit 4
.\.venv\Scripts\python.exe scripts\run_eval.py

# Phase 6: Launch the Streamlit evaluation & SQLite trace dashboard
.\.venv\Scripts\python.exe scripts\run_dashboard.py
```

### 4. Use ReviewPilot in Any GitHub Repo (GitHub Actions)
1. Add `GEMINI_API_KEY` under your repo's **Settings → Secrets and variables → Actions**.
2. Add `.github/workflows/reviewpilot.yml` using [`examples/sandbox-reviewpilot-workflow.yml`](examples/sandbox-reviewpilot-workflow.yml):
```yaml
name: ReviewPilot PR Review
on:
  pull_request:
    types: [opened, synchronize, reopened]
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - name: Run ReviewPilot
        uses: awaiss0629/reviewpilot@main
        with:
          gemini_api_key: ${{ secrets.GEMINI_API_KEY }}
          github_token: ${{ secrets.GITHUB_TOKEN }}
          reviewer_mode: multi_agent
```

---

## Project Structure

```text
reviewpilot/
├── action.yml                                 # Reusable Composite GitHub Action
├── .github/workflows/reviewpilot.yml          # Self-review workflow for this repo
├── examples/sandbox-reviewpilot-workflow.yml  # Drop-in workflow for external repos
├── pyproject.toml                             # src/ package metadata & CLI entrypoints
├── benchmarks/
│   └── dataset.json                           # Exported 35-PR benchmark (25 buggy + 10 clean)
├── results/
│   ├── eval_results.json                      # Full per-PR eval results + agent traces
│   └── eval_summary.md                        # Generated Baseline vs. Multi-Agent tables
├── docs/
│   ├── DEMO_VIDEO_SCRIPT.md                   # 90-second demo recording guide
│   └── LINKEDIN_POST.md                       # Ready-to-publish LinkedIn post drafts
├── scripts/
│   ├── test_mcp_client.py                     # MCP stdio checkpoint client
│   ├── run_baseline.py                        # Baseline reviewer CLI
│   ├── run_agent_team.py                      # LangGraph multi-agent CLI
│   ├── post_pr_review.py                      # GitHub PR review poster CLI
│   ├── run_eval.py                            # 35-PR benchmark CLI
│   └── run_dashboard.py                       # Streamlit dashboard launcher
└── src/reviewpilot/
    ├── github_client.py                       # Async GitHub REST API client + 422 review fallbacks
    ├── linters.py                             # Sandboxed ruff + bandit JSON runner
    ├── mcp_server.py                          # MCP SDK v2 server exposing 4 PR tools
    ├── models.py                              # Shared Pydantic v2 data contracts
    ├── llm.py                                 # Centralized Gemini gateway (SQLite cache + retries + fallback)
    ├── baseline_reviewer.py                   # Single-prompt baseline reviewer
    ├── agent_team.py                          # 6-node parallel LangGraph workflow
    ├── github_poster.py                       # Diff-hunk line mapper + GitHub Actions runner
    ├── benchmark_data.py                      # 35-PR Python fixture generator
    ├── evaluator.py                           # Ground-truth scorer & metrics aggregator
    ├── tracing.py                             # SQLite run & span trace store (results/traces.db)
    └── dashboard.py                           # 3-tab Streamlit observability dashboard
```
