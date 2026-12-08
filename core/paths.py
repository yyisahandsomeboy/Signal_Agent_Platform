"""Unified path resolution for Signal_Agent_Platform.

All core modules resolve directories through this module so runtime state,
read-only datasets, protocol packs, and source snapshots stay cleanly isolated.
"""

import os
from pathlib import Path
import sys


PLATFORM_ROOT = Path(
    os.environ.get("SIGNAL_PLATFORM_ROOT", str(Path(__file__).resolve().parents[1]))
).resolve()

PROTOCOLS_DIR = PLATFORM_ROOT / "protocols"
SOURCES_DIR = PLATFORM_ROOT / "sources"
DATA_DIR = PLATFORM_ROOT / "data"
UPSTREAM_DIR = PLATFORM_ROOT / "upstream"
RUNTIME_DIR = Path(
    os.environ.get("SIGNAL_PLATFORM_RUNTIME", str(PLATFORM_ROOT / "runtime"))
).resolve()

RUNS_DIR = RUNTIME_DIR / "runs"
SNAPSHOTS_DIR = RUNTIME_DIR / "snapshots"
SANDBOX_DIR = RUNTIME_DIR / "sandbox"
DB_PATH = Path(
    os.environ.get("SIGNAL_PLATFORM_DB", str(RUNTIME_DIR / "platform.sqlite3"))
).resolve()


def scientific_python() -> str:
    """Return the NumPy/h5py-capable Python interpreter if linked, else current interpreter."""
    override = os.environ.get("SIGNAL_SCIENTIFIC_PYTHON")
    if override and Path(override).is_file():
        return override
    venv_py = PLATFORM_ROOT / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def ensure_runtime_dirs() -> None:
    for d in (RUNTIME_DIR, RUNS_DIR, SNAPSHOTS_DIR, SANDBOX_DIR):
        d.mkdir(parents=True, exist_ok=True)
