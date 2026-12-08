#!/usr/bin/env bash
set -euo pipefail

PLATFORM_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PY="${SIGNAL_SCIENTIFIC_PYTHON:-$PLATFORM_ROOT/.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY="python3"
fi
PORT="${SIGNAL_PLATFORM_PORT:-18765}"

cd "$PLATFORM_ROOT"
export SIGNAL_PLATFORM_ROOT="$PLATFORM_ROOT"
exec "$PY" -B -u -m core.server --host 127.0.0.1 --port "$PORT"
