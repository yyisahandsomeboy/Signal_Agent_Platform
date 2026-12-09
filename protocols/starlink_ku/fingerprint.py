"""WP2.4: Lightweight Starlink Ku-band downlink 4-feature regime fingerprint probe (G11).

Evaluates four measurable physical-layer fingerprints on any `raw_iq` capture without
launching full heavy decoding:
  - F1 Bandwidth: 95% occupied BW in [215, 245] MHz when fs >= 240 MS/s (else `bandwidth_truncated`)
  - F2 Center DC notch: |f| <= 1.5 MHz average power >= 6 dB below in-band reference shoulders
  - F3 PSS 128-sample repeat: sliding autocorrelation peak at lag 128 on 240 MS/s stream vs
    wrong-lag 96 / 160 negative controls (peak ratio >= 2.5)
  - F4 Frame period: inter-peak spacing matching 1/750 s = 1.3333 ms (+/- 0.015 ms)

Routing hint only; formal frame acceptance still requires control-header CRC-8.
"""

from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

import numpy as np

PACK_DIR = Path(__file__).resolve().parent
PLATFORM_ROOT = PACK_DIR.parents[1]
for _p in (str(PLATFORM_ROOT), str(PACK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.signal_kit.io_utils import read_iq
from core.signal_kit.spectral import welch_psd
from diagnostics._common import NOMINAL_FS_HZ, resample_to_nominal, resolve_capture_record


EXPECTED_FRAME_PERIOD_MS = 1000.0 / 750.0  # 1.333333 ms
FRAME_PERIOD_TOL_MS = 0.015


def _sliding_lag_corr_curve(v: np.ndarray, lag: int, win: int = 768) -> np.ndarray:
    """Normalized sliding complex autocorrelation magnitude at fixed `lag` over window `win`."""
    n = v.size
    if n <= lag + win + 4:
        return np.zeros(1, dtype=np.float64)
    prod = v[lag:] * np.conj(v[:-lag])
    c_re = np.concatenate(([0.0], np.cumsum(prod.real)))
    c_im = np.concatenate(([0.0], np.cumsum(prod.imag)))
    s_re = c_re[win:] - c_re[:-win]
    s_im = c_im[win:] - c_im[:-win]
    num = np.hypot(s_re, s_im)

    pwr = np.abs(v) ** 2
    cp = np.concatenate(([0.0], np.cumsum(pwr)))
    e1 = cp[win : win + num.size] - cp[: num.size]
    e2 = cp[lag + win : lag + win + num.size] - cp[lag : lag + num.size]
    denom = np.sqrt(np.maximum(e1 * e2, 1e-30))
    return num / denom


def _read_fast_iq_window(path: Path, fmt: str, count: int) -> np.ndarray:
    """Fast IQ reader supporting binary formats and large CSV files."""
    fmt_l = (fmt or "").strip().lower()
    if fmt_l in ("csv-iq", "csv"):
        # Fast NumPy / buffered parsing for multi-million-row CSVs (e.g. D-XD480)
        lines: List[str] = []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s or s[0].isalpha():
                    continue
                lines.append(s)
                if len(lines) >= count:
                    break
        if not lines:
            raise ValueError(f"No valid IQ rows in CSV file: {path}")
        arr = np.fromstring("\n".join(lines).replace(",", " "), sep=" ", dtype=np.float64)
        n_pairs = arr.size // 2
        return (arr[0 : 2 * n_pairs : 2] + 1j * arr[1 : 2 * n_pairs : 2]).astype(np.complex64)
    return read_iq(path, fmt=fmt, offset_samples=0, count=count)


def probe_starlink_signature_iq(iq: np.ndarray, fs_hz: float) -> Dict[str, Any]:
    """Run the 4-feature Starlink Ku physical fingerprint probe on an in-memory complex IQ array."""
    fs_hz = float(fs_hz)
    x = np.asarray(iq, dtype=np.complex128).ravel()
    if x.size < 2048:
        raise ValueError(f"IQ window too short ({x.size} samples) for fingerprint probe")

    # --- F1 & F2: Welch PSD (nfft=4096 to resolve the ~0.94 MHz 4-subcarrier DC gutter inside +/-1.5 MHz) ---
    psd_slice = x[: min(x.size, 524_288)]
    psd = welch_psd(psd_slice, fs_hz, nfft=4096 if psd_slice.size >= 8192 else 1024)
    freqs_mhz = np.asarray(psd["freqs_mhz"], dtype=np.float64)
    psd_db = np.asarray(psd["psd_db"], dtype=np.float64)
    psd_lin = 10.0 ** (psd_db / 10.0)
    occ_bw_mhz = float(psd["occupied_bw_95_mhz"])

    # Measure center DC gutter notch inside |f| <= 1.5 MHz vs in-band shoulders [10, min(95, 0.38*fs)] MHz
    fs_mhz = fs_hz / 1e6
    abs_f = np.abs(freqs_mhz)
    df_mhz = float(freqs_mhz[1] - freqs_mhz[0]) if freqs_mhz.size > 1 else 0.1
    if fs_mhz >= 30.0:
        center_mask = abs_f <= 1.5
        shoulder_hi = min(95.0, 0.38 * fs_mhz)
        shoulder_lo = min(10.0, shoulder_hi * 0.3)
        ref_mask = (abs_f >= shoulder_lo) & (abs_f <= shoulder_hi)
    else:
        center_mask = abs_f <= max(0.02 * fs_mhz, df_mhz * 1.5)
        ref_mask = (abs_f >= 0.08 * fs_mhz) & (abs_f <= 0.35 * fs_mhz)

    if np.any(center_mask) and np.any(ref_mask):
        ref_db = float(10.0 * np.log10(max(float(np.mean(psd_lin[ref_mask])), 1e-30)))
        # Locate the center gutter (~0.5 MHz window) within |f| <= 1.5 MHz to tolerate residual CFO
        c_indices = np.where(center_mask)[0]
        half_w = max(2, int(round(0.25 / max(df_mhz, 1e-6))))
        best_center_db = float("inf")
        for ci in c_indices:
            lo_i = max(0, int(ci) - half_w)
            hi_i = min(psd_lin.size, int(ci) + half_w + 1)
            val_db = float(10.0 * np.log10(max(float(np.mean(psd_lin[lo_i:hi_i])), 1e-30)))
            if val_db < best_center_db:
                best_center_db = val_db
        dc_notch_db = ref_db - best_center_db
    else:
        dc_notch_db = float(psd["dc_notch_db"])

    bandwidth_truncated = fs_hz < NOMINAL_FS_HZ - 1e3
    f1_match = (not bandwidth_truncated) and (215.0 <= occ_bw_mhz <= 245.0)
    f2_match = (not bandwidth_truncated) and (dc_notch_db >= 6.0)

    # --- F3: PSS lag-128 repeat structure vs wrong-lag 96 / 160 negative controls ---
    if fs_hz >= 200_000_000.0:
        v_nom = resample_to_nominal(x, fs_hz, NOMINAL_FS_HZ)
        eff_fs = NOMINAL_FS_HZ
    else:
        v_nom = x - np.mean(x)
        eff_fs = fs_hz

    c128 = _sliding_lag_corr_curve(v_nom, lag=128, win=768)
    c96 = _sliding_lag_corr_curve(v_nom, lag=96, win=768)
    c160 = _sliding_lag_corr_curve(v_nom, lag=160, win=768)

    peak_128 = float(np.max(c128))
    peak_96 = float(np.max(c96))
    peak_160 = float(np.max(c160))
    neg_ref = max(0.5 * (peak_96 + peak_160), 1e-9)
    lag128_ratio = peak_128 / neg_ref
    f3_match = (not bandwidth_truncated) and (lag128_ratio >= 2.5) and (peak_128 >= 0.25)

    # --- F4: Frame period ~ 1/750 s = 1.3333 ms (+/- 0.015 ms), including TDMA integer slot gaps ---
    peak_positions: List[int] = []
    if f3_match:
        work = c128.copy()
        thr = max(0.35, 0.60 * peak_128)
        min_dist = int(round(0.0008 * eff_fs))  # 0.8 ms suppression radius
        for _ in range(16):
            idx = int(np.argmax(work))
            if float(work[idx]) < thr:
                break
            peak_positions.append(idx)
            lo = max(0, idx - min_dist)
            hi = min(work.size, idx + min_dist + 1)
            work[lo:hi] = 0.0
        peak_positions.sort()

    intervals_ms: List[float] = []
    for a, b in zip(peak_positions[:-1], peak_positions[1:]):
        intervals_ms.append((b - a) / eff_fs * 1000.0)

    measured_period_ms: Optional[float] = None
    f4_match = False
    if intervals_ms:
        inferred_fundamentals: List[float] = []
        for dt in intervals_ms:
            k_slots = max(1, int(round(dt / EXPECTED_FRAME_PERIOD_MS)))
            if k_slots <= 12:
                fund = dt / k_slots
                if abs(fund - EXPECTED_FRAME_PERIOD_MS) <= FRAME_PERIOD_TOL_MS:
                    inferred_fundamentals.append(fund)
        if inferred_fundamentals:
            measured_period_ms = float(np.median(inferred_fundamentals))
            f4_match = True
        else:
            measured_period_ms = float(np.median(intervals_ms))

    matched_features: List[str] = []
    if f1_match:
        matched_features.append("F1_wideband_215_245_mhz")
    if f2_match:
        matched_features.append("F2_center_dc_notch_ge_6db")
    if f3_match:
        matched_features.append("F3_pss_lag128_repeat")
    if f4_match:
        matched_features.append("F4_frame_period_1333us")

    n_matched = len(matched_features)
    if n_matched >= 3 and f3_match:
        verdict = "likely_starlink_ku"
        recommended_protocol = "starlink_ku"
    elif n_matched >= 2:
        verdict = "partial_match"
        recommended_protocol = "starlink_ku"
    else:
        verdict = "not_starlink_ku"
        recommended_protocol = "generic_iq"

    return {
        "ok": True,
        "verdict": verdict,
        "recommended_protocol": recommended_protocol,
        "routing_note": "Routing suggestion only; formal frame acceptance still requires control-header CRC-8.",
        "matched_features": matched_features,
        "features": {
            "F1_bandwidth": {
                "matched": f1_match,
                "occupied_bw_95_mhz": round(occ_bw_mhz, 3),
                "expected_range_mhz": [215.0, 245.0],
                "bandwidth_truncated": bandwidth_truncated,
                "sample_rate_hz": fs_hz,
            },
            "F2_dc_notch": {
                "matched": f2_match,
                "dc_notch_db": round(dc_notch_db, 3),
                "threshold_db": 6.0,
            },
            "F3_pss_repeat": {
                "matched": f3_match,
                "lag128_peak": round(peak_128, 6),
                "lag128_vs_neg_ratio": round(lag128_ratio, 4),
                "threshold_ratio": 2.5,
            },
            "F4_frame_period": {
                "matched": f4_match,
                "measured_period_ms": round(measured_period_ms, 5) if measured_period_ms is not None else None,
                "expected_period_ms": round(EXPECTED_FRAME_PERIOD_MS, 5),
                "tolerance_ms": FRAME_PERIOD_TOL_MS,
                "detected_peaks": len(peak_positions),
                "intervals_ms": [round(dt, 5) for dt in intervals_ms],
            },
        },
        "negative_controls": {
            "lag96_peak": round(peak_96, 6),
            "lag160_peak": round(peak_160, 6),
            "neg_mean_peak": round(neg_ref, 6),
            "lag128_vs_neg_ratio": round(lag128_ratio, 4),
        },
    }


def run_starlink_signature_probe(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    cap = resolve_capture_record(capture_id=args.get("capture_id"), path=args.get("path"))
    if cap.get("input_level") == "observed_frequency_grid" or str(cap.get("path", "")).lower().endswith(".mat"):
        return {
            "ok": False,
            "error_code": "INPUT_LEVEL_MISMATCH",
            "message": "starlink_signature_probe requires raw_iq time-domain samples, not observed_frequency_grid.",
        }
    fs = float(args.get("sample_rate_hz") or cap.get("sample_rate_hz") or 250_000_000.0)
    fmt = str(args.get("format") or cap.get("format") or "ci16le")
    default_dur = 4.5 if fmt.lower() in ("csv-iq", "csv") else 10.0
    duration_ms = float(args.get("duration_ms") or default_dur)
    count = int(round((duration_ms / 1000.0) * fs))
    count = max(8192, min(count, int(round(0.015 * fs))))
    iq = _read_fast_iq_window(Path(cap["path"]), fmt=fmt, count=count)
    res = probe_starlink_signature_iq(iq, fs)
    res["capture_id"] = cap.get("id")
    res["inspected_samples"] = int(iq.size)
    return res


def register_tools(registry: Dict[str, Dict[str, Any]]) -> None:
    tool_spec = {
        "description": "对任意 raw_iq 采集执行轻量四特征 Starlink Ku 体制指纹预检（F1 215-245 MHz 带宽、F2 中心 DC 凹陷>=6 dB、F3 240 MS/s 128点滞后PSS重复 vs 96/160负对照、F4 ~1.333 ms帧周期），返回路由建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "capture_id": {"type": "string", "maxLength": 128},
                "path": {"type": "string", "maxLength": 400},
                "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
                "format": {"type": "string", "maxLength": 32},
                "duration_ms": {"type": "number", "exclusiveMinimum": 0},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_starlink_signature_probe,
    }
    registry["starlink_signature_probe"] = tool_spec
    registry["signature_probe"] = tool_spec
