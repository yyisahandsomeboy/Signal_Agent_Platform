"""Protocol-agnostic spectral estimation, STFT waterfall, and autocorrelation scan."""

import math
from typing import Any, Dict, List

import numpy as np


def _as_complex1d(z: Any) -> np.ndarray:
    arr = np.asarray(z, dtype=np.complex128).ravel()
    if arr.size == 0:
        raise ValueError("Input signal array is empty")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Input signal contains non-finite values")
    return arr


def welch_psd(z: np.ndarray, fs_hz: float, nfft: int = 512) -> Dict[str, Any]:
    """Compute Welch power spectral density, 95% occupied bandwidth, and center DC notch depth."""
    fs_hz = float(fs_hz)
    if fs_hz <= 0:
        raise ValueError(f"fs_hz must be > 0, got {fs_hz}")
    x = _as_complex1d(z)
    nfft = int(nfft)
    if nfft < 16:
        raise ValueError(f"nfft must be >= 16, got {nfft}")

    if x.size < nfft:
        padded = np.zeros(nfft, dtype=np.complex128)
        padded[: x.size] = x - np.mean(x)
        win = np.hanning(nfft)
        win_pow = float(np.sum(win ** 2)) + 1e-30
        spec = np.fft.fftshift(np.fft.fft(padded * win, nfft))
        psd_lin = (np.abs(spec) ** 2) / (win_pow * fs_hz)
        n_segments = 1
    else:
        hop = max(1, nfft // 2)
        win = np.hanning(nfft)
        win_pow = float(np.sum(win ** 2)) + 1e-30
        acc = np.zeros(nfft, dtype=np.float64)
        n_segments = 0
        for start in range(0, x.size - nfft + 1, hop):
            seg = x[start : start + nfft]
            seg = (seg - np.mean(seg)) * win
            spec = np.fft.fftshift(np.fft.fft(seg, nfft))
            acc += (np.abs(spec) ** 2) / (win_pow * fs_hz)
            n_segments += 1
        psd_lin = acc / max(1, n_segments)

    freqs_mhz = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs_hz)) / 1e6
    psd_db = 10.0 * np.log10(np.maximum(psd_lin, 1e-30))

    cdf = np.cumsum(psd_lin)
    total_pow = float(cdf[-1]) if cdf.size else 0.0
    if total_pow > 0:
        lo_idx = int(np.searchsorted(cdf, 0.025 * total_pow))
        hi_idx = min(int(np.searchsorted(cdf, 0.975 * total_pow)), nfft - 1)
        occ_bw_95_mhz = float(max(0.0, freqs_mhz[hi_idx] - freqs_mhz[lo_idx]))
    else:
        occ_bw_95_mhz = 0.0

    fs_mhz = fs_hz / 1e6
    center_half_mhz = 1.5 if fs_mhz >= 30.0 else max(fs_mhz * 0.02, float(freqs_mhz[1] - freqs_mhz[0]) * 1.5)
    abs_f = np.abs(freqs_mhz)
    center_mask = abs_f <= center_half_mhz
    ref_lo = max(center_half_mhz * 2.0, 0.05 * fs_mhz)
    ref_hi = 0.35 * fs_mhz
    ref_mask = (abs_f >= ref_lo) & (abs_f <= ref_hi)
    if np.any(center_mask) and np.any(ref_mask):
        center_mean_db = float(10.0 * np.log10(max(float(np.mean(psd_lin[center_mask])), 1e-30)))
        ref_mean_db = float(10.0 * np.log10(max(float(np.mean(psd_lin[ref_mask])), 1e-30)))
        dc_notch_db = float(ref_mean_db - center_mean_db)
    else:
        center_mean_db = float(np.median(psd_db))
        ref_mean_db = center_mean_db
        dc_notch_db = 0.0

    peak_idx = int(np.argmax(psd_db))
    noise_floor_db = float(np.percentile(psd_db, 15))

    return {
        "fs_hz": fs_hz,
        "nfft": nfft,
        "n_segments": n_segments,
        "freqs_mhz": [round(float(v), 6) for v in freqs_mhz],
        "psd_db": [round(float(v), 4) for v in psd_db],
        "occupied_bw_95_mhz": round(occ_bw_95_mhz, 4),
        "dc_notch_db": round(dc_notch_db, 4),
        "dc_center_db": round(center_mean_db, 4),
        "inband_ref_db": round(ref_mean_db, 4),
        "peak_freq_mhz": round(float(freqs_mhz[peak_idx]), 6),
        "peak_psd_db": round(float(psd_db[peak_idx]), 4),
        "noise_floor_db": round(noise_floor_db, 4),
    }


def stft_waterfall(
    z: np.ndarray,
    fs_hz: float,
    nfft: int = 256,
    hop: int = 128,
    max_rows: int = 128,
) -> Dict[str, Any]:
    """Compute Hann-windowed STFT waterfall power matrix (dB), bounded to `max_rows` time frames."""
    fs_hz = float(fs_hz)
    if fs_hz <= 0:
        raise ValueError(f"fs_hz must be > 0, got {fs_hz}")
    x = _as_complex1d(z)
    nfft = int(nfft)
    hop = max(1, int(hop))
    max_rows = max(1, int(max_rows))

    if x.size < nfft:
        starts = [0]
    else:
        all_starts = list(range(0, x.size - nfft + 1, hop))
        if len(all_starts) > max_rows:
            idxs = np.linspace(0, len(all_starts) - 1, max_rows, dtype=int)
            starts = [all_starts[int(i)] for i in idxs]
        else:
            starts = all_starts

    win = np.hanning(nfft)
    win_pow = float(np.sum(win ** 2)) + 1e-30
    freqs_mhz = np.fft.fftshift(np.fft.fftfreq(nfft, d=1.0 / fs_hz)) / 1e6
    times_ms: List[float] = []
    rows_db: List[List[float]] = []

    for st in starts:
        seg = np.zeros(nfft, dtype=np.complex128)
        chunk = x[st : st + nfft]
        seg[: chunk.size] = chunk - np.mean(chunk)
        spec = np.fft.fftshift(np.fft.fft(seg * win, nfft))
        pwr_db = 10.0 * np.log10(np.maximum((np.abs(spec) ** 2) / (win_pow * fs_hz), 1e-30))
        times_ms.append(round((st / fs_hz) * 1000.0, 6))
        rows_db.append([round(float(v), 2) for v in pwr_db])

    return {
        "fs_hz": fs_hz,
        "nfft": nfft,
        "hop": hop,
        "n_rows": len(rows_db),
        "freqs_mhz": [round(float(v), 6) for v in freqs_mhz],
        "times_ms": times_ms,
        "power_db": rows_db,
    }


def autocorr_scan(
    z: np.ndarray,
    min_lag: int = 16,
    max_lag: int = 4096,
    win_len: int = 1024,
) -> Dict[str, Any]:
    """Normalized complex autocorrelation scan across [min_lag, max_lag] via FFT cross-correlation.

    Returns lag grid, normalized magnitudes, phases (rad), and Top-K non-max-suppressed local peaks.
    """
    x = _as_complex1d(z)
    x = x - np.mean(x)
    min_lag = max(1, int(min_lag))
    max_lag = int(max_lag)
    win_len = max(16, int(win_len))

    if x.size <= min_lag + 8:
        raise ValueError(f"Signal length {x.size} too short for min_lag={min_lag}")
    eff_max_lag = min(max_lag, x.size - 16)
    if eff_max_lag < min_lag:
        raise ValueError(f"Effective max_lag ({eff_max_lag}) < min_lag ({min_lag})")
    eff_win = min(win_len, x.size - eff_max_lag)
    if eff_win < 16:
        eff_max_lag = max(min_lag, x.size - 16)
        eff_win = max(8, x.size - eff_max_lag)

    seg_len = eff_max_lag + eff_win
    seg = x[:seg_len]
    a = seg[:eff_win]
    nfft = 1 << int(math.ceil(math.log2(seg_len + eff_win)))
    corr_full = np.fft.ifft(np.fft.fft(seg, nfft) * np.conj(np.fft.fft(a, nfft)))
    lags = np.arange(min_lag, eff_max_lag + 1, dtype=np.int64)
    corr = corr_full[lags]

    pow_seg = np.abs(seg) ** 2
    csum = np.concatenate(([0.0], np.cumsum(pow_seg)))
    e_a = float(csum[eff_win])
    e_b = csum[lags + eff_win] - csum[lags]
    denom = np.sqrt(np.maximum(e_a * e_b, 1e-30))
    mags = np.abs(corr) / denom
    phases = np.angle(corr)

    work = mags.copy()
    suppress_r = max(4, min(16, (eff_max_lag - min_lag) // 20))
    top_peaks: List[Dict[str, Any]] = []
    for _ in range(8):
        if work.size == 0:
            break
        idx = int(np.argmax(work))
        val = float(work[idx])
        if val <= 0.0:
            break
        top_peaks.append({
            "lag": int(lags[idx]),
            "magnitude": round(val, 6),
            "phase_rad": round(float(phases[idx]), 6),
        })
        lo = max(0, idx - suppress_r)
        hi = min(work.size, idx + suppress_r + 1)
        work[lo:hi] = 0.0

    return {
        "min_lag": int(min_lag),
        "max_lag": int(eff_max_lag),
        "win_len": int(eff_win),
        "lags": [int(v) for v in lags],
        "magnitudes": [round(float(v), 6) for v in mags],
        "phases_rad": [round(float(v), 6) for v in phases],
        "top_peaks": top_peaks,
        "mean_magnitude": round(float(np.mean(mags)), 6),
        "median_magnitude": round(float(np.median(mags)), 6),
    }
