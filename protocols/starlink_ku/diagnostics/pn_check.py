"""WP2.2c (part 1): PN polarity & wrong-shift negative-control check on a calibrated grid (G09a)."""

import json
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np

from core.paths import RUNS_DIR
from ._common import (
    EVAL_ROWS_0B,
    FIT_ROWS_0B,
    NFFT,
    coordinates,
    decode_control_group,
    gen_edge_pilots,
    pn_reference,
    resolve_capture_record,
)


def _calibrate_grid_simple(grid: np.ndarray, pilots: np.ndarray) -> np.ndarray:
    """Calibrate per-column common phase & gain from edge pilots matching `slproto.calibrateGrid`."""
    out = grid.astype(np.complex128, copy=True)
    # Use FIT rows for calibration (1..300)
    ratio = out[FIT_ROWS_0B, 1:301] / pilots[FIT_ROWS_0B, 1:301]
    mean_gain = np.mean(ratio, axis=0)
    safe = np.where(np.abs(mean_gain) > 1e-6, mean_gain, 1.0 + 0j)
    out[:, 1:301] /= safe[None, :]
    return out


def _evaluate_pn_hypothesis(raw_grid: np.ndarray, pn_mat: np.ndarray, label: str) -> Dict[str, Any]:
    """Derotate calibrated grid by `conj(pn_mat)`, test both +/-1 polarities, and decode control headers."""
    c = coordinates()
    rot = raw_grid * np.conj(pn_mat)
    # Column-major flatten of payload rows across data cols 1..300 (matches MATLAB reshape(rot(payload_rows, 2:301), [], 1))
    stream = rot[c["payload_rows"], 1:301].T.ravel()

    ctrl = stream[:228]
    real_energy = float(np.mean(ctrl.real ** 2))
    imag_energy = float(np.mean(ctrl.imag ** 2))
    total_energy = max(real_energy + imag_energy, 1e-30)
    real_ratio = real_energy / total_energy

    best_pol = 0
    best_first = None
    best_second = None
    for pol in (0, 1):
        cand_stream = stream if pol == 0 else -stream
        h1 = decode_control_group(cand_stream, 0, 2, polarity=0)
        if best_first is None or (h1["accepted"] and not best_first["accepted"]) or (
            h1["accepted"] == best_first["accepted"] and (h1["hard_changes"] or 999) < (best_first["hard_changes"] or 999)
        ):
            best_pol = pol
            best_first = h1

    crc8_passed = 1 if (best_first and best_first["accepted"]) else 0
    # Also probe second header if first accepted (check common 2..7 block sizes near end of first group if needed)
    return {
        "hypothesis": label,
        "best_polarity_sign": 1 if best_pol == 0 else -1,
        "binary_control_real_energy_ratio": round(real_ratio, 6),
        "real_to_imag_energy_ratio": round(real_energy / max(imag_energy, 1e-12), 4),
        "first_header_crc8_pass": bool(best_first and best_first["crc_pass"]),
        "first_header_accepted": bool(best_first and best_first["accepted"]),
        "bcc_hard_bit_diffs": best_first["hard_changes"] if best_first else None,
        "crc8_passed_headers": crc8_passed,
    }


def run_pn_polarity_check(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Compare default PN (`utexas_verified_pairclock`), alternative PN (`paper_v2_480MHz_capture`),
    and 1-column circularly shifted negative control (`wrong_pn_shift_1col`) on the same calibrated grid.
    """
    run_id = args.get("run_id")
    frame_id = str(args.get("frame_id") or "T00")
    raw_grid: Optional[np.ndarray] = None
    source_desc = ""

    # Path 1: load from run_id soft grid (recover un-derotated grid using recorded pn_model)
    if run_id:
        rec_dir = RUNS_DIR / str(run_id) / "receiver"
        c = coordinates()
        # Check archive per-frame or time-domain frontend.json
        f_meta_path = rec_dir / "frames" / frame_id / "frontend.json"
        if f_meta_path.is_file():
            fmeta = json.loads(f_meta_path.read_text(encoding="utf-8"))
            fr = (fmeta.get("frames") or [{}])[0]
            soft_path = f_meta_path.parent / str(fr["soft_ref"])
            recorded_pn = str(fr.get("pn_model") or "utexas_verified_pairclock")
            recorded_pol = int(fr.get("polarity") or 1)
        elif (rec_dir / "frontend.json").is_file():
            fmeta = json.loads((rec_dir / "frontend.json").read_text(encoding="utf-8"))
            frames = fmeta.get("frames") or []
            fr = next((f for i, f in enumerate(frames) if str(f.get("frame_id", f"T{i:02d}")) == frame_id), frames[0] if frames else None)
            if not fr:
                raise ValueError(f"Frame {frame_id} not found in run {run_id}")
            soft_path = rec_dir / str(fr["soft_ref"])
            recorded_pn = str(fr.get("pn_model") or "utexas_verified_pairclock")
            recorded_pol = int(fr.get("polarity") or 1)
        else:
            raise FileNotFoundError(f"No frontend.json found under {rec_dir}")

        z = np.fromfile(soft_path, dtype="<c8").astype(np.complex128)
        # Re-insert payload stream into (1024, 301) grid and undo recorded PN to obtain neutral calibrated grid
        grid = np.zeros((NFFT, 301), dtype=np.complex128)
        grid[c["payload_rows"], 1:301] = (z.reshape(300, 1004).T) * recorded_pol
        raw_grid = grid * pn_reference(recorded_pn, col_shift=0)
        source_desc = f"run:{run_id}:{frame_id}"

    # Path 2: directly load a frame from D-UT1009 `.mat` archive via capture_id or path
    if raw_grid is None:
        cap = resolve_capture_record(capture_id=args.get("capture_id"), path=args.get("path"))
        if str(cap["path"]).lower().endswith(".mat"):
            import h5py
            digits = "".join(ch for ch in frame_id if ch.isdigit())
            f_idx = int(digits) if digits else 0
            with h5py.File(cap["path"], "r") as h5:
                raw = h5["yDataSoft"][f_idx]
            if raw.dtype.names and "real" in raw.dtype.names:
                g = raw["real"].astype(np.float64) + 1j * raw["imag"].astype(np.float64)
            else:
                g = np.asarray(raw, dtype=np.complex128)
            if g.shape == (301, 1024):
                g = g.T
            raw_grid = _calibrate_grid_simple(g, gen_edge_pilots())
            source_desc = f"mat:{Path(cap['path']).name}:frame{f_idx}"
        else:
            raise ValueError("pn_polarity_check requires either a completed run_id or an observed_frequency_grid (.mat) capture")

    hypotheses = [
        _evaluate_pn_hypothesis(raw_grid, pn_reference("utexas_verified_pairclock", col_shift=0), "utexas_verified_pairclock"),
        _evaluate_pn_hypothesis(raw_grid, pn_reference("paper_v2_480MHz_capture", col_shift=0), "paper_v2_480MHz_capture"),
        _evaluate_pn_hypothesis(raw_grid, pn_reference("utexas_verified_pairclock", col_shift=1), "wrong_pn_shift_1col_negative_control"),
    ]

    best = max(hypotheses, key=lambda h: (h["crc8_passed_headers"], h["binary_control_real_energy_ratio"]))
    return {
        "ok": True,
        "source": source_desc,
        "frame_id": frame_id,
        "hypotheses": hypotheses,
        "selected_model": best["hypothesis"] if best["crc8_passed_headers"] > 0 else None,
        "negative_control_crc8_passed": hypotheses[2]["crc8_passed_headers"],
    }
