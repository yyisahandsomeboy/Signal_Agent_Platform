"""Pure standard-library self-contained SVG plotters for physical-layer signal diagnostics.

Zero Matplotlib, X11, or external font dependencies.
"""

from html import escape
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

PathLike = Union[str, Path]


def _ensure_parent(out_path: PathLike) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _svg_header(width: int, height: int, title: str) -> List[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
        "<style>",
        "  .bg { fill: #0f172a; }",
        "  .panel { fill: #111827; stroke: #334155; stroke-width: 1; }",
        "  .grid { stroke: #1e293b; stroke-width: 1; }",
        "  .axis { stroke: #64748b; stroke-width: 1.2; }",
        "  .title { fill: #f8fafc; font: 600 14px monospace; }",
        "  .label { fill: #cbd5e1; font: 11px monospace; }",
        "  .tick { fill: #94a3b8; font: 10px monospace; }",
        "  .badge { fill: #e2e8f0; font: 11px monospace; }",
        "</style>",
        f'<rect class="bg" x="0" y="0" width="{width}" height="{height}"/>',
        f'<text class="title" x="20" y="26">{escape(title or "Signal Plot")}</text>',
    ]


def _ticks(vmin: float, vmax: float, count: int = 5) -> List[float]:
    if not math.isfinite(vmin) or not math.isfinite(vmax):
        return [0.0, 1.0]
    if abs(vmax - vmin) < 1e-12:
        return [vmin - 1.0, vmin, vmin + 1.0]
    step = (vmax - vmin) / max(1, count - 1)
    return [vmin + i * step for i in range(count)]


def _draw_xy_axes(
    lines: List[str],
    x0: float,
    y0: float,
    pw: float,
    ph: float,
    xmin: float,
    xmax: float,
    ymin: float,
    ymax: float,
    xlabel: str,
    ylabel: str,
) -> Tuple[Any, Any]:
    lines.append(f'<rect class="panel" x="{x0:.1f}" y="{y0:.1f}" width="{pw:.1f}" height="{ph:.1f}"/>')
    span_x = max(xmax - xmin, 1e-12)
    span_y = max(ymax - ymin, 1e-12)

    def sx(v: float) -> float:
        return x0 + ((v - xmin) / span_x) * pw

    def sy(v: float) -> float:
        return y0 + ph - ((v - ymin) / span_y) * ph

    for tx in _ticks(xmin, xmax, 5):
        px = sx(tx)
        lines.append(f'<line class="grid" x1="{px:.1f}" y1="{y0:.1f}" x2="{px:.1f}" y2="{y0 + ph:.1f}"/>')
        lines.append(f'<text class="tick" x="{px:.1f}" y="{y0 + ph + 15:.1f}" text-anchor="middle">{tx:.3g}</text>')
    for ty in _ticks(ymin, ymax, 5):
        py = sy(ty)
        lines.append(f'<line class="grid" x1="{x0:.1f}" y1="{py:.1f}" x2="{x0 + pw:.1f}" y2="{py:.1f}"/>')
        lines.append(f'<text class="tick" x="{x0 - 6:.1f}" y="{py + 3:.1f}" text-anchor="end">{ty:.3g}</text>')

    lines.append(f'<line class="axis" x1="{x0:.1f}" y1="{y0 + ph:.1f}" x2="{x0 + pw:.1f}" y2="{y0 + ph:.1f}"/>')
    lines.append(f'<line class="axis" x1="{x0:.1f}" y1="{y0:.1f}" x2="{x0:.1f}" y2="{y0 + ph:.1f}"/>')
    lines.append(f'<text class="label" x="{x0 + pw / 2:.1f}" y="{y0 + ph + 34:.1f}" text-anchor="middle">{escape(xlabel)}</text>')
    lines.append(
        f'<text class="label" x="18" y="{y0 + ph / 2:.1f}" text-anchor="middle" '
        f'transform="rotate(-90 18 {y0 + ph / 2:.1f})">{escape(ylabel)}</text>'
    )
    return sx, sy


def save_psd_svg(
    out_path: PathLike,
    freqs_mhz: Sequence[float],
    psd_db: Sequence[float],
    title: str = "",
) -> str:
    """Save a self-contained PSD curve SVG with frequency (MHz) and power (dB) axes."""
    fx = np.asarray(freqs_mhz, dtype=np.float64).ravel()
    py = np.asarray(psd_db, dtype=np.float64).ravel()
    if fx.size == 0 or fx.size != py.size:
        raise ValueError("freqs_mhz and psd_db must be non-empty arrays of equal length")

    width, height = 760, 420
    x0, y0, pw, ph = 70.0, 46.0, 660.0, 310.0
    xmin, xmax = float(np.min(fx)), float(np.max(fx))
    ymin = float(np.min(py)) - 2.0
    ymax = float(np.max(py)) + 2.0

    lines = _svg_header(width, height, title or "Power Spectral Density (Welch)")
    sx, sy = _draw_xy_axes(lines, x0, y0, pw, ph, xmin, xmax, ymin, ymax, "Frequency (MHz)", "Power (dB)")

    pts = " ".join(f"{sx(float(x)):.2f},{sy(float(y)):.2f}" for x, y in zip(fx, py))
    lines.append(f'<polyline fill="none" stroke="#38bdf8" stroke-width="1.8" points="{pts}"/>')

    peak_i = int(np.argmax(py))
    badge = f"N={fx.size} | Peak={py[peak_i]:.1f} dB @ {fx[peak_i]:.2f} MHz | Floor~{float(np.percentile(py, 15)):.1f} dB"
    lines.append(f'<text class="badge" x="{x0 + pw:.1f}" y="26" text-anchor="end">{escape(badge)}</text>')
    lines.append("</svg>")

    p = _ensure_parent(out_path)
    p.write_text("\n".join(lines), encoding="utf-8")
    return str(p)


def save_constellation_svg(
    out_path: PathLike,
    z: Sequence[complex],
    max_points: int = 2000,
    title: str = "",
) -> str:
    """Save a self-contained I/Q constellation scatter plot SVG."""
    arr = np.asarray(z, dtype=np.complex128).ravel()
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        raise ValueError("Constellation input has no finite complex points")
    if arr.size > max_points:
        idxs = np.linspace(0, arr.size - 1, max_points, dtype=int)
        arr = arr[idxs]

    re = arr.real
    im = arr.imag
    lim = float(max(np.max(np.abs(re)), np.max(np.abs(im)), 1e-6)) * 1.15

    width, height = 520, 520
    x0, y0, pw, ph = 66.0, 48.0, 420.0, 410.0
    lines = _svg_header(width, height, title or "IQ Constellation")
    sx, sy = _draw_xy_axes(lines, x0, y0, pw, ph, -lim, lim, -lim, lim, "In-Phase (I)", "Quadrature (Q)")

    lines.append(f'<line stroke="#475569" stroke-dasharray="4,4" x1="{sx(0):.1f}" y1="{y0:.1f}" x2="{sx(0):.1f}" y2="{y0 + ph:.1f}"/>')
    lines.append(f'<line stroke="#475569" stroke-dasharray="4,4" x1="{x0:.1f}" y1="{sy(0):.1f}" x2="{x0 + pw:.1f}" y2="{sy(0):.1f}"/>')

    for r_v, i_v in zip(re, im):
        lines.append(f'<circle cx="{sx(float(r_v)):.2f}" cy="{sy(float(i_v)):.2f}" r="1.8" fill="#34d399" fill-opacity="0.65"/>')

    rms = float(np.sqrt(np.mean(np.abs(arr) ** 2)))
    badge = f"Pts={arr.size} | RMS={rms:.4f}"
    lines.append(f'<text class="badge" x="{x0 + pw:.1f}" y="26" text-anchor="end">{escape(badge)}</text>')
    lines.append("</svg>")

    p = _ensure_parent(out_path)
    p.write_text("\n".join(lines), encoding="utf-8")
    return str(p)


def save_series_svg(
    out_path: PathLike,
    x: Sequence[float],
    y: Sequence[float],
    markers: Optional[Sequence[Dict[str, Any]]] = None,
    title: str = "",
    xlabel: str = "Index",
    ylabel: str = "Value",
) -> str:
    """Save a 1D series plot SVG with optional vertical markers (`[{x, label, color}]`)."""
    xs = np.asarray(x, dtype=np.float64).ravel()
    ys = np.asarray(y, dtype=np.float64).ravel()
    if xs.size == 0 or xs.size != ys.size:
        raise ValueError("x and y must be non-empty arrays of equal length")

    width, height = 760, 420
    x0, y0, pw, ph = 70.0, 46.0, 660.0, 310.0
    xmin, xmax = float(np.min(xs)), float(np.max(xs))
    ymin, ymax = float(np.min(ys)), float(np.max(ys))
    pad = max((ymax - ymin) * 0.08, 1e-6)
    ymin -= pad
    ymax += pad

    lines = _svg_header(width, height, title or "Series Plot")
    sx, sy = _draw_xy_axes(lines, x0, y0, pw, ph, xmin, xmax, ymin, ymax, xlabel, ylabel)

    if xs.size > 2000:
        idxs = np.linspace(0, xs.size - 1, 2000, dtype=int)
        px_arr, py_arr = xs[idxs], ys[idxs]
    else:
        px_arr, py_arr = xs, ys
    pts = " ".join(f"{sx(float(a)):.2f},{sy(float(b)):.2f}" for a, b in zip(px_arr, py_arr))
    lines.append(f'<polyline fill="none" stroke="#f59e0b" stroke-width="1.8" points="{pts}"/>')

    if markers:
        palette = ("#ef4444", "#22c55e", "#a855f7", "#38bdf8")
        for idx, m in enumerate(markers):
            if not isinstance(m, dict) or "x" not in m:
                continue
            mx = float(m["x"])
            if mx < xmin or mx > xmax:
                continue
            color = str(m.get("color") or palette[idx % len(palette)])
            mlabel = str(m.get("label") or f"x={mx:g}")
            px = sx(mx)
            lines.append(
                f'<line stroke="{escape(color)}" stroke-width="1.4" stroke-dasharray="5,3" '
                f'x1="{px:.2f}" y1="{y0:.1f}" x2="{px:.2f}" y2="{y0 + ph:.1f}"/>'
            )
            ty = y0 + 16 + (idx % 4) * 14
            lines.append(
                f'<text fill="{escape(color)}" font-family="monospace" font-size="11" '
                f'x="{min(px + 4, x0 + pw - 110):.1f}" y="{ty:.1f}">{escape(mlabel)}</text>'
            )

    badge = f"N={xs.size} | min={float(np.min(ys)):.4g} | max={float(np.max(ys)):.4g}"
    lines.append(f'<text class="badge" x="{x0 + pw:.1f}" y="26" text-anchor="end">{escape(badge)}</text>')
    lines.append("</svg>")

    p = _ensure_parent(out_path)
    p.write_text("\n".join(lines), encoding="utf-8")
    return str(p)


def save_bit_raster_svg(
    out_path: PathLike,
    bits: Iterable[int],
    stride: int = 64,
    title: str = "",
) -> str:
    """Save a binary bit-raster image SVG folded at `stride` bits per row."""
    arr = np.asarray(list(bits), dtype=np.uint8).ravel() & np.uint8(1)
    if arr.size == 0:
        raise ValueError("bits must be non-empty")
    stride = max(1, int(stride))
    n_rows = int(math.ceil(arr.size / stride))
    cell = max(2, min(8, 640 // stride))
    pw = stride * cell
    ph = min(600, n_rows * cell)
    row_h = ph / max(1, n_rows)

    x0, y0 = 52.0, 44.0
    width = int(x0 + pw + 24)
    height = int(y0 + ph + 36)
    lines = _svg_header(width, height, title or f"Bit Raster (stride={stride})")
    lines.append(f'<rect class="panel" x="{x0:.1f}" y="{y0:.1f}" width="{pw:.1f}" height="{ph:.1f}"/>')

    ones_rects: List[str] = []
    for r in range(n_rows):
        base = r * stride
        row_bits = arr[base : min(arr.size, base + stride)]
        ry = y0 + r * row_h
        for c, val in enumerate(row_bits):
            if val:
                ones_rects.append(
                    f'<rect x="{x0 + c * cell:.1f}" y="{ry:.1f}" '
                    f'width="{max(1.0, cell - 0.5):.1f}" height="{max(1.0, row_h - 0.5):.1f}" fill="#38bdf8"/>'
                )
    lines.extend(ones_rects)
    lines.append(f'<text class="label" x="{x0 + pw / 2:.1f}" y="{y0 + ph + 22:.1f}" text-anchor="middle">Bit Column (0..{stride - 1})</text>')
    ones_pct = 100.0 * float(np.mean(arr))
    badge = f"Bits={arr.size} | Rows={n_rows} | Ones={ones_pct:.1f}%"
    lines.append(f'<text class="badge" x="{x0 + pw:.1f}" y="26" text-anchor="end">{escape(badge)}</text>')
    lines.append("</svg>")

    p = _ensure_parent(out_path)
    p.write_text("\n".join(lines), encoding="utf-8")
    return str(p)
