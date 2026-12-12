"""Exercise the live MCP -> API -> worker path using a controlled non-radio fixture."""
import argparse
from pathlib import Path
import json
import os
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.mcp_server import PlatformMcpBridge
from core.paths import SNAPSHOTS_DIR


def run(bridge, key):
    source = SNAPSHOTS_DIR / "fixtures" / "late-window-v1.cf32"
    source.parent.mkdir(parents=True, exist_ok=True)
    data = np.zeros(262144, dtype="<c8")
    data[180000:190000] = 0.25 + 0.25j
    if not source.exists():
        with source.open("xb") as f:
            data.tofile(f)
    if source.read_bytes() != data.tobytes():
        raise ValueError("Fixture path already contains different data")
    call = bridge.call_tool
    cap = call("register_capture", {
        "path": str(source), "sample_rate_hz": 1000000, "label": "Synthetic late window (1 MS/s)"
    })["capture"]
    runs = []
    for protocol in (None, "energy_windows"):
        options = {"protocol": protocol} if protocol else {}
        result = call("start_run", {
            "capture_id": cap["id"], "sync": True, "request_key": key + (protocol or "auto"), **options,
        })["run"]
        if result["state"] != "completed":
            raise RuntimeError(f"Inspect {result['id']}: {result['state']} {result.get('error')}")
        detail = call("get_run", {"run_id": result["id"]})
        summary = detail["summary"]
        assert summary["protocol"] == (protocol or "generic_iq")
        assert summary["metrics"]["scanned_samples"] == data.size
        # Read the full JSON artifact; the conversation view deliberately limits nesting.
        artifact = call("read_artifact", {"run_id": result["id"], "path": "energy_windows.json"})
        assert json.loads(artifact["content"])["regions"] == [[180000, 190000]]
        runs.append(result["id"])
    return {"capture_id": cap["id"], "generic_iq": runs[0], "energy_windows": runs[1],
            "interval": [180000, 190000], "scanned_samples": data.size}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default=os.environ.get("SIGNAL_PLATFORM_API", "http://127.0.0.1:18765"))
    parser.add_argument("--key", required=True, help="Use a new prefix for a fresh calculation")
    args = parser.parse_args()
    print(json.dumps(run(PlatformMcpBridge(args.api), args.key), indent=2))
