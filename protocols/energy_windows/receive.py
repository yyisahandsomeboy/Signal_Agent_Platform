#!/usr/bin/env python3
"""Report elevated-energy sample intervals without any waveform assumptions."""

import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.contracts import append_event, atomic_write_json, write_artifacts, write_summary
from core.signal_kit import scan_energy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    capture = manifest["capture"]
    options = manifest.get("options") or {}
    out = args.out
    identity = dict(run_id=manifest["run_id"], protocol="energy_windows", input_sha256=capture["sha256"])
    fs = float(options.get("sample_rate_hz") or capture.get("sample_rate_hz") or 0)
    fmt = options.get("format") or capture.get("format")
    if not fmt or not math.isfinite(fs) or fs <= 0:
        message = "请补充可靠的复采样率 sample_rate_hz (Hz) 与复样点格式 format。"
        append_event(out, "receive", message)
        write_artifacts(out, [])
        write_summary(out, **identity, status="needs_input", metrics={}, message=message)
        sys.exit(2)

    append_event(out, "receive", "全程测量分块能量和背景分位数")
    scan = scan_energy(Path(capture["path"]), fmt, threshold_db=float(options.get("threshold_db", 6.0)))
    scan.update(input_sha256=capture["sha256"], format=fmt, sample_rate_hz=fs)
    atomic_write_json(out / "energy_windows.json", scan)
    write_artifacts(out, [{
        "id": "energy_windows", "kind": "report", "path": "energy_windows.json",
        "label": "全程活动区间", "mime": "application/json",
    }])
    metrics = {
        name: scan[name] for name in ("total_samples", "scanned_samples", "coverage_fraction",
                                      "region_count", "rms", "clipping_ratio", "sample_rate_hz")
    }
    metrics.update(inspected_samples=0, duration_ms=1000 * scan["total_samples"] / fs)
    message = f"全程扫描 {scan['total_samples']:,} 点，检出 {scan['region_count']} 个候选活动段。"
    append_event(out, "receive", message)
    write_summary(
        out, **identity, status="completed", metrics=metrics, message=message,
        protocol_data={k: scan[k] for k in ("regions", "regions_truncated", "strongest_region", "resolution_samples")},
    )


if __name__ == "__main__":
    main()
