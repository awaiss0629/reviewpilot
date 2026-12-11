"""Checkpoint test client for the ReviewPilot Phase 1 MCP server."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from dotenv import load_dotenv
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult

_PLACEHOLDER_REPO = "your-username/reviewpilot-sandbox"


def _configure_utf8_stdout() -> None:
    """Ensure Windows PowerShell stdout handles Unicode diffs safely."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _parse_default_pr(raw: str | None) -> int | None:
    """Parse SANDBOX_PR_NUMBER from .env when valid."""
    if not raw or not raw.strip().isdigit():
        return None
    pr_num = int(raw.strip())
    return pr_num if pr_num >= 1 else None


def _extract_text(result: CallToolResult) -> str:
    """Join text content blocks from an MCP CallToolResult."""
    parts: list[str] = []
    for block in result.content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    if parts:
        return "\n".join(parts)
    if result.structured_content is not None:
        return json.dumps(result.structured_content, indent=2)
    return ""


def _extract_files_payload(result: CallToolResult) -> list[dict[str, Any]]:
    """Extract the list of PR file dicts from an MCP CallToolResult."""
    structured = result.structured_content
    if isinstance(structured, dict) and isinstance(structured.get("result"), list):
        return structured["result"]
    if isinstance(structured, list):
        return structured

    raw_text = _extract_text(result).strip()
    if not raw_text:
        return []

    parsed = json.loads(raw_text)
    if isinstance(parsed, dict) and isinstance(parsed.get("result"), list):
        return parsed["result"]
    if isinstance(parsed, list):
        return parsed
    return [parsed]


def _pick_sample_file(files: list[dict[str, Any]], explicit_file: str) -> tuple[str, str]:
    """Choose a file path and commit ref to preview with read_file."""
    if explicit_file:
        for item in files:
            if item.get("filename") == explicit_file:
                return explicit_file, str(item.get("ref", ""))
        return explicit_file, ""

    for item in files:
        if item.get("status") != "removed" and item.get("filename"):
            return str(item["filename"]), str(item.get("ref", ""))
    return "", ""


async def _run_checkpoint(args: argparse.Namespace) -> int:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "reviewpilot.mcp_server"],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )

    async with Client(server_params) as client:
        print("=== 1. Connected to ReviewPilot MCP Server ===")
        tools_result = await client.list_tools()
        print(f"Discovered {len(tools_result.tools)} MCP tool(s):")
        for tool in tools_result.tools:
            first_line = (tool.description or "").strip().splitlines()[0] if tool.description else ""
            props = list(tool.input_schema.get("properties", {}).keys())
            print(f"  - {tool.name}({', '.join(props)}): {first_line}")

        if args.list_only:
            return 0

        repo = (args.repo or "").strip()
        if not repo or repo == _PLACEHOLDER_REPO:
            print(
                "\nNo sandbox repo configured yet.\n"
                "Update SANDBOX_REPO and SANDBOX_PR_NUMBER in .env, or pass:\n"
                "  .\\.venv\\Scripts\\python.exe scripts\\test_mcp_client.py --repo owner/repo --pr 1"
            )
            return 0

        if args.pr is None or args.pr < 1:
            print(
                "\nInvalid or missing PR number.\n"
                "Set SANDBOX_PR_NUMBER in .env (e.g. 1) or pass --pr <number>."
            )
            return 1

        print(f"\n=== 2. Calling list_pr_files for {repo}#{args.pr} ===")
        files_res = await client.call_tool("list_pr_files", {"repo": repo, "pr_number": args.pr})
        if files_res.is_error:
            print(f"Error calling list_pr_files: {_extract_text(files_res)}")
            return 1

        files = _extract_files_payload(files_res)
        print(f"Found {len(files)} changed file(s):")
        for item in files:
            print(
                f"  - {item.get('filename')} [{item.get('status')}] "
                f"(+{item.get('additions', 0)} / -{item.get('deletions', 0)})"
            )

        print(f"\n=== 3. Calling get_pr_diff for {repo}#{args.pr} ===")
        diff_res = await client.call_tool("get_pr_diff", {"repo": repo, "pr_number": args.pr})
        if diff_res.is_error:
            print(f"Error calling get_pr_diff: {_extract_text(diff_res)}")
            return 1

        diff_text = _extract_text(diff_res)
        print(diff_text if diff_text.strip() else "(empty diff)")

        sample_path, sample_ref = _pick_sample_file(files, args.file)
        if sample_path:
            print(f"\n=== 4. Calling read_file for {sample_path} (first 20 lines) ===")
            read_args: dict[str, Any] = {"repo": repo, "path": sample_path}
            if sample_ref:
                read_args["ref"] = sample_ref
            file_res = await client.call_tool("read_file", read_args)
            if file_res.is_error:
                print(f"Error calling read_file: {_extract_text(file_res)}")
                return 1

            content_lines = _extract_text(file_res).splitlines()
            for idx, line in enumerate(content_lines[:20], start=1):
                print(f"{idx:3d} | {line}")
            if len(content_lines) > 20:
                print(f"... ({len(content_lines) - 20} more lines)")

    return 0


def main() -> int:
    _configure_utf8_stdout()
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Test client for the ReviewPilot Phase 1 MCP server."
    )
    parser.add_argument(
        "--repo",
        default=os.getenv("SANDBOX_REPO", ""),
        help="GitHub repo in 'owner/repo' format (defaults to SANDBOX_REPO in .env).",
    )
    parser.add_argument(
        "--pr",
        type=int,
        default=_parse_default_pr(os.getenv("SANDBOX_PR_NUMBER")),
        help="Pull request number (defaults to SANDBOX_PR_NUMBER in .env).",
    )
    parser.add_argument(
        "--file",
        default="",
        help="Optional file path to read via read_file (defaults to first changed PR file).",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Only connect to the MCP server, list available tools, and exit.",
    )
    args = parser.parse_args()
    return asyncio.run(_run_checkpoint(args))


if __name__ == "__main__":
    raise SystemExit(main())
