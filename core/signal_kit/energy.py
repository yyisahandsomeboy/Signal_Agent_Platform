"""Streaming full-capture energy survey with bounded memory and original sample coordinates."""

from pathlib import Path
from typing import Iterator

import numpy as np

from .io_utils import read_iq


def iter_iq_blocks(path: Path, fmt: str, block_samples: int = 65536) -> Iterator[np.ndarray]:
    """Read aligned IQ blocks. Only the final block may be short."""
    path = Path(path)
    fmt = fmt.lower().replace("_", "")
    if block_samples < 1:
        raise ValueError("block_samples must be positive")
    if fmt == "csv-iq":
        values = []
        with path.open(encoding="utf-8-sig") as stream:
            first_row = True
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                parts = line.strip().replace(";", ",").split(",")
                if len(parts) == 1:
                    parts = line.split()
                try:
                    value = complex(float(parts[0]), float(parts[1]))
                except (ValueError, IndexError):
                    header = tuple(s.strip().lower() for s in parts[:2])
                    if first_row and header in (("i", "q"), ("real", "imag"), ("i_data", "q_data")):
                        first_row = False
                        continue
                    raise ValueError(f"Invalid IQ row at CSV line {line_no}") from None
                first_row = False
                values.append(value)
                if len(values) == block_samples:
                    yield np.asarray(values, dtype=np.complex64)
                    values.clear()
        if values:
            yield np.asarray(values, dtype=np.complex64)
        return

    width = {"ci16le": 4, "ci16be": 4, "cf32le": 8, "cf32be": 8}.get(fmt)
    if not width:
        raise ValueError(f"Unsupported IQ format: {fmt!r}")
    count, trailing = divmod(path.stat().st_size, width)
    if trailing:
        raise ValueError("Partial complex sample at end of IQ file")
    for start in range(0, count, block_samples):
        yield read_iq(path, fmt, start, min(block_samples, count - start))


def _powers(path: Path, fmt: str, width: int):
    for z in iter_iq_blocks(path, fmt):
        if not np.isfinite(z).all():
            raise ValueError("Non-finite IQ sample")
        power = z.real.astype(np.float64) ** 2 + z.imag.astype(np.float64) ** 2
        starts = np.arange(0, power.size, width)
        means = np.add.reduceat(power, starts) / np.minimum(width, power.size - starts)
        yield z, power, means


def scan_energy(path: Path, fmt: str, *, threshold_db: float = 6.0) -> dict:
    """Find contiguous elevated-power bins. Bounds refer to input samples, end exclusive.

    The first pass measures global RMS and estimates a low background percentile
    in a fixed log-power histogram. A second pass applies one threshold across
    all chunks. Only the first 256 regions and the strongest region are retained.
    """
    if not np.isfinite(threshold_db) or not 0 < threshold_db <= 120:
        raise ValueError("threshold_db must be finite and in (0, 120]")
    width = 128
    # 0.25 dB bins spanning the squared range of finite complex64 values.
    edges = np.arange(-960, 810.25, 0.25)
    histogram = np.zeros(edges.size + 1, dtype=np.int64)
    total = clipped = 0
    energy = peak = 0.0
    for z, power, means in _powers(path, fmt, width):
        total += z.size
        clipped += int(np.count_nonzero((np.abs(z.real) >= .995) | (np.abs(z.imag) >= .995)))
        energy += float(power.sum())
        peak = max(peak, float(means.max()))
        with np.errstate(divide="ignore"):
            codes = np.searchsorted(edges, 10 * np.log10(means), side="right")
        histogram += np.bincount(codes, minlength=len(histogram))
    if not total:
        raise ValueError("No IQ samples found")
    quantile = int(np.searchsorted(histogram.cumsum(), 0.1 * histogram.sum()))
    baseline = 0.0 if quantile == 0 else 10 ** (edges[quantile - 1] / 10)
    threshold = max(baseline * 10 ** (threshold_db / 10), peak * 1e-10)

    regions = []
    count = offset = 0
    strongest = None
    best_power = 0.0
    pending = None
    pending_power = 0.0

    def finish():
        nonlocal count, strongest, best_power, pending, pending_power
        if pending is None:
            return
        count += 1
        if len(regions) < 256:
            regions.append(pending)
        if pending_power > best_power:
            strongest, best_power = pending, pending_power
        pending, pending_power = None, 0.0

    for _, power, means in _powers(path, fmt, width):
        active = means > threshold
        if not active[0]:
            finish()
        transitions = np.diff(active.astype(np.int8), prepend=0, append=0)
        for lo, hi in zip(np.flatnonzero(transitions == 1), np.flatnonzero(transitions == -1)):
            left = int(lo) * width
            right = min(int(hi) * width, power.size)
            # Trim edge bins without splitting a noisy burst at every low-power sample.
            first = left + int(np.argmax(power[left:left + width] > threshold))
            end = right - int(np.argmax(power[(int(hi) - 1) * width:right][::-1] > threshold))
            if pending is None:
                pending = [offset + first, offset + end]
            else:
                pending[1] = offset + end
            pending_power = max(pending_power, float(means[lo:hi].max()))
            if hi < active.size:
                finish()
        offset += power.size
    finish()
    if offset != total:
        raise ValueError("Input length changed during survey")
    return {
        "total_samples": total,
        "scanned_samples": offset,
        "coverage_fraction": offset / total,
        "rms": float(np.sqrt(energy / total)),
        "clipping_ratio": clipped / total,
        "region_count": count,
        "regions": regions,
        "regions_truncated": count > len(regions),
        "strongest_region": strongest,
        "coordinate_unit": "complex_sample_zero_based_half_open",
        "resolution_samples": width,
        "threshold_db_above_p10": threshold_db,
        "threshold_power": threshold,
        "baseline_power": baseline,
    }
