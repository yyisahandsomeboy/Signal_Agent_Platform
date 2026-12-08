#!/usr/bin/env bash
# Safely link read-only heavy assets (data/, upstream/, venv, C++ LDPC workers,
# and read-only reference judge fixtures) from the golden Starlink_Signal_Processing
# baseline into Signal_Agent_Platform without duplicating GBs of files or modifying
# the original baseline directory.
set -euo pipefail

PLATFORM_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
BASELINE_ROOT="${STARLINK_BASELINE_ROOT:-/home/yeah/Industry_sponsored_project/Starlink_Signal_Processing}"

if [ ! -d "$BASELINE_ROOT" ]; then
  echo "Baseline directory not found: $BASELINE_ROOT" >&2
  exit 1
fi

link_if_missing() {
  local src="$1"
  local dst="$2"
  if [ ! -e "$src" ]; then
    echo "[skip] source missing: $src"
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  if [ -L "$dst" ] || [ -e "$dst" ]; then
    echo "[ok]   already present: $dst"
  else
    ln -s "$src" "$dst"
    echo "[link] $dst -> $src"
  fi
}

# Read-only heavy datasets & upstream MATLAB/models
link_if_missing "$BASELINE_ROOT/data" "$PLATFORM_ROOT/data"
link_if_missing "$BASELINE_ROOT/upstream" "$PLATFORM_ROOT/upstream"
link_if_missing "$BASELINE_ROOT/vendor" "$PLATFORM_ROOT/vendor"

# Shared Python 3.12 scientific venv (NumPy / h5py)
link_if_missing "$BASELINE_ROOT/receiver_v1/.venv" "$PLATFORM_ROOT/.venv"
link_if_missing "$BASELINE_ROOT/receiver_v1/.venv" "$PLATFORM_ROOT/protocols/starlink_ku/receiver_v1/.venv"

# Native compiled C++ LDPC workers (kept out of Git)
link_if_missing "$BASELINE_ROOT/receiver_v1/ldpc_worker" "$PLATFORM_ROOT/protocols/starlink_ku/receiver_v1/ldpc_worker"
link_if_missing "$BASELINE_ROOT/research_v1/ldpc_decoder" "$PLATFORM_ROOT/protocols/starlink_ku/research_v1/ldpc_decoder"

# Platform-owned runtime directories (isolated from baseline!)
mkdir -p "$PLATFORM_ROOT/runtime/runs" \
         "$PLATFORM_ROOT/runtime/iq" \
         "$PLATFORM_ROOT/runtime/snapshots" \
         "$PLATFORM_ROOT/runtime/sandbox" \
         "$PLATFORM_ROOT/runtime/judge_v1" \
         "$PLATFORM_ROOT/dsh/.runtime"

# Read-only golden reference JSONs for Xidian/UT grading (isolated evidence DB stays local!)
for ref_file in word-reference.json ut-grid-checked.json ut-qa-summary.json phy_summary.json mac_and_fec.json; do
  link_if_missing "$BASELINE_ROOT/runtime/judge_v1/$ref_file" "$PLATFORM_ROOT/runtime/judge_v1/$ref_file"
done

echo "Baseline read-only asset linking complete."
