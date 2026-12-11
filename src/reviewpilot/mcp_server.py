"""MCP server exposing read-only GitHub pull request tools for ReviewPilot."""

from __future__ import annotations

import logging
import sys
from collections.abc import Awaitable
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from reviewpilot import __version__
from reviewpilot.github_client import (
    fetch_file_content,
    fetch_pr_diff,
    fetch_pr_files,
)
from reviewpilot.linters import lint_pr_files

# IMPORTANT: Never write logs to stdout on an stdio MCP server because stdout
# carries the JSON-RPC protocol stream. All logging must go to stderr.
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="[MCP Server] %(levelname)s: %(message)s",
)
logger = logging.getLogger(__name__)

mcp = MCPServer(
    "ReviewPilot",
    version=__version__,
    instructions="Read-only GitHub pull request inspection tools for ReviewPilot.",
)

_T = TypeVar("_T")


async def _run_github_call(coro: Awaitable[_T]) -> _T:
    """Execute a GitHub coroutine and surface expected validation/API errors to the client."""
    try:
        return await coro
    except (ValueError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def get_pr_diff(repo: str, pr_number: int) -> str:
    """Fetch the full unified git diff for a GitHub pull request.

    Args:
        repo: GitHub repository in 'owner/repo' format (e.g. 'octocat/Hello-World').
        pr_number: Pull request number (1 or greater).
    """
    logger.info("Tool get_pr_diff called for %s#%s", repo, pr_number)
    return await _run_github_call(fetch_pr_diff(repo=repo, pr_number=pr_number))


@mcp.tool()
async def list_pr_files(repo: str, pr_number: int) -> list[dict[str, Any]]:
    """List files changed in a GitHub pull request along with change stats, ref SHA, and patch.

    Args:
        repo: GitHub repository in 'owner/repo' format (e.g. 'octocat/Hello-World').
        pr_number: Pull request number (1 or greater).
    """
    logger.info("Tool list_pr_files called for %s#%s", repo, pr_number)
    return await _run_github_call(fetch_pr_files(repo=repo, pr_number=pr_number))


@mcp.tool()
async def read_file(repo: str, path: str, ref: str = "") -> str:
    """Read the raw text content of a file in a GitHub repository.

    Args:
        repo: GitHub repository in 'owner/repo' format (e.g. 'octocat/Hello-World').
        path: Path to the file inside the repository (e.g. 'src/app.py').
        ref: Optional branch name, tag, or commit SHA. Leave empty for the default branch.
    """
    logger.info("Tool read_file called for %s:%s (ref=%s)", repo, path, ref or "<default>")
    return await _run_github_call(fetch_file_content(repo=repo, path=path, ref=ref))


@mcp.tool()
async def run_linters(
    repo: str,
    pr_number: int,
    paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Run ruff and bandit static analysis on changed Python files in a pull request.

    Args:
        repo: GitHub repository in 'owner/repo' format (e.g. 'octocat/Hello-World').
        pr_number: Pull request number (1 or greater).
        paths: Optional list of relative Python file paths to restrict linting to.
    """
    logger.info("Tool run_linters called for %s#%s (paths=%s)", repo, pr_number, paths or "all")
    issues = await _run_github_call(lint_pr_files(repo=repo, pr_number=pr_number, paths=paths))
    return [issue.model_dump() for issue in issues]


def main() -> None:
    """Start the ReviewPilot MCP server over stdio."""
    logger.info("Starting ReviewPilot MCP server (v%s) over stdio...", __version__)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
