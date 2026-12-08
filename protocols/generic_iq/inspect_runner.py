#!/usr/bin/env python3
"""Protocol-agnostic raw IQ blind inspection runner (Protocol Pack #2).

Supports ci16le / ci16be / cf32le / cf32be / csv-iq inputs and outputs the 3 standard
platform contract files: summary.json, events.jsonl, artifacts.json.
"""

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple

import numpy as np

# Ensure platform root is importable for core.contracts
PLATFORM_ROOT = Path(__file__).resolve().parents[2]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core.contracts import append_event, atomic_write_json, write_artifacts, write_summary


def read_iq_window(path: Path, fmt: str, max_samples: int = 131072) -> Tuple[np.ndarray, int]:
    """Read up to `max_samples` complex samples cleanly without loading GBs into RAM."""
    fmt_l = (fmt or "").lower()
    size = path.stat().st_size

    if fmt_l == "csv-iq" or path.suffix.lower() == ".csv":
        vals: List[complex] = []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                parts = s.split(",")
                if len(parts) < 2:
                    continue
                try:
                    re, im = float(parts[0]), float(parts[1])
                except ValueError:
                    continue
                vals.append(complex(re, im))
                if len(vals) >= max_samples:
                    break
        arr = np.asarray(vals, dtype=np.complex64)
        return arr, int(arr.size)

    if fmt_l in ("ci16le", "ci16_le", ""):
        total = size // 4
        n = min(total, max_samples)
        raw = np.fromfile(path, dtype="<i2", count=n * 2)
        arr = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)) / 32768.0
        return arr, int(total)

    if fmt_l in ("ci16be", "ci16_be"):
        total = size // 4
        n = min(total, max_samples)
        raw = np.fromfile(path, dtype=">i2", count=n * 2)
        arr = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)) / 32768.0
        return arr, int(total)

    if fmt_l in ("cf32le", "cf32_le"):
        total = size // 8
        n = min(total, max_samples)
        arr = np.fromfile(path, dtype="<c8", count=n)
        return arr, int(total)

    if fmt_l in ("cf32be", "cf32_be"):
        total = size // 8
        n = min(total, max_samples)
        raw = np.fromfile(path, dtype=">f4", count=n * 2)
        arr = raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)
        return arr, int(total)

    raise ValueError(f"Unsupported IQ format for generic_iq: {fmt}")


def compute_welch_psd(z: np.ndarray, fs: float, nfft: int = 256) -> Tuple[np.ndarray, np.ndarray]:
    if z.size < nfft:
        nfft = max(32, 1 << int(math.floor(math.log2(max(32, z.size)))))
    hop = max(1, nfft // 2)
    win = np.hanning(nfft).astype(np.float64)
    win_pow = float(np.sum(win ** 2))
    acc = np.zeros(nfft, dtype=np.float64)
    count = 0
    for start in range(0, z.size - nfft + 1, hop):
        seg = (z[start : start + nfft] - np.mean(z[start : start + nfft])) * win
        spec = np.fft.fftshift(np.fft.fft(seg, nfft))
        acc += (np.abs(spec) ** 2) / (win_pow * fs)
        count += 1
        if count >= 256:
            break
    if count == 0:
        acc = np.ones(nfft) * 1e-12
    else:
        acc /= count
    freqs_mhz = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs)) / 1e6
    psd_db = 10.0 * np.log10(np.maximum(acc, 1e-15))
    return freqs_mhz, psd_db


def estimate_occupied_bw(freqs_mhz: np.ndarray, psd_db: np.ndarray) -> float:
    lin = 10.0 ** (psd_db / 10.0)
    cdf = np.cumsum(lin)
    total = float(cdf[-1]) if cdf.size else 0.0
    if total <= 0:
        return 0.0
    low_idx = int(np.searchsorted(cdf, 0.025 * total))
    high_idx = int(np.searchsorted(cdf, 0.975 * total))
    high_idx = min(high_idx, freqs_mhz.size - 1)
    return float(max(0.0, freqs_mhz[high_idx] - freqs_mhz[low_idx]))


def scan_autocorr_peaks(z: np.ndarray, max_lag: int = 2048, top_k: int = 5) -> List[Dict[str, Any]]:
    """Normalized sliding autocorrelation magnitude over candidate lags to expose CP / repeated preambles."""
    n = min(z.size, 8192)
    if n < 64:
        return []
    x = z[:n].astype(np.complex128)
    x = x - np.mean(x)
    eff_max_lag = min(max_lag, n // 2)
    win_len = min(512, n - eff_max_lag)
    if win_len < 32:
        return []

    a = x[:win_len]
    norm_a = float(np.sqrt(np.sum(np.abs(a) ** 2))) + 1e-12
    scores = np.zeros(eff_max_lag + 1, dtype=np.float64)
    for lag in range(16, eff_max_lag + 1):
        b = x[lag : lag + win_len]
        norm_b = float(np.sqrt(np.sum(np.abs(b) ** 2))) + 1e-12
        scores[lag] = abs(np.vdot(a, b)) / (norm_a * norm_b)

    peaks: List[Dict[str, Any]] = []
    # Pick well-separated top local peaks
    work = scores.copy()
    for _ in range(top_k):
        idx = int(np.argmax(work))
        val = float(work[idx])
        if idx < 16 or val < 0.08:
            break
        peaks.append({"lag_samples": idx, "corr_mag": round(val, 4)})
        lo = max(0, idx - 12)
        hi = min(work.size, idx + 13)
        work[lo:hi] = 0.0
    return peaks


def main() -> None:
    parser = argparse.ArgumentParser(description="Generic unknown-IQ blind inspection runner")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    run_id = manifest["run_id"]
    capture = manifest["capture"]
    options = manifest.get("options") or {}

    fs = options.get("sample_rate_hz") or capture.get("sample_rate_hz")
    fmt = options.get("format") or capture.get("format") or "ci16le"
    if not fs or float(fs) <= 0:
        write_summary(
            out_dir,
            run_id=run_id,
            protocol="generic_iq",
            status="needs_input",
            input_sha256=capture["sha256"],
            metrics={},
            message="缺少复数采样率 sample_rate_hz，请补充采样率 (Hz) 后恢复作业。",
        )
        sys.exit(2)

    fs = float(fs)
    src_path = Path(capture["path"])
    append_event(out_dir, "receive", f"开始通用 IQ 初探：{src_path.name} ({fmt}, {fs/1e6:.3f} MS/s)")

    z, total_samples = read_iq_window(src_path, fmt, max_samples=int(options.get("max_samples") or 131072))
    finite_mask = np.isfinite(z)
    z = z[finite_mask]
    if z.size < 32:
        raise RuntimeError("有效复数样点不足 32 点，无法执行初探")

    rms = float(np.sqrt(np.mean(np.abs(z) ** 2)))
    dc_i = float(np.mean(z.real))
    dc_q = float(np.mean(z.imag))
    clip_ratio = float(np.mean((np.abs(z.real) >= 0.995) | (np.abs(z.imag) >= 0.995)))
    iq_power_ratio = float(np.var(z.imag) / (np.var(z.real) + 1e-12))

    freqs_mhz, psd_db = compute_welch_psd(z, fs, nfft=256)
    occ_bw_mhz = estimate_occupied_bw(freqs_mhz, psd_db)
    peaks = scan_autocorr_peaks(z, max_lag=min(2048, z.size // 2), top_k=5)

    # Time envelope (64 blocks)
    n_blocks = min(64, max(4, z.size // 64))
    blk = (z.size // n_blocks) * n_blocks
    env_pwr = np.mean(np.abs(z[:blk].reshape(n_blocks, -1)) ** 2, axis=1)
    env_db = [round(float(10.0 * np.log10(max(v, 1e-12))), 2) for v in env_pwr]
    duration_ms = round((total_samples / fs) * 1000.0, 4)

    psd_file = out_dir / "psd.json"
    atomic_write_json(psd_file, {
        "sample_rate_hz": fs,
        "unit": "dBFS/Hz",
        "freq_mhz": [round(float(x), 4) for x in freqs_mhz],
        "power_db": [round(float(x), 2) for x in psd_db],
        "occupied_bw_95_mhz": round(occ_bw_mhz, 3),
    })

    diag_file = out_dir / "blind_diagnostics.json"
    atomic_write_json(diag_file, {
        "total_samples": total_samples,
        "inspected_samples": int(z.size),
        "duration_ms": duration_ms,
        "rms": round(rms, 6),
        "dc_i": round(dc_i, 6),
        "dc_q": round(dc_q, 6),
        "clipping_ratio": round(clip_ratio, 6),
        "iq_var_ratio": round(iq_power_ratio, 4),
        "occupied_bw_95_mhz": round(occ_bw_mhz, 3),
        "autocorr_peaks": peaks,
        "time_envelope_db": env_db,
    })

    write_artifacts(out_dir, [
        {"id": "psd", "kind": "plot", "path": "psd.json", "label": "基带功率谱 (PSD)", "mime": "application/json"},
        {"id": "blind_diagnostics", "kind": "report", "path": "blind_diagnostics.json", "label": "通用初探诊断数据", "mime": "application/json"},
    ])

    top_lag = peaks[0]["lag_samples"] if peaks else None
    top_corr = peaks[0]["corr_mag"] if peaks else None
    msg = (
        f"通用初探完成：共 {total_samples:,} 样点 ({duration_ms} ms)，抽检 {z.size:,} 点，"
        f"95% 占用带宽约 {occ_bw_mhz:.2f} MHz"
        + (f"，最强自相关周期峰滞后 {top_lag} 点 (|R|={top_corr})" if top_lag else "，未检出显著短周期自相关峰")
    )
    append_event(out_dir, "receive", msg)

    write_summary(
        out_dir,
        run_id=run_id,
        protocol="generic_iq",
        status="completed",
        input_sha256=capture["sha256"],
        metrics={
            "total_samples": total_samples,
            "inspected_samples": int(z.size),
            "sample_rate_hz": fs,
            "duration_ms": duration_ms,
            "rms": round(rms, 6),
            "clipping_ratio": round(clip_ratio, 6),
            "occupied_bw_95_mhz": round(occ_bw_mhz, 3),
            "top_autocorr_lag": top_lag,
            "top_autocorr_mag": top_corr,
        },
        message=msg,
        protocol_data={
            "source_kind": capture.get("source_kind"),
            "rf_meta": capture.get("rf_meta") or {},
            "autocorr_peaks": peaks,
            "time_envelope_db": env_db,
        },
    )


if __name__ == "__main__":
    main()
