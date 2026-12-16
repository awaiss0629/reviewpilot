# ReviewPilot — 90-Second Demo Video Script

Record in **1080p** using **OBS Studio**, **Windows Clipchamp**, or **Loom**. Aim for **75–90 seconds** total (ideal length for LinkedIn autoplay and recruiter clicks).

---

## Pre-Recording Checklist (2 Minutes Before Recording)
- [ ] **Hide secrets:** Never open `.env` on camera. Keep only `README.md`, GitHub PR `#2`, PowerShell, and Streamlit visible.
- [ ] **Browser zoom:** Set Chrome/Edge to **110%–125%** so text is crisp on mobile LinkedIn feeds.
- [ ] **Start Streamlit first:** Run `.\.venv\Scripts\python.exe scripts\run_dashboard.py` so `http://localhost:8501` is already loaded.
- [ ] **Warm cache check:** Run `.\.venv\Scripts\python.exe scripts\run_agent_team.py --pretty` once beforehand so the live CLI clip replays cleanly from SQLite in ~12s (or edit out the wait).
- [ ] **Open 3 tabs side by side:**
  1. `https://github.com/awaiss0629/reviewpilot-sandbox/pull/2` (Conversation & Files changed view)
  2. `https://github.com/awaiss0629/reviewpilot` (scrolled to the Mermaid architecture diagram)
  3. `http://localhost:8501` (Streamlit dashboard)

---

## Shot-by-Shot Timeline (90 Seconds)

### Scene 1 (0:00 – 0:15) — The Hook: Live GitHub Action Review
- **On screen:** Open `awaiss0629/reviewpilot-sandbox/pull/2`. Scroll smoothly over `github-actions[bot]`'s **`CHANGES_REQUESTED`** review and the 3 inline comments (`auth_helper.py:1` unused `os`, line `5` `eval()`, line `9` `IndexError`).
- **Voiceover:**
  > "I built **ReviewPilot**, an AI pull request reviewer built on a 100% free stack—MCP, LangGraph, Ruff, Bandit, Gemini, and GitHub Actions. Whenever I open a PR, it automatically posts line-by-line review comments directly on the diff—catching unused imports, critical `eval()` security flaws, and runtime `IndexError` bugs."

### Scene 2 (0:15 – 0:35) — The Architecture (MCP + Parallel LangGraph)
- **On screen:** Switch to the `README.md` Mermaid diagram on `awaiss0629/reviewpilot`. Hover over the MCP Server box, the 6-node LangGraph pipeline, and `llm.py`.
- **Voiceover:**
  > "Instead of hardcoding tools inside an agent, I decoupled GitHub and static linters (`ruff` and `bandit`) into a standalone **MCP Python SDK v2 server** over `stdio`. On top of it, a **6-node LangGraph team** triages the PR, runs **Security, Logic, and Tests reviewers in parallel**, passes every draft through a **two-stage Verifier** to cut hallucinations, and routes all Gemini calls through one cached gateway with automatic fallback."

### Scene 3 (0:35 – 0:50) — Live Terminal Trace & SQLite Caching
- **On screen:** Switch to PowerShell and run:
  ```powershell
  .\.venv\Scripts\python.exe scripts\run_agent_team.py --pretty
  ```
  Highlight the verdict, the 2 verified comments, and the 6-node `Agent Trace` at the bottom showing `cached=True` (`0.00s–0.01s` per LLM node).
- **Voiceover:**
  > "Locally, every Gemini prompt is hashed into a SQLite cache—so re-running a full 6-node review replays every LLM node in milliseconds, and every run logs structured spans to SQLite."

### Scene 4 (0:50 – 1:20) — Streamlit Dashboard & Honest 35-PR Benchmark
- **On screen:** Switch to `http://localhost:8501`:
  1. **Tab 1 (`Benchmark Overview`):** Pause 6 seconds on the Baseline vs. Multi-Agent table, Quality & Latency charts, and the blue **Verifier Impact** box (`46/66` kept, `20` drafts dropped — `30.3%` noise cut).
  2. **Tab 2 (`PR-by-PR Comparison`):** Briefly select `PR-23` (multi-file SQLi + ZeroDivisionError) showing ground truth vs. side-by-side comments.
  3. **Tab 3 (`Agent Trace Inspector`):** Select `benchmark/pr-03#3 (multi_agent)` and scroll over the horizontal 6-node latency bar chart and `verifier: Kept 2/3`.
- **Voiceover:**
  > "To avoid guessing whether multi-agent was actually better, I built a 35-PR benchmark—25 buggy PRs with 28 planted defects and 10 clean PRs with unit tests—and evaluated it in Streamlit. Both caught **100% of planted bugs**, and the Verifier dropped **30% of noisy drafts** (`20` out of `66`). Interestingly, on small 1-to-2-file PRs, the single-prompt baseline was actually **3.8x faster** (`5.2s` vs `20.1s`) with higher raw precision (`86.5%` vs `73.9%`) because our dedicated Tests agent flagged missing unit tests even outside planted bugs. In Tab 3, I can inspect any PR's full 6-node SQLite trace."

### Scene 5 (1:20 – 1:30) — Closing CTA
- **On screen:** Return briefly to the top of `https://github.com/awaiss0629/reviewpilot`.
- **Voiceover:**
  > "Everything is open source, reproducible, and runs on free tools. Check out the repo and benchmark results in the link below!"
