# PROJECT BRIEF — ReviewPilot
Read this file and PROGRESS.md before every task.

## About me
I'm Awais, an AI intern (BSCS, AI/ML). Windows, PowerShell, Python. I've built LangGraph agents and RAG apps but I'm NEW to MCP. Teach me each new concept in simple words before writing code. One small step at a time.

## What we are building
ReviewPilot: an AI code reviewer for GitHub pull requests.
1. An MCP server (a "tool box") with tools: get_pr_diff, list_pr_files, read_file, run_linters (ruff + bandit).
2. A LangGraph team of agents that uses those tools:
   - Triage: splits the PR into files and ranks risk
   - 3 reviewers in parallel: Security, Logic/Bugs, Tests/Readability
   - Verifier: removes comments that point to wrong lines or have no evidence
   - Formatter: produces review comments + a summary verdict
3. A GitHub Action that posts the review on my own repos' PRs.
4. An evaluation: ~25 PRs with planted bugs + ~10 clean PRs. Measure bugs caught, false comments, and speed. Compare against a simple single-prompt reviewer.
5. A Streamlit dashboard showing eval results and agent traces.

## Free tools only
Python 3.12, MCP Python SDK, LangGraph, Gemini API (free tier), ruff, bandit, GitHub Actions (public repos), SQLite, Streamlit.

## Phases (each ends with a checkpoint I can test myself)
1. Setup + MCP server with get_pr_diff, list_pr_files, read_file. Checkpoint: a test client lists the tools and prints my sandbox PR's diff.
2. run_linters tool + single-prompt baseline reviewer. Checkpoint: baseline reviews one PR from the command line.
3. LangGraph agent team. Checkpoint: multi-agent review of one PR as structured JSON.
4. GitHub Action. Checkpoint: opening a PR in my sandbox repo gets review comments.
5. Benchmark of ~35 PRs + eval script. Checkpoint: results table for baseline vs multi-agent.
6. Tracing + Streamlit dashboard. Checkpoint: dashboard shows results and one full trace.
7. README with diagram and real results, demo video, LinkedIn post.

## Rules for the coding agent
- Work ONLY on the current phase in PROGRESS.md. Show a plan first and wait for my approval.
- Explain every new file in simple words when done. I must be able to explain this code in interviews.
- Give exact PowerShell commands. Virtual env in .venv.
- MCP Python SDK is v2.x: use `from mcp.server.mcpserver import MCPServer`, NOT `mcp.server.fastmcp`. Check installed library versions before writing code.
- Use a src/ layout with pyproject.toml; install with `pip install -e .`
- Secrets only in .env (add .env to .gitignore first). Read-only GitHub token until Phase 4.
- All Gemini calls go through one file (llm.py) with retries, caching and a fallback model.
- Never run git push or delete files without asking me.
- Never invent results. Every number in the README must come from a script I ran.
- When a phase is done: update PROGRESS.md and stop.