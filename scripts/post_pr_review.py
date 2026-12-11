"""CLI wrapper for running ReviewPilot and posting PR review comments to GitHub."""

from __future__ import annotations

from reviewpilot.github_poster import cli_main

if __name__ == "__main__":
    raise SystemExit(cli_main())
