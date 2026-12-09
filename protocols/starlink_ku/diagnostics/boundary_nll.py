"""WP2.2c (part 2): Mixed-modulation column odd/even held-out Gaussian mixture NLL boundary scan (G09b)."""

import json
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np

from core.contracts import read_artifacts, write_artifacts
from core.paths import PLATFORM_ROOT, RUNTIME_DIR, RUNS_DIR
from core.signal_kit.plot_svg import save_series_svg


def _alphabet(name: str) -> np.ndarray:
    key = name.strip().lower().replace("-", "").replace("_", "")
    if key == "bpsk":
        return np.array([-1.0, 1.0], dtype=np.complex128)
    if key in ("qpsk", "qpskdiag"):
        return np.exp(1j * (np.pi / 4.0 + np.pi / 2.0 * np.arange(4)))
    if key == "qpskaxes":
        return np.array([1.0, 1j, -1.0, -1j], dtype=np.complex128)
    if key in ("16qam", "qam16"):
        a = np.arange(-3, 4, 2, dtype=np.float64)
        xx, yy = np.meshgrid(a, a)
        c = xx.ravel() + 1j * yy.ravel()
        return c / np.sqrt(np.mean(np.abs(c) ** 2))
    if key in ("32cross", "cross32", "交叉32点"):
        a = np.arange(-5, 6, 2, dtype=np.float64)
        xx, yy = np.meshgrid(a, a)
        keep = ~((np.abs(xx) == 5) & (np.abs(yy) == 5))
        c = xx[keep] + 1j * yy[keep]
        return c / np.sqrt(np.mean(np.abs(c) ** 2))
    if key in ("64qam", "qam64"):
        a = np.arange(-7, 8, 2, dtype=np.float64)
        xx, yy = np.meshgrid(a, a)
        c = xx.ravel() + 1j * yy.ravel()
        return c / np.sqrt(np.mean(np.abs(c) ** 2))
    raise ValueError(f"Unsupported constellation: {name!r}")


def _symbol_nll(z: np.ndarray, constellation: np.ndarray, gain: float, variance: float) -> np.ndarray:
    """Exact Gaussian mixture NLL matching `slproto.symbolLikelihood.m`."""
    d = np.abs(z[:, None] - gain * constellation[None, :]) ** 2
    r = d.min(axis=1)
    D = d / variance
    m = r / variance
    return m - np.log(np.mean(np.exp(m[:, None] - D), axis=1))


def scan_column_boundary(
    z: np.ndarray,
    *,
    left_constellation: str = "16QAM",
    right_constellation: str = "32cross",
    start_r0: int = 0,
    header_r0: Optional[int] = None,
    gain: float = 1.0,
    variance: float = 0.05,
    svg_out_path: Optional[Path] = None,
    title: str = "Mixed-Modulation Boundary NLL Scan",
) -> Dict[str, Any]:
    """Split 1,004 observations into even (502 FIT) & odd (502 EVAL) r0 indices, scan change-point,
    evaluate header_r0 vs best_fit_r0 on held-out EVAL set, compute full-column BPSK negative control,
    and save an SVG curve.
    """
    z = np.asarray(z, dtype=np.complex128).ravel()
    n = int(z.size)
    if n < 16:
        raise ValueError(f"Expected >= 16 complex observations, got {n}")

    nll_left = _symbol_nll(z, _alphabet(left_constellation), float(gain), float(variance))
    nll_right = _symbol_nll(z, _alphabet(right_constellation), float(gain), float(variance))
    nll_bpsk = _symbol_nll(z, _alphabet("BPSK"), float(gain), float(variance))

    r0_vec = int(start_r0) + np.arange(n, dtype=np.int64)
    fit_mask = (r0_vec % 2) == 0
    eval_mask = ~fit_mask
    n_fit = int(np.sum(fit_mask))
    n_eval = int(np.sum(eval_mask))

    # Cumulative sums for O(N) exact scan over all candidate k in 0..n
    fit_left_cs = np.concatenate(([0.0], np.cumsum(nll_left * fit_mask)))
    fit_right_cs = np.concatenate(([0.0], np.cumsum(nll_right * fit_mask)))
    fit_total_nll = fit_left_cs + (fit_right_cs[-1] - fit_right_cs)
    fit_mean_nll = fit_total_nll / max(1, n_fit)

    eval_left_cs = np.concatenate(([0.0], np.cumsum(nll_left * eval_mask)))
    eval_right_cs = np.concatenate(([0.0], np.cumsum(nll_right * eval_mask)))
    eval_total_nll = eval_left_cs + (eval_right_cs[-1] - eval_right_cs)
    eval_mean_nll = eval_total_nll / max(1, n_eval)

    best_k = int(np.argmin(fit_total_nll))
    best_fit_r0 = int(start_r0) + best_k
    best_fit_eval_nll = float(eval_mean_nll[best_k])

    if header_r0 is None:
        hdr_k = n // 2
        eff_hdr_r0 = int(start_r0) + hdr_k
    else:
        eff_hdr_r0 = int(header_r0)
        hdr_k = max(0, min(n, eff_hdr_r0 - int(start_r0)))
    hdr_eval_nll = float(eval_mean_nll[hdr_k])
    delta_eval = hdr_eval_nll - best_fit_eval_nll

    bpsk_eval_mean_nll = float(np.mean(nll_bpsk[eval_mask]))
    bpsk_fit_mean_nll = float(np.mean(nll_bpsk[fit_mask]))

    svg_path_str: Optional[str] = None
    if svg_out_path is not None:
        x_axis = int(start_r0) + np.arange(n + 1, dtype=np.float64)
        markers = [
            {"x": eff_hdr_r0, "label": f"header_r0={eff_hdr_r0}", "color": "#ef4444"},
            {"x": best_fit_r0, "label": f"best_fit_r0={best_fit_r0}", "color": "#22c55e"},
        ]
        svg_path_str = save_series_svg(
            svg_out_path,
            x_axis,
            eval_mean_nll,
            markers=markers,
            title=title,
            xlabel="Candidate Boundary r0",
            ylabel="Held-out Eval Mean NLL",
        )

    return {
        "ok": True,
        "count": n,
        "fit_points": n_fit,
        "eval_points": n_eval,
        "start_r0": int(start_r0),
        "left_constellation": left_constellation,
        "right_constellation": right_constellation,
        "gain": float(gain),
        "variance": float(variance),
        "header_r0": eff_hdr_r0,
        "best_fit_r0": best_fit_r0,
        "offset_resources": best_fit_r0 - eff_hdr_r0,
        "header_r0_score": {
            "r0": eff_hdr_r0,
            "fit_mean_nll": round(float(fit_mean_nll[hdr_k]), 6),
            "eval_mean_nll": round(hdr_eval_nll, 6),
        },
        "best_fit_r0_score": {
            "r0": best_fit_r0,
            "fit_mean_nll": round(float(fit_mean_nll[best_k]), 6),
            "eval_mean_nll": round(best_fit_eval_nll, 6),
        },
        "delta_eval_mean_nll": round(delta_eval, 6),
        "bpsk_negative_control": {
            "fit_mean_nll": round(bpsk_fit_mean_nll, 6),
            "eval_mean_nll": round(bpsk_eval_mean_nll, 6),
            "delta_vs_best_fit": round(bpsk_eval_mean_nll - best_fit_eval_nll, 6),
        },
        "svg_path": svg_path_str,
    }


def run_boundary_nll_scan(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Run boundary NLL scan on `D-COL208` golden vector or on a specific OFDM column from `run_id`."""
    run_id = args.get("run_id")
    frame_id = str(args.get("frame_id") or "T00")
    ofdm_col = int(args.get("ofdm_column") if args.get("ofdm_column") is not None else 208)
    left_c = str(args.get("left_constellation") or "16QAM")
    right_c = str(args.get("right_constellation") or "32cross")

    soft_path_arg = args.get("soft_path")
    z: Optional[np.ndarray] = None
    start_r0 = args.get("start_r0")
    header_r0 = args.get("header_r0")
    gain = args.get("gain")
    variance = args.get("variance")

    if soft_path_arg:
        p = Path(str(soft_path_arg))
        if not p.is_absolute():
            p = PLATFORM_ROOT / p
        raw = np.fromfile(p, dtype="<f8")
        z = raw[0::2] + 1j * raw[1::2]
        meta_p = p.with_suffix(".json")
        if meta_p.is_file():
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            start_r0 = start_r0 if start_r0 is not None else meta.get("start_r0", 0)
            header_r0 = header_r0 if header_r0 is not None else meta.get("header_r0")
            gain = gain if gain is not None else meta.get("gain", 1.0)
            variance = variance if variance is not None else meta.get("variance", 0.05)
    elif run_id:
        rec_dir = RUNS_DIR / str(run_id) / "receiver"
        f_meta_path = rec_dir / "frames" / frame_id / "frontend.json"
        if f_meta_path.is_file():
            fmeta = json.loads(f_meta_path.read_text(encoding="utf-8"))
            fr = (fmeta.get("frames") or [{}])[0]
            spath = f_meta_path.parent / str(fr["soft_ref"])
        elif (rec_dir / "frontend.json").is_file():
            fmeta = json.loads((rec_dir / "frontend.json").read_text(encoding="utf-8"))
            frames = fmeta.get("frames") or []
            fr = next((f for i, f in enumerate(frames) if str(f.get("frame_id", f"T{i:02d}")) == frame_id), frames[0])
            spath = rec_dir / str(fr["soft_ref"])
        else:
            raise FileNotFoundError(f"No frontend.json found under {rec_dir}")
        stream = np.fromfile(spath, dtype="<c8").astype(np.complex128)
        # 1-based OFDM data column (1..300) or 2-based grid column (2..301): col 208 -> 0-based col_idx = 206 if start_r0=206824 (=206*1004)
        col0 = max(0, min(299, ofdm_col - 2 if ofdm_col >= 2 else ofdm_col))
        z = stream[col0 * 1004 : (col0 + 1) * 1004]
        start_r0 = start_r0 if start_r0 is not None else col0 * 1004
        gain = gain if gain is not None else float(np.sqrt(max(np.mean(np.abs(z) ** 2), 1e-6)))
        variance = variance if variance is not None else 0.05
    else:
        # Default golden regression evidence vector D-COL208
        p = PLATFORM_ROOT / "data" / "evidence" / "ut9-frame1-col208.f64le"
        meta = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
        raw = np.fromfile(p, dtype="<f8")
        z = raw[0::2] + 1j * raw[1::2]
        start_r0 = start_r0 if start_r0 is not None else meta["start_r0"]
        header_r0 = header_r0 if header_r0 is not None else meta["header_r0"]
        gain = gain if gain is not None else meta["gain"]
        variance = variance if variance is not None else meta["variance"]

    # Determine SVG output path (archive into run artifacts.json if run_id exists)
    if run_id and (RUNS_DIR / str(run_id)).is_dir():
        run_dir = RUNS_DIR / str(run_id)
        rel_svg = f"sandbox_exports/boundary_nll_{frame_id}_col{ofdm_col}.svg"
        svg_path = run_dir / rel_svg
    else:
        svg_path = RUNTIME_DIR / "diagnostics" / f"boundary_nll_{frame_id}_col{ofdm_col}.svg"
        rel_svg = None

    res = scan_column_boundary(
        z,
        left_constellation=left_c,
        right_constellation=right_c,
        start_r0=int(start_r0 or 0),
        header_r0=int(header_r0) if header_r0 is not None else None,
        gain=float(gain or 1.0),
        variance=float(variance or 0.05),
        svg_out_path=svg_path,
        title=f"Boundary NLL Scan ({frame_id} col {ofdm_col}: {left_c} -> {right_c})",
    )
    res["ofdm_column"] = ofdm_col
    res["frame_id"] = frame_id

    if rel_svg and run_id:
        run_dir = RUNS_DIR / str(run_id)
        existing = read_artifacts(run_dir)
        by_path = {str(a.get("path")): a for a in existing if isinstance(a, dict)}
        by_path[rel_svg] = {
            "id": f"boundary_nll_{frame_id}_col{ofdm_col}",
            "kind": "plot",
            "path": rel_svg,
            "label": f"混合列边界 NLL 曲线 ({frame_id} col {ofdm_col})",
            "mime": "image/svg+xml",
        }
        write_artifacts(run_dir, list(by_path.values()))
        res["artifact_rel_path"] = rel_svg
    return res
