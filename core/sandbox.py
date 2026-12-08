"""Isolated Python experiment sandbox powered by bubblewrap (bwrap).

Provides a strictly network-disabled, credential-free, resource-limited Python
execution environment usable by BOTH:
  - Inner blind research sessions (via core.lab_runner)
  - Outer DSH interactive exploration dialog (via core.mcp_server)
"""

import hashlib
import os
from pathlib import Path
import resource
import shutil
import subprocess
from typing import Any, Dict, Optional

from .paths import SANDBOX_DIR, scientific_python


def _limit_resources(cpu_seconds: int, mem_mb: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    mem_bytes = mem_mb * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except (ValueError, OSError):
        pass


def run_sandbox_python(
    code: str,
    *,
    data_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    timeout_seconds: int = 20,
    mem_mb: int = 2048,
    max_output_bytes: int = 16000,
) -> Dict[str, Any]:
    """Execute a short analytical Python script inside a read-only bwrap sandbox.

    Inside the sandbox:
      - Network namespace is unshared (`--unshare-net`)
      - No user $HOME, no SSH keys, no API credentials, no project source tree
      - Optional `data_dir` is mounted read-only at `/data`
      - Scratch output directory is writable at `/work`
    """
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "Python code cannot be empty"}
    if len(code) > 32000:
        return {"ok": False, "error": "Python code exceeds 32 KB limit"}

    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
    run_work = Path(work_dir) if work_dir else (SANDBOX_DIR / digest[:16])
    run_work.mkdir(parents=True, exist_ok=True)
    script_path = run_work / f"exp_{digest[:12]}.py"
    script_path.write_text(code, encoding="utf-8")

    venv_python = Path(scientific_python())
    real_python = venv_python.resolve()
    bwrap = shutil.which("bwrap")

    if bwrap:
        cmd = [
            bwrap,
            "--die-with-parent",
            "--unshare-net",
            "--unshare-pid",
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--ro-bind", "/usr", "/usr",
            "--ro-bind", "/bin", "/bin",
            "--ro-bind", "/lib", "/lib",
        ]
        if Path("/lib64").exists():
            cmd += ["--ro-bind", "/lib64", "/lib64"]
        if Path("/etc/alternatives").exists():
            cmd += ["--ro-bind", "/etc/alternatives", "/etc/alternatives"]

        # Bind base Python prefix read-only & expose venv site-packages at /opt/site without leaking host paths
        base_prefix = real_python.parents[1]
        if not str(base_prefix).startswith("/usr") and base_prefix.exists():
            cmd += ["--ro-bind", str(base_prefix), str(base_prefix)]

        venv_prefix = venv_python.parent.parent.resolve()
        site_dirs = sorted(venv_prefix.glob("lib/python*/site-packages"))
        py_path_entries = []
        if site_dirs and site_dirs[0].is_dir():
            cmd += ["--ro-bind", str(site_dirs[0]), "/opt/site"]
            py_path_entries.append("/opt/site")

        if data_dir and Path(data_dir).exists():
            cmd += ["--ro-bind", str(Path(data_dir).resolve()), "/data"]
        cmd += [
            "--bind", str(run_work.resolve()), "/work",
            "--chdir", "/work",
            "--clearenv",
            "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "HOME", "/work",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        ]
        if py_path_entries:
            cmd += ["--setenv", "PYTHONPATH", ":".join(py_path_entries)]
        cmd += [
            str(real_python),
            f"/work/{script_path.name}",
        ]
        isolated = True
    else:
        # Clean fallback if bwrap is absent on a test host
        cmd = [str(venv_python), "-I", str(script_path)]
        isolated = False

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(run_work),
            capture_output=True,
            timeout=timeout_seconds,
            preexec_fn=lambda: _limit_resources(max(5, timeout_seconds), mem_mb),
        )
        stdout = proc.stdout[:max_output_bytes].decode("utf-8", errors="replace")
        stderr = proc.stderr[:max_output_bytes].decode("utf-8", errors="replace")
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "isolated_bwrap": isolated,
            "script_sha256": digest,
            "script_path": str(script_path),
            "data_mounted": bool(data_dir and Path(data_dir).exists()),
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "exit_code": -1,
            "isolated_bwrap": isolated,
            "script_sha256": digest,
            "error": f"Sandbox script timed out after {timeout_seconds}s",
            "stdout": (exc.stdout or b"")[:4000].decode("utf-8", errors="replace"),
            "stderr": (exc.stderr or b"")[:4000].decode("utf-8", errors="replace"),
        }
