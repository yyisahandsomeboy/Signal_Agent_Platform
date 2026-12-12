#!/usr/bin/env python3
"""Survey the whole capture and inspect one localized window of the original IQ."""

import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.contracts import append_event, atomic_write_json, write_artifacts, write_summary
from core.signal_kit import autocorr_scan, read_iq, scan_energy, welch_psd


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    capture = manifest["capture"]
    options = manifest.get("options") or {}
    out = args.out
    identity = dict(run_id=manifest["run_id"], protocol="generic_iq", input_sha256=capture["sha256"])
    fs = float(options.get("sample_rate_hz") or capture.get("sample_rate_hz") or 0)
    fmt = options.get("format") or capture.get("format")
    if not fmt or not math.isfinite(fs) or fs <= 0:
        message = "请补充可靠的复采样率 sample_rate_hz (Hz) 与复样点格式 format。"
        append_event(out, "receive", message)
        write_artifacts(out, [])
        write_summary(out, **identity, status="needs_input", metrics={}, message=message)
        sys.exit(2)

    path = Path(capture["path"])
    limit = int(options.get("max_samples", 131072))
    if not 32 <= limit <= 1048576:
        raise ValueError("max_samples must be between 32 and 1048576")
    append_event(out, "receive", f"全程扫描 {path.name} ({fmt}, {fs / 1e6:.3f} MS/s)")
    scan = scan_energy(path, fmt, threshold_db=float(options.get("threshold_db", 6.0)))
    total = scan["total_samples"]
    if total < 32:
        raise ValueError("有效复数样点不足 32 点，无法执行初探")
    scan.update(input_sha256=capture["sha256"], format=fmt, sample_rate_hz=fs)
    atomic_write_json(out / "energy_windows.json", scan)

    # Align the fine window with the strongest burst's leading edge. Keep a
    # complete window for short or late events and retain original coordinates.
    region = scan["strongest_region"]
    count = min(limit, total)
    start = min(region[0], total - count) if region else 0
    window = [start, start + count]
    z = read_iq(path, fmt, start, count).astype(np.complex128)
    if z.size != count:
        raise ValueError("Observation window length changed during survey")
    append_event(out, "receive", f"精查原始复样点 [{start}, {start + count})，全程发现 {scan['region_count']} 个候选活动段")
    psd = welch_psd(z, fs, nfft=min(256, 1 << (count.bit_length() - 1)))
    bw = psd["occupied_bw_95_mhz"]
    atomic_write_json(out / "psd.json", {
        "sample_rate_hz": fs,
        "inspection_window": window,
        "unit": "dBFS/Hz",
        "freq_mhz": psd["freqs_mhz"],
        "power_db": psd["psd_db"],
        "occupied_bw_95_mhz": bw,
    })

    # Place the correlation reference at the onset even when the PSD window
    # has moved left to keep its complete sample count near the end of a file.
    ac_start = region[0] if region else start
    x = z[ac_start - start:ac_start - start + 8192]
    peaks = []
    if len(x) >= 64:
        result = autocorr_scan(x, max_lag=min(2048, len(x) // 2), win_len=512)
        peaks = [
            {"lag_samples": p["lag"], "corr_mag": p["magnitude"]}
            for p in result["top_peaks"] if p["magnitude"] >= 0.08
        ][:5]
    blocks = np.array_split(z, min(64, max(4, count // 64)))
    envelope = [round(10 * math.log10(max(float(np.mean(np.abs(b) ** 2)), 1e-12)), 2) for b in blocks]
    metrics = {
        "total_samples": total,
        "scanned_samples": scan["scanned_samples"],
        "region_count": scan["region_count"],
        "coverage_fraction": scan["coverage_fraction"],
        "inspected_samples": count,
        "sample_rate_hz": fs,
        "duration_ms": 1000 * total / fs,
        "rms": scan["rms"],
        "clipping_ratio": scan["clipping_ratio"],
        "occupied_bw_95_mhz": bw,
        "top_autocorr_lag": peaks[0]["lag_samples"] if peaks else None,
        "top_autocorr_mag": peaks[0]["corr_mag"] if peaks else None,
    }
    observations = {
        "inspection_window": window,
        "autocorr_window": [ac_start, ac_start + len(x)],
        "autocorr_peaks": peaks,
        "time_envelope_db": envelope,
        "regions": scan["regions"],
        "regions_truncated": scan["regions_truncated"],
        "strongest_region": region,
        "resolution_samples": scan["resolution_samples"],
    }
    atomic_write_json(out / "blind_diagnostics.json", {
        **metrics, **observations,
        "dc_i": float(z.real.mean()),
        "dc_q": float(z.imag.mean()),
        "iq_var_ratio": float(np.var(z.imag) / (np.var(z.real) + 1e-12)),
    })
    write_artifacts(out, [
        {"id": "psd", "kind": "plot", "path": "psd.json", "label": "局部功率谱 (PSD)", "mime": "application/json"},
        {"id": "blind_diagnostics", "kind": "report", "path": "blind_diagnostics.json", "label": "通用初探诊断数据", "mime": "application/json"},
        {"id": "energy_windows", "kind": "report", "path": "energy_windows.json", "label": "全程活动区间", "mime": "application/json"},
    ])
    message = (
        f"全程扫描 {total:,} 点，候选活动段 {scan['region_count']} 个。"
        f"精查 [{start}, {start + count}) 的 95% 占用带宽约 {bw:.4g} MHz。"
    )
    append_event(out, "receive", message)
    write_summary(
        out, **identity, status="completed", metrics=metrics, message=message,
        protocol_data={**observations, "source_kind": capture.get("source_kind"), "rf_meta": capture.get("rf_meta") or {}},
    )


if __name__ == "__main__":
    main()
