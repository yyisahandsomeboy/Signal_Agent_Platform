"""Isolated Python experiment sandbox powered by bubblewrap (bwrap).

Provides a strictly network-disabled, credential-free, resource-limited Python
execution environment usable by BOTH:
  - Inner blind research sessions (via core.lab_runner)
  - Outer DSH interactive exploration dialog (via core.mcp_server)

Mounts `core/signal_kit` read-only at `/opt/signal_kit` (`import signal_kit as sk`)
and automatically harvests whitelisted artifacts from `/work/exports/`.
"""

import hashlib
import os
from pathlib import Path
import resource
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from .contracts import read_artifacts, write_artifacts
from .paths import PLATFORM_ROOT, RUNTIME_DIR, RUNS_DIR, SANDBOX_DIR, scientific_python


EXPORT_EXT_META: Dict[str, Tuple[str, str]] = {
    ".svg": ("plot", "image/svg+xml"),
    ".png": ("plot", "image/png"),
    ".json": ("report", "application/json"),
    ".csv": ("table", "text/csv"),
    ".txt": ("report", "text/plain"),
    ".bin": ("binary", "application/octet-stream"),
}
MAX_EXPORT_FILE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_EXPORT_FILES = 12


def _limit_resources(cpu_seconds: int, mem_mb: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    mem_bytes = mem_mb * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except (ValueError, OSError):
        pass


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def _harvest_exports(
    exports_dir: Path,
    digest: str,
    run_id: Optional[str],
    runs_dir: Path,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Scan `/work/exports/` for whitelisted files and archive them atomically."""
    exported: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    if not exports_dir.is_dir():
        return exported, skipped

    target_run_dir: Optional[Path] = None
    if run_id:
        safe_id = Path(str(run_id)).name
        if safe_id == str(run_id) and safe_id not in ("", ".", ".."):
            cand = (runs_dir / safe_id).resolve()
            if str(cand).startswith(str(runs_dir.resolve())):
                cand.mkdir(parents=True, exist_ok=True)
                target_run_dir = cand

    new_artifact_entries: List[Dict[str, Any]] = []
    for entry in sorted(exports_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_file():
            skipped.append({"filename": entry.name, "reason": "not_regular_file"})
            continue
        if entry.name.startswith("."):
            skipped.append({"filename": entry.name, "reason": "hidden_file"})
            continue
        ext = entry.suffix.lower()
        if ext not in EXPORT_EXT_META:
            skipped.append({"filename": entry.name, "reason": f"extension_not_allowed:{ext}"})
            continue
        size = entry.stat().st_size
        if size > MAX_EXPORT_FILE_BYTES:
            skipped.append({"filename": entry.name, "reason": f"exceeds_16mib:{size}"})
            continue
        if len(exported) >= MAX_EXPORT_FILES:
            skipped.append({"filename": entry.name, "reason": "max_files_limit_reached"})
            continue

        kind, mime = EXPORT_EXT_META[ext]
        if target_run_dir is not None:
            archived_name = f"{digest[:12]}_{entry.name}"
            rel_path = f"sandbox_exports/{archived_name}"
            dst = target_run_dir / rel_path
            _atomic_copy(entry, dst)
            art_entry = {
                "id": f"sandbox_{digest[:12]}_{entry.stem}",
                "kind": kind,
                "path": rel_path,
                "label": f"沙箱导出 ({entry.name})",
                "mime": mime,
                "bytes": size,
            }
            new_artifact_entries.append(art_entry)
            exported.append({
                "filename": entry.name,
                "path": rel_path,
                "kind": kind,
                "mime": mime,
                "bytes": size,
                "run_id": run_id,
                "archived": True,
            })
        else:
            try:
                rel_ref = str(entry.resolve().relative_to(RUNTIME_DIR.resolve()))
            except ValueError:
                rel_ref = f"exports/{entry.name}"
            exported.append({
                "filename": entry.name,
                "path": rel_ref,
                "kind": kind,
                "mime": mime,
                "bytes": size,
                "archived": False,
            })

    if target_run_dir is not None and new_artifact_entries:
        existing = read_artifacts(target_run_dir)
        by_path = {str(a.get("path")): a for a in existing if isinstance(a, dict)}
        for item in new_artifact_entries:
            by_path[item["path"]] = item
        write_artifacts(target_run_dir, list(by_path.values()))

    return exported, skipped


def run_sandbox_python(
    code: str,
    *,
    data_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    run_id: Optional[str] = None,
    runs_dir: Optional[Path] = None,
    timeout_seconds: int = 20,
    mem_mb: int = 2048,
    max_output_bytes: int = 16000,
) -> Dict[str, Any]:
    """Execute a short analytical Python script inside a read-only bwrap sandbox.

    Inside the sandbox:
      - Network namespace is unshared (`--unshare-net`)
      - No user $HOME, no SSH keys, no API credentials, no project source tree
      - `core/signal_kit` is mounted read-only at `/opt/signal_kit` (`import signal_kit as sk`)
      - Optional `data_dir` is mounted read-only at `/data`
      - Scratch output directory is writable at `/work`, with `/work/exports/` auto-harvested
    """
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "Python code cannot be empty"}
    if len(code) > 32000:
        return {"ok": False, "error": "Python code exceeds 32 KB limit"}

    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
    run_work = Path(work_dir) if work_dir else (SANDBOX_DIR / digest[:16])
    run_work.mkdir(parents=True, exist_ok=True)
    exports_dir = run_work / "exports"
    if exports_dir.exists():
        shutil.rmtree(exports_dir)
    exports_dir.mkdir(parents=True, exist_ok=True)

    script_path = run_work / f"exp_{digest[:12]}.py"
    script_path.write_text(code, encoding="utf-8")

    signal_kit_dir = (PLATFORM_ROOT / "core" / "signal_kit").resolve()
    venv_python = Path(scientific_python())
    real_python = venv_python.resolve()
    bwrap = shutil.which("bwrap")
    extra_env: Optional[Dict[str, str]] = None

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

        base_prefix = real_python.parents[1]
        if not str(base_prefix).startswith("/usr") and base_prefix.exists():
            cmd += ["--ro-bind", str(base_prefix), str(base_prefix)]

        venv_prefix = venv_python.parent.parent.resolve()
        site_dirs = sorted(venv_prefix.glob("lib/python*/site-packages"))
        py_path_entries: List[str] = []
        if site_dirs and site_dirs[0].is_dir():
            cmd += ["--ro-bind", str(site_dirs[0]), "/opt/site"]
            py_path_entries.append("/opt/site")

        if signal_kit_dir.is_dir():
            cmd += ["--ro-bind", str(signal_kit_dir), "/opt/signal_kit"]
            py_path_entries.append("/opt")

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
        cmd = [str(venv_python), str(script_path)]
        extra_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(run_work),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str((PLATFORM_ROOT / "core").resolve()),
        }
        isolated = False

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(run_work),
            env=extra_env,
            capture_output=True,
            timeout=timeout_seconds,
            preexec_fn=lambda: _limit_resources(max(5, timeout_seconds), mem_mb),
        )
        stdout = proc.stdout[:max_output_bytes].decode("utf-8", errors="replace")
        stderr = proc.stderr[:max_output_bytes].decode("utf-8", errors="replace")
        exported, skipped = _harvest_exports(
            exports_dir=exports_dir,
            digest=digest,
            run_id=run_id,
            runs_dir=Path(runs_dir) if runs_dir else RUNS_DIR,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "isolated_bwrap": isolated,
            "signal_kit_mounted": signal_kit_dir.is_dir(),
            "script_sha256": digest,
            "script_path": str(script_path),
            "data_mounted": bool(data_dir and Path(data_dir).exists()),
            "exported_artifacts": exported,
            "skipped_exports": skipped,
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "exit_code": -1,
            "isolated_bwrap": isolated,
            "signal_kit_mounted": signal_kit_dir.is_dir(),
            "script_sha256": digest,
            "error": f"Sandbox script timed out after {timeout_seconds}s",
            "exported_artifacts": [],
            "skipped_exports": [],
            "stdout": (exc.stdout or b"")[:4000].decode("utf-8", errors="replace"),
            "stderr": (exc.stderr or b"")[:4000].decode("utf-8", errors="replace"),
        }
