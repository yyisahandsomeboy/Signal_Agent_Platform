#!/usr/bin/env python3
"""Master verification suite for Signal_Agent_Platform (Tier-3 Decoupled Architecture)."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PY = str(ROOT / ".venv" / "bin" / "python") if (ROOT / ".venv" / "bin" / "python").is_file() else sys.executable


def run_step(title: str, cmd: list[str], extra_env: dict | None = None) -> None:
    print(f"\n=== {title} ===", flush=True)
    env = dict(os.environ)
    env["SIGNAL_PLATFORM_ROOT"] = str(ROOT)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
    if proc.returncode != 0:
        raise SystemExit(f"FAILED: {title} (exit {proc.returncode})")


def main() -> None:
    run_step("1. Architecture Decoupling Red-Line Check (core/ & sources/)", [PY, "-B", "scripts/check_decoupling.py"])
    run_step("2. Platform Core, Generic IQ, Live Source & MCP Unit Tests", [PY, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"])

    # 3. Original Starlink research_v1 isolated tests inside protocols/starlink_ku
    starlink_pkg = str(ROOT / "protocols" / "starlink_ku")
    run_step(
        "3. Preserved Starlink research_v1 Regression Suite (10 tests)",
        [PY, "-B", "-m", "unittest", "research_v1.test_research", "research_v1.test_evidence_registry", "-v"],
        extra_env={"PYTHONPATH": f"{starlink_pkg}:{ROOT}"},
    )
    print("\nALL SIGNAL_AGENT_PLATFORM VERIFICATION GATES PASSED.", flush=True)


if __name__ == "__main__":
    # CLI workers inherit these paths too. Keep synthetic evidence out of live reports.
    with tempfile.TemporaryDirectory(prefix="signal-platform-tests-") as workspace:
        os.environ["SIGNAL_PLATFORM_RUNTIME"] = workspace
        os.environ["SIGNAL_PLATFORM_DB"] = str(Path(workspace) / "platform.sqlite3")
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        main()
