# ReviewPilot — LinkedIn Post Drafts

Two ready-to-publish options. **Option A** is recommended—honest benchmark trade-offs consistently get far more engagement from senior engineers and recruiters than generic project announcements. Attach your 90-second demo video (from `docs/DEMO_VIDEO_SCRIPT.md`) or a screenshot of the Streamlit dashboard + PR #2 inline comments.

---

## Option A — Honest Engineering Benchmark Story (Recommended)

I built an AI pull request code reviewer using **MCP (Python SDK v2) + a 6-node LangGraph team**—and then benchmarked it against a simple single-prompt baseline on 35 PRs.

The honest result surprised me: **the single-prompt baseline beat my 6-agent graph on both speed and raw precision on small PRs.**

Here is what I built with **ReviewPilot** (100% free stack: Python 3.12, MCP SDK v2, LangGraph, Gemini Free Tier, Ruff + Bandit, GitHub Actions, SQLite, Streamlit):

1. **Decoupled MCP Server (`stdio`):** Exposes `list_pr_files`, `get_pr_diff`, `read_file`, and `run_linters` (running `ruff` + `bandit` in a sandboxed temp directory) so any agent or script can reuse the same tools.
2. **6-Node LangGraph Team:** `Triage` → 3 parallel specialist reviewers (`Security`, `Logic/Bugs`, `Tests/Readability`) merged via state reducers → a **2-stage Verifier** (deterministic bounds checks + LLM evidence audit) → `Formatter`.
3. **Production Guardrails:** Centralized `llm.py` gateway (SHA-256 SQLite cache, 45s timeouts, exponential backoff, automatic model failover) + a reusable Composite GitHub Action (`action.yml`) with diff-hunk line mapping and `HTTP 422` fallbacks.
4. **35-PR Reproducible Benchmark (`25` buggy PRs / `28` planted bugs + `10` lint-clean PRs with unit tests):**
   - **Bug Recall:** `28/28 (100.0%)` for both Baseline and Multi-Agent (`0` failed runs)
   - **Comment Precision / F1:** Baseline `86.5% / 92.8%` vs. Multi-Agent `73.9% / 85.0%`
   - **Clean-PR False Comments:** `3` each (`70.0%` clean approval rate)
   - **Avg Latency:** Baseline `5.24s` vs. Multi-Agent `20.09s` (**3.8x faster**)
   - **Verifier Impact:** Dropped `20 / 66` specialist draft comments (**30.3% noise cut**) with zero recall loss.

**What the error analysis taught me:**
- 11 of Multi-Agent's 12 "unmatched" comments weren't hallucinations—they came from the dedicated `Tests/Readability` agent flagging missing unit tests or untested edge cases that weren't in our planted-bug ground truth.
- Multi-agent pipelines aren't automatically better everywhere: on small 1–2 file PRs, deterministic static linters (`ruff` + `bandit`) + a tight single prompt are faster and cleaner. Multi-agent teams earn their latency when you need domain-isolated auditing, verification traces, and larger multi-file PRs.

Everything—including the 35-PR dataset, SQLite traces, Streamlit dashboard, and live GitHub Action comments—is open source and reproducible:
🔗 Repo: https://github.com/awaiss0629/reviewpilot
🔗 Live Bot Review Demo (PR #2): https://github.com/awaiss0629/reviewpilot-sandbox/pull/2

Would love feedback from engineers working with MCP or evaluating multi-agent systems!

#AI #LangGraph #MCP #ModelContextProtocol #MachineLearning #Python #GitHubActions #LLMEvaluation #OpenSource

---

## Option B — Short Portfolio Showcase (Best Paired with the 90-Second Video)

Just wrapped up **ReviewPilot** — an end-to-end AI Pull Request reviewer built on a 100% free stack (**MCP Python SDK v2, LangGraph, Ruff + Bandit, Gemini API, GitHub Actions, SQLite, and Streamlit**).

What it does:
- Exposes GitHub PR inspection + sandboxed `ruff`/`bandit` static analysis through a standalone **MCP v2 server**
- Runs a **6-node parallel LangGraph team** (Triage → Security / Logic / Tests reviewers → Verifier → Formatter)
- Posts inline PR review comments automatically via a reusable **GitHub Action** (live demo on PR #2!)
- Benchmarks **Single-Prompt Baseline vs. Multi-Agent** across **35 PRs** (25 buggy + 10 clean), visualized alongside per-node SQLite execution traces in **Streamlit**

Key numbers from the 35-PR eval (`gemini-3.5-flash-lite`):
- `100%` bug recall (`28/28`) for both Baseline and Multi-Agent
- Verifier filtered `30.3%` of noisy specialist drafts (`20/66` dropped) with zero recall loss
- Baseline ran `3.8x` faster (`5.24s` vs. `20.09s`) with higher precision (`86.5%` vs. `73.9%`) on small PRs—a great reminder to always benchmark multi-agent complexity against a strong baseline!

Check out the full code, architecture diagram, and benchmark dataset on GitHub:
🔗 https://github.com/awaiss0629/reviewpilot

#AI #LangGraph #MCP #Python #GitHubActions #Streamlit #MachineLearning #SoftwareEngineering
