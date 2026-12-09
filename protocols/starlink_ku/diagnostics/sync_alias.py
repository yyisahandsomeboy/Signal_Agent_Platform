"""WP2.2a: Starlink Ku synchronization peak & 1.875 MHz coarse CFO alias branch inspector (G07)."""

import math
from typing import Any, Dict, List, Optional

import numpy as np

from core.signal_kit.io_utils import read_iq
from ._common import (
    FRAME_SAMPLES_240,
    NOMINAL_FS_HZ,
    gen_pss,
    load_sss,
    resample_to_nominal,
    resolve_capture_record,
)


def inspect_sync_alias_iq(
    iq: np.ndarray,
    fs_hz: float,
    *,
    window_start_sample: int = 0,
    max_candidates: int = 8,
) -> Dict[str, Any]:
    """Run PSS 128x8 sliding coarse correlation and evaluate m in {-2,-1,0,1,2} 1.875 MHz CFO alias branches."""
    v = resample_to_nominal(iq, float(fs_hz), NOMINAL_FS_HZ)
    n = int(v.size)
    if n < 2200:
        return {
            "status": "no_accepted_frame",
            "reason": "window_too_short_for_pss_sss",
            "nominal_samples": n,
            "candidates": [],
            "noise_baseline_peak": 0.0,
        }

    pss = gen_pss()
    sss, _ = load_sss()
    ref_joint = np.concatenate((pss, sss))
    ref_joint_norm = float(np.linalg.norm(ref_joint))
    pss_norm = float(np.linalg.norm(pss))
    sss_norm = float(np.linalg.norm(sss))

    # PSS 128x8 sliding coarse score (exact detectSync.m algorithm)
    seg = pss[160:288]  # MATLAB 161:288
    n_pos = n - 1055
    nfft = 1 << int(math.ceil(math.log2(n + 128)))
    corr_full = np.fft.ifft(np.fft.fft(v, nfft) * np.fft.fft(np.conj(seg[::-1]), nfft))
    corr = np.abs(corr_full[127 : 127 + n])  # valid alignment
    summed = np.zeros(n_pos, dtype=np.float64)
    for rep in range(8):
        idx0 = 32 + rep * 128
        summed += corr[idx0 : idx0 + n_pos]

    csum = np.concatenate(([0.0], np.cumsum(np.abs(v) ** 2)))
    win_energy = np.sqrt(np.maximum(csum[1056 : 1056 + n_pos] - csum[:n_pos], 1e-30))
    coarse_score = summed / (win_energy * math.sqrt(128.0) * 8.0)

    # Background noise baseline estimate (95th percentile & max outside top peak regions)
    noise_baseline_p95 = float(np.percentile(coarse_score, 95))
    work = coarse_score.copy()
    alias_step_hz = NOMINAL_FS_HZ / 128.0  # 1,875,000 Hz
    t_joint = np.arange(2112, dtype=np.float64) / NOMINAL_FS_HZ

    candidates: List[Dict[str, Any]] = []
    accepted_count = 0
    seen_starts: List[int] = []

    for _ in range(max_candidates * 2):
        if len(candidates) >= max_candidates:
            break
        peak_idx = int(np.argmax(work))
        coarse_val = float(work[peak_idx])
        if coarse_val < 0.055:
            break
        lo = max(0, peak_idx - 1100)
        hi = min(work.size, peak_idx + 1101)
        work[lo:hi] = 0.0

        if any(abs(peak_idx - s) < 150000 for s in seen_starts):
            continue

        # Refine alignment around coarse peak over offsets (-1024..1024 step 128) and fine delta (-4..4)
        best_joint = -1.0
        best_start = peak_idx
        best_amb_cfo = 0.0
        best_branches: List[Dict[str, Any]] = []
        best_m = 0
        best_cfo = 0.0

        # Stage A: find best 128-sample repeat alignment + fine delta at m=0..±2
        for off in range(-1024, 1025, 128):
            st0 = peak_idx + off
            if st0 < 0 or st0 + 2112 > n:
                continue
            repeats = v[st0 + 32 : st0 + 32 + 1024].reshape(8, 128).T.copy()
            repeats[:, 0] = -repeats[:, 0]
            rep_prod = np.sum(repeats[:, 1:] * np.conj(repeats[:, :-1]))
            amb_cfo = float(np.angle(rep_prod) * NOMINAL_FS_HZ / (2.0 * np.pi * 128.0))

            # Quick check at delta=0 across 5 alias branches to pick promising alignment
            seg2112 = v[st0 : st0 + 2112]
            seg_norm = float(np.linalg.norm(seg2112)) + 1e-30
            for m in (-2, -1, 0, 1, 2):
                cfo = amb_cfo + m * alias_step_hz
                rot = seg2112 * np.exp(-2j * np.pi * cfo * t_joint)
                sc = float(abs(np.vdot(ref_joint, rot)) / (ref_joint_norm * seg_norm))
                if sc > best_joint:
                    best_joint = sc
                    best_start = st0
                    best_amb_cfo = amb_cfo
                    best_m = m
                    best_cfo = cfo

        # Stage B: fine time search (-4..4) around best_start and exact 5-branch scoring
        fine_best = -1.0
        fine_start = best_start
        for delta in range(-4, 5):
            st = best_start + delta
            if st < 0 or st + 2112 > n:
                continue
            seg2112 = v[st : st + 2112]
            seg_norm = float(np.linalg.norm(seg2112)) + 1e-30
            rot = seg2112 * np.exp(-2j * np.pi * best_cfo * t_joint)
            sc = float(abs(np.vdot(ref_joint, rot)) / (ref_joint_norm * seg_norm))
            if sc > fine_best:
                fine_best = sc
                fine_start = st

        # Recompute ambiguous CFO at exact fine_start and evaluate all 5 alias branches
        repeats = v[fine_start + 32 : fine_start + 32 + 1024].reshape(8, 128).T.copy()
        repeats[:, 0] = -repeats[:, 0]
        rep_prod = np.sum(repeats[:, 1:] * np.conj(repeats[:, :-1]))
        amb_cfo = float(np.angle(rep_prod) * NOMINAL_FS_HZ / (2.0 * np.pi * 128.0))

        seg2112 = v[fine_start : fine_start + 2112]
        seg_norm = float(np.linalg.norm(seg2112)) + 1e-30
        seg_pss_norm = float(np.linalg.norm(seg2112[:1056])) + 1e-30
        seg_sss_norm = float(np.linalg.norm(seg2112[1056:])) + 1e-30

        best_branches = []
        for m in (-2, -1, 0, 1, 2):
            cfo = amb_cfo + m * alias_step_hz
            rot = seg2112 * np.exp(-2j * np.pi * cfo * t_joint)
            j_sc = float(abs(np.vdot(ref_joint, rot)) / (ref_joint_norm * seg_norm))
            p_sc = float(abs(np.vdot(pss, rot[:1056])) / (pss_norm * seg_pss_norm))
            s_sc = float(abs(np.vdot(sss, rot[1056:])) / (sss_norm * seg_sss_norm))
            best_branches.append({
                "m": m,
                "cfo_hz": round(cfo, 2),
                "joint_score": round(j_sc, 6),
                "pss_score": round(p_sc, 6),
                "sss_score": round(s_sc, 6),
            })

        ranked = sorted(best_branches, key=lambda b: b["joint_score"], reverse=True)
        top1 = ranked[0]
        top2 = ranked[1] if len(ranked) > 1 else {"joint_score": 1e-9}
        ratio_12 = float(top1["joint_score"] / max(top2["joint_score"], 1e-9))

        # Fine CFO refinement around winning branch (-20 kHz .. +20 kHz)
        cfo_grid = top1["cfo_hz"] + np.linspace(-15000.0, 15000.0, 31)
        rot_mat = seg2112[None, :] * np.exp(-2j * np.pi * cfo_grid[:, None] * t_joint[None, :])
        scores_grid = np.abs(rot_mat @ np.conj(ref_joint)) / (ref_joint_norm * seg_norm)
        best_g = int(np.argmax(scores_grid))
        refined_cfo = float(cfo_grid[best_g])
        refined_joint = float(scores_grid[best_g])

        window_complete = (fine_start + FRAME_SAMPLES_240) <= n
        strong_sync = (refined_joint >= 0.25) and (ratio_12 >= 1.35)
        if not strong_sync:
            status = "rejected"
            reason = "low_joint_correlation_or_ambiguous_alias"
        elif not window_complete:
            status = "rejected"
            reason = "window_truncated_incomplete_frame"
        else:
            status = "accepted"
            reason = "complete_frame_sync_accepted"
            accepted_count += 1

        seen_starts.append(fine_start)
        start_cap = window_start_sample + int(round(fine_start * (fs_hz / NOMINAL_FS_HZ)))
        candidates.append({
            "start_sample_nominal": int(fine_start),
            "start_sample_capture": int(start_cap),
            "coarse_pss_score": round(coarse_val, 6),
            "ambiguous_cfo_hz": round(amb_cfo, 2),
            "alias_step_hz": alias_step_hz,
            "alias_branches": best_branches,
            "best_branch_m": int(top1["m"]),
            "best_branch_cfo_hz": top1["cfo_hz"],
            "refined_cfo_hz": round(refined_cfo, 2),
            "best_joint_score": round(refined_joint, 6),
            "primary_to_secondary_ratio": round(ratio_12, 4),
            "window_complete": window_complete,
            "status": status,
            "reason": reason,
        })

    # Compute noise floor peak across remaining non-peak regions
    noise_peak = float(np.max(work)) if work.size else 0.0
    overall_status = "accepted_frames_found" if accepted_count > 0 else "no_accepted_frame"
    return {
        "status": overall_status,
        "accepted_count": accepted_count,
        "candidate_count": len(candidates),
        "nominal_fs_hz": NOMINAL_FS_HZ,
        "capture_fs_hz": float(fs_hz),
        "window_start_sample": int(window_start_sample),
        "nominal_samples": n,
        "alias_step_hz": alias_step_hz,
        "noise_baseline_p95": round(noise_baseline_p95, 6),
        "noise_baseline_peak": round(noise_peak, 6),
        "candidates": candidates,
    }


def run_sync_alias_inspect(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    cap = resolve_capture_record(capture_id=args.get("capture_id"), path=args.get("path"))
    if cap.get("input_level") == "observed_frequency_grid":
        return {
            "ok": False,
            "error_code": "INPUT_LEVEL_MISMATCH",
            "message": "sync_alias_inspect requires raw_iq time-domain waveform, not observed_frequency_grid.",
        }
    fs = float(args.get("sample_rate_hz") or cap.get("sample_rate_hz") or 250_000_000.0)
    fmt = str(args.get("format") or cap.get("format") or "ci16le")
    w_start = int(args.get("window_start_sample") or 0)
    w_len = int(args.get("window_samples") or int(round(0.004 * fs)))
    iq = read_iq(cap["path"], fmt=fmt, offset_samples=w_start, count=w_len)
    res = inspect_sync_alias_iq(iq, fs, window_start_sample=w_start)
    res["capture_id"] = cap.get("id")
    res["window_samples"] = int(iq.size)
    return res
