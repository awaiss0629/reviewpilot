"""Launch the ReviewPilot Phase 6 Streamlit dashboard."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    dashboard_path = (
        Path(__file__).resolve().parents[1] / "src" / "reviewpilot" / "dashboard.py"
    )
    cmd = [sys.executable, "-m", "streamlit", "run", str(dashboard_path), *sys.argv[1:]]
    proc = subprocess.run(cmd, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
