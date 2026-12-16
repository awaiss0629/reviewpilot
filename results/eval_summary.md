# ReviewPilot Benchmark Evaluation Results

- **Generated:** `2026-12-15T13:22:57Z`
- **Models:** `gemini-3.5-flash-lite` (fallback: `gemini-3.1-flash-lite`)
- **PRs in Run:** `35`

| Metric | Baseline (Single-Prompt) | Multi-Agent (LangGraph) |
|---|---:|---:|
| PRs Evaluated (Buggy / Clean) | 35 (25 / 10) | 35 (25 / 10) |
| Failed PR Runs | 0 | 0 |
| Bugs Caught (Recall) | 28 / 28 (100.0%) | 28 / 28 (100.0%) |
| Comment Precision | 86.5% (32 / 37) | 73.9% (34 / 46) |
| F1 Score | 92.8% | 85.0% |
| Unmatched Comments (All PRs) | 5 | 12 |
| False Comments on Clean PRs | 3 | 3 |
| Clean PR Approval Rate | 7 / 10 (70.0%) | 7 / 10 (70.0%) |
| Verdict Accuracy (All PRs) | 91.4% | 91.4% |
| Avg Latency (s / PR) | 5.24s | 20.09s |
| Median Latency (s / PR) | 5.19s | 18.02s |

## Bug Recall by Category

| Category | Baseline (Single-Prompt) | Multi-Agent (LangGraph) |
|---|---:|---:|
| security | 6 / 6 (100.0%) | 6 / 6 (100.0%) |
| logic | 7 / 7 (100.0%) | 7 / 7 (100.0%) |
| edge_cases | 5 / 5 (100.0%) | 5 / 5 (100.0%) |
| api_resources | 4 / 4 (100.0%) | 4 / 4 (100.0%) |
| multi_file | 6 / 6 (100.0%) | 6 / 6 (100.0%) |
