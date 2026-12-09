"""WP2.2b: Controlled 4-way CFO/SFO ablation on locked 8 FIT odd / 8 EVAL even edge pilots (G08).

Refuses to fabricate time-domain fractional SFO resampling on `observed_frequency_grid` archives
(returning `INPUT_LEVEL_MISMATCH`).
"""

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.interpolate import CubicSpline

from core.signal_kit.io_utils import read_iq
from ._common import (
    CP_LEN,
    DATA_COLS,
    EVAL_ROWS_0B,
    EVAL_ROWS_1B,
    FIT_ROWS_0B,
    FIT_ROWS_1B,
    FRAME_SAMPLES_240,
    FREQ_BINS,
    NFFT,
    NOMINAL_FS_HZ,
    SYM_LEN,
    gen_edge_pilots,
    load_sss,
    resample_to_nominal,
    resolve_capture_record,
)
from .sync_alias import inspect_sync_alias_iq


def _extract_equalized_and_eval(
    v_nom: np.ndarray,
    frame_start: int,
    coarse_cfo_hz: float,
    delta_cfo_hz: float,
    sfo_ppm: float,
    sss_freq: np.ndarray,
    pilots: np.ndarray,
) -> Dict[str, Any]:
    """Extract 301-col OFDM grid under `(delta_cfo_hz, sfo_ppm)` using exact locked FIT/EVAL split."""
    total_len = FRAME_SAMPLES_240
    # Margin around frame for fractional SFO interpolation
    pad = 64
    seg_lo = max(0, frame_start - pad)
    seg_hi = min(v_nom.size, frame_start + total_len + pad)
    seg = v_nom[seg_lo:seg_hi]
    local_start = frame_start - seg_lo

    # Evaluate waveform on resampled time axis t_k = local_start + k * (1 + sfo_ppm * 1e-6)
    k_idx = np.arange(total_len, dtype=np.float64)
    if abs(sfo_ppm) > 1e-12:
        t_query = local_start + k_idx * (1.0 + sfo_ppm * 1e-6)
        t_query = np.clip(t_query, 0.0, float(seg.size - 1))
        t_src = np.arange(seg.size, dtype=np.float64)
        cs_re = CubicSpline(t_src, seg.real)
        cs_im = CubicSpline(t_src, seg.imag)
        frame_sig = cs_re(t_query) + 1j * cs_im(t_query)
    else:
        frame_sig = seg[local_start : local_start + total_len].astype(np.complex128, copy=True)

    # Apply total CFO compensation (coarse + delta)
    total_cfo = coarse_cfo_hz + delta_cfo_hz
    frame_sig = frame_sig * np.exp(-2j * np.pi * total_cfo * (k_idx / NOMINAL_FS_HZ))

    # Extract 301 symbols (col 0 = SSS at sym index 1, cols 1..300 = data at sym indices 2..301)
    # Use exact useful-symbol boundary after 32-sample CP (matches slrx.removeCP / slrx.estimateChannel)
    cp_offset = CP_LEN
    grid = np.zeros((NFFT, 301), dtype=np.complex128)
    for col in range(301):
        sym_base = (col + 1) * SYM_LEN + cp_offset
        sym = frame_sig[sym_base : sym_base + NFFT]
        grid[:, col] = np.fft.fft(sym, NFFT) / np.sqrt(NFFT)

    # Initial channel estimate from SSS (column 0): remove residual timing phase ramp BEFORE 11-bin smoothing!
    h_raw = np.zeros(NFFT, dtype=np.complex128)
    valid_sss = np.abs(sss_freq) > 0.5
    h_raw[valid_sss] = grid[valid_sss, 0] / sss_freq[valid_sss]
    # Estimate small timing ramp tau (samples) on active SSS bins
    ang_active = 2.0 * np.pi * FREQ_BINS[valid_sss] / NFFT
    tau_grid = np.linspace(-4.0, 4.0, 161)
    prof = np.abs(h_raw[valid_sss] @ np.exp(1j * np.outer(ang_active, tau_grid)))
    best_tau = float(tau_grid[int(np.argmax(prof))])
    ramp = np.exp(1j * 2.0 * np.pi * FREQ_BINS * best_tau / NFFT)
    h_deramped = h_raw * ramp
    # Smooth deramped response in contiguous signed-frequency order, then restore ramp
    h_shift = np.fft.fftshift(h_deramped)
    kernel = np.ones(11, dtype=np.float64) / 11.0
    h_sm = np.convolve(h_shift.real, kernel, mode="same") + 1j * np.convolve(h_shift.imag, kernel, mode="same")
    h_est = np.fft.ifftshift(h_sm) * np.conj(ramp)
    h_safe = np.where(np.abs(h_est) > 1e-6, h_est, 1.0 + 0j)
    eq_grid = grid / h_safe[:, None]

    # Measure residual phase & delay slopes STRICTLY on the 8 FIT odd rows (489,491,493,495,529,531,533,535)
    fit_ratio = eq_grid[FIT_ROWS_0B, 1:301] / pilots[FIT_ROWS_0B, 1:301]
    left_fit = np.unwrap(np.angle(np.mean(fit_ratio[:4, :], axis=0)))
    right_fit = np.unwrap(np.angle(np.mean(fit_ratio[4:, :], axis=0)))
    left_bin = float(np.mean(FREQ_BINS[FIT_ROWS_0B[:4]]))
    right_bin = float(np.mean(FREQ_BINS[FIT_ROWS_0B[4:]]))

    slope_freq_fit = (right_fit - left_fit) / (right_bin - left_bin)
    phase_col_fit = (left_fit * right_bin - right_fit * left_bin) / (right_bin - left_bin)
    delay_col_fit = -slope_freq_fit * NFFT / (2.0 * np.pi)

    cols = np.arange(DATA_COLS, dtype=np.float64)
    # Robust inlier mask (2-pass linear fit on FIT phase & delay to match refineOffsets.m)
    p_coef = np.polyfit(cols, phase_col_fit, 1)
    d_coef = np.polyfit(cols, delay_col_fit, 1)
    p_res = np.abs(phase_col_fit - np.polyval(p_coef, cols))
    d_res = np.abs(delay_col_fit - np.polyval(d_coef, cols))
    p_thr = max(0.25, 3.0 * float(np.median(p_res)))
    d_thr = max(0.15, 3.0 * float(np.median(d_res)))
    inliers = (p_res <= p_thr) & (d_res <= d_thr)
    if int(np.sum(inliers)) < 20:
        inliers = np.ones(DATA_COLS, dtype=bool)
    p_slope, p_intercept = np.polyfit(cols[inliers], phase_col_fit[inliers], 1)
    d_slope, d_intercept = np.polyfit(cols[inliers], delay_col_fit[inliers], 1)

    # Calibrate single static complex phase/delay at col=0 + scalar RMS amplitude from FIT rows ONLY
    # (NO per-column phase tracking so residual CFO/SFO drift directly reflects in held-out EVAL pilot EVM!)
    static_phase = np.exp(-1j * (p_intercept + FREQ_BINS[:, None] * (-2.0 * np.pi * d_intercept / NFFT)))
    cal_grid = eq_grid[:, 1:301] * static_phase
    fit_obs = cal_grid[FIT_ROWS_0B, :]
    rms_gain = float(np.sqrt(max(float(np.mean(np.abs(fit_obs) ** 2)), 1e-12)))
    cal_grid = cal_grid / rms_gain

    # Evaluate STRICTLY on the 8 held-out EVAL even rows (490,492,494,496,530,532,534,536)
    eval_obs = cal_grid[EVAL_ROWS_0B, :]
    eval_ref = pilots[EVAL_ROWS_0B, 1:301]
    eval_evm = float(np.sqrt(np.mean(np.abs(eval_obs - eval_ref) ** 2)))

    # Also measure residual slopes on EVAL rows for independent diagnostic readout
    eval_ratio = cal_grid[EVAL_ROWS_0B, :] / eval_ref
    left_ev = np.unwrap(np.angle(np.mean(eval_ratio[:4, :], axis=0)))
    right_ev = np.unwrap(np.angle(np.mean(eval_ratio[4:, :], axis=0)))
    l_ev_bin = float(np.mean(FREQ_BINS[EVAL_ROWS_0B[:4]]))
    r_ev_bin = float(np.mean(FREQ_BINS[EVAL_ROWS_0B[4:]]))
    ev_slope_f = (right_ev - left_ev) / (r_ev_bin - l_ev_bin)
    ev_phase = (left_ev * r_ev_bin - right_ev * l_ev_bin) / (r_ev_bin - l_ev_bin)
    ev_delay = -ev_slope_f * NFFT / (2.0 * np.pi)
    ev_p_slope = float(np.polyfit(cols[inliers], ev_phase[inliers], 1)[0])
    ev_d_slope = float(np.polyfit(cols[inliers], ev_delay[inliers], 1)[0])

    return {
        "eval_pilot_evm_linear": round(eval_evm, 6),
        "residual_phase_slope_rad_per_col": round(ev_p_slope, 6),
        "residual_delay_slope_samples_per_col": round(ev_d_slope, 6),
        "fit_phase_slope_rad_per_col": round(float(p_slope), 6),
        "fit_delay_slope_samples_per_col": round(float(d_slope), 6),
        "inlier_columns": int(np.sum(inliers)),
        "applied_delta_cfo_hz": round(float(delta_cfo_hz), 4),
        "applied_sfo_ppm": round(float(sfo_ppm), 4),
    }


def run_cfo_sfo_ablation(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Run controlled 4-way CFO/SFO ablation on a locked raw_iq frame."""
    cap = resolve_capture_record(
        capture_id=args.get("capture_id"),
        path=args.get("path"),
        run_id=args.get("run_id"),
    )
    # Mandatory G08 negative control: refuse SFO time-domain resampling on frequency-grid archives!
    if cap.get("input_level") == "observed_frequency_grid" or str(cap.get("path", "")).lower().endswith(".mat"):
        return {
            "ok": False,
            "error_code": "INPUT_LEVEL_MISMATCH",
            "input_level": cap.get("input_level"),
            "message": "INPUT_LEVEL_MISMATCH: Cannot run time-domain CFO/SFO fractional resampling ablation on observed_frequency_grid archive.",
        }

    fs = float(args.get("sample_rate_hz") or cap.get("sample_rate_hz") or 250_000_000.0)
    fmt = str(args.get("format") or cap.get("format") or "ci16le")

    # Parse frame index (e.g., "T01" or "1" or 1 -> 1; default 0)
    frame_spec = args.get("frame_id", 0)
    if isinstance(frame_spec, int):
        frame_idx = max(0, frame_spec)
    else:
        s = str(frame_spec).strip()
        digits = "".join(ch for ch in s if ch.isdigit())
        frame_idx = int(digits) if digits else 0

    # Read a generous window covering at least (frame_idx + 2) frames (~1.333 ms per frame)
    win_samples = int(round((frame_idx + 2.5) * (fs / 750.0)))
    # Bound window to avoid loading huge CSVs unnecessarily
    win_samples = max(int(round(0.004 * fs)), min(win_samples, int(round(0.030 * fs))))
    iq = read_iq(cap["path"], fmt=fmt, offset_samples=0, count=win_samples)
    v_nom = resample_to_nominal(iq, fs, NOMINAL_FS_HZ)

    # Locate accepted frames deterministically
    sync = inspect_sync_alias_iq(iq, fs, window_start_sample=0, max_candidates=max(6, frame_idx + 3))
    accepted = [c for c in sync["candidates"] if c["status"] == "accepted"]
    if not accepted:
        return {
            "ok": False,
            "error_code": "NO_ACCEPTED_FRAME",
            "message": "No complete accepted frame found in inspected window for CFO/SFO ablation.",
        }
    chosen = accepted[min(frame_idx, len(accepted) - 1)]
    frame_start = int(chosen["start_sample_nominal"])
    coarse_cfo = float(chosen["refined_cfo_hz"])

    _, sss_freq = load_sss()
    pilots = gen_edge_pilots()

    # Pass 1 baseline -> estimate residual CFO (Hz) and SFO (ppm) STRICTLY from 8 FIT odd rows
    v0 = _extract_equalized_and_eval(v_nom, frame_start, coarse_cfo, 0.0, 0.0, sss_freq, pilots)
    # Exact physical conversion matching refineOffsets.m:
    # residual_cfo_hz = (phase_slope_rad_per_col) * Fs / (2 * pi * SYM_LEN)
    # sfo_ppm = (delay_slope_samples_per_col / SYM_LEN) * 1e6
    est_delta_cfo_hz = float(v0["fit_phase_slope_rad_per_col"] * NOMINAL_FS_HZ / (2.0 * np.pi * SYM_LEN))
    est_sfo_ppm = float((v0["fit_delay_slope_samples_per_col"] / SYM_LEN) * 1e6)

    v1 = _extract_equalized_and_eval(v_nom, frame_start, coarse_cfo, est_delta_cfo_hz, 0.0, sss_freq, pilots)
    v2 = _extract_equalized_and_eval(v_nom, frame_start, coarse_cfo, 0.0, est_sfo_ppm, sss_freq, pilots)
    v3 = _extract_equalized_and_eval(v_nom, frame_start, coarse_cfo, est_delta_cfo_hz, est_sfo_ppm, sss_freq, pilots)

    variants = {
        "V0_pass1_baseline": v0,
        "V1_cfo_only": v1,
        "V2_sfo_only": v2,
        "V3_joint_cfo_sfo": v3,
    }
    best_name = min(variants, key=lambda k: variants[k]["eval_pilot_evm_linear"])

    # Detect metric conflict: slope improved relative to V0 while EVAL EVM worsened
    conflicts: List[str] = []
    for name in ("V1_cfo_only", "V2_sfo_only", "V3_joint_cfo_sfo"):
        var = variants[name]
        slope_improved = (
            abs(var["residual_phase_slope_rad_per_col"]) < abs(v0["residual_phase_slope_rad_per_col"])
            or abs(var["residual_delay_slope_samples_per_col"]) < abs(v0["residual_delay_slope_samples_per_col"])
        )
        evm_worsened = var["eval_pilot_evm_linear"] > v0["eval_pilot_evm_linear"] + 1e-4
        if slope_improved and evm_worsened:
            conflicts.append(
                f"{name}: slope improved but held-out EVAL pilot EVM worsened ({v0['eval_pilot_evm_linear']:.4f} -> {var['eval_pilot_evm_linear']:.4f})"
            )

    return {
        "ok": True,
        "capture_id": cap.get("id"),
        "frame_id": str(frame_spec),
        "locked_frame_start_nominal": frame_start,
        "coarse_cfo_hz": round(coarse_cfo, 2),
        "estimated_residual_cfo_hz": round(est_delta_cfo_hz, 4),
        "estimated_sfo_ppm": round(est_sfo_ppm, 4),
        "pilot_split": {
            "fit_rows_1based": list(FIT_ROWS_1B),
            "eval_rows_1based": list(EVAL_ROWS_1B),
        },
        "variants": variants,
        "recommended_variant": best_name,
        "metric_conflicts": conflicts,
    }
