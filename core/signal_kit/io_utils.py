"""Protocol-agnostic IQ waveform and soft-symbol grid readers."""

from pathlib import Path
from typing import Optional, Sequence, Tuple, Union

import numpy as np

PathLike = Union[str, Path]
RangeLike = Optional[Union[slice, Tuple[int, int], Sequence[int]]]


def _to_slice(rng: RangeLike, limit: int) -> slice:
    if rng is None:
        return slice(0, limit)
    if isinstance(rng, slice):
        return rng
    if len(rng) != 2:
        raise ValueError(f"Range must be a (start, end) pair or slice, got: {rng!r}")
    start, end = int(rng[0]), int(rng[1])
    if start < 0 or end < start or end > limit:
        raise ValueError(f"Range ({start}, {end}) out of bounds [0, {limit}]")
    return slice(start, end)


def read_iq(
    path: PathLike,
    fmt: str = "ci16le",
    offset_samples: int = 0,
    count: int = 65536,
) -> np.ndarray:
    """Read complex baseband IQ samples into a 1D complex64 NumPy array.

    Supported formats: ci16le, ci16be, cf32le, cf32be, csv-iq.
    Raises ValueError on invalid format, out-of-bounds offset, or non-finite samples.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"IQ file not found: {p}")
    offset_samples = int(offset_samples)
    count = int(count)
    if offset_samples < 0:
        raise ValueError(f"offset_samples must be >= 0, got {offset_samples}")
    if count <= 0:
        raise ValueError(f"count must be > 0, got {count}")

    fmt_l = (fmt or "").strip().lower()
    if fmt_l in ("csv-iq", "csv"):
        vals = []
        seen = 0
        with p.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                parts = s.replace(";", ",").split(",") if "," in s or ";" in s else s.split()
                if len(parts) < 2:
                    continue
                try:
                    re_v = float(parts[0])
                    im_v = float(parts[1])
                except ValueError:
                    continue
                if seen < offset_samples:
                    seen += 1
                    continue
                vals.append(complex(re_v, im_v))
                seen += 1
                if len(vals) >= count:
                    break
        if not vals:
            raise ValueError(
                f"offset_samples={offset_samples} out of range for CSV IQ file {p} (valid rows={seen})"
            )
        arr = np.asarray(vals, dtype=np.complex64)
    elif fmt_l in ("ci16le", "ci16_le", "ci16be", "ci16_be"):
        endian = "<" if "le" in fmt_l else ">"
        sample_bytes = 4
        total = p.stat().st_size // sample_bytes
        if offset_samples >= total:
            raise ValueError(f"offset_samples={offset_samples} out of range (total_samples={total})")
        n = min(count, total - offset_samples)
        with p.open("rb") as fh:
            fh.seek(offset_samples * sample_bytes)
            raw = np.fromfile(fh, dtype=f"{endian}i2", count=n * 2)
        arr = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)) / np.float32(32768.0)
        arr = arr.astype(np.complex64, copy=False)
    elif fmt_l in ("cf32le", "cf32_le", "cf32be", "cf32_be"):
        endian = "<" if "le" in fmt_l else ">"
        sample_bytes = 8
        total = p.stat().st_size // sample_bytes
        if offset_samples >= total:
            raise ValueError(f"offset_samples={offset_samples} out of range (total_samples={total})")
        n = min(count, total - offset_samples)
        with p.open("rb") as fh:
            fh.seek(offset_samples * sample_bytes)
            raw = np.fromfile(fh, dtype=f"{endian}f4", count=n * 2)
        arr = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)).astype(np.complex64, copy=False)
    else:
        raise ValueError(f"Unsupported IQ format: {fmt!r}")

    if not np.all(np.isfinite(arr)):
        bad = int(np.sum(~np.isfinite(arr)))
        raise ValueError(f"IQ data contains {bad} non-finite sample(s)")
    return arr


def read_soft_frame(
    path: PathLike,
    col_range: RangeLike = None,
    bin_range: RangeLike = None,
    n_cols: int = 300,
    n_bins: int = 1004,
    frame_index: int = 0,
) -> np.ndarray:
    """Read a complex64 soft-symbol vector (1D) or time-frequency frame grid (2D).

    Supports raw interleaved `.f64le`/`.cf64le`/`.f32le`/`.cf32le`, `.npy`, and HDF5 `.mat`.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Soft frame file not found: {p}")
    suffix = p.suffix.lower()

    if suffix == ".npy":
        raw = np.load(p)
        arr = np.asarray(raw, dtype=np.complex64)
    elif suffix in (".f64le", ".cf64le", ".f64"):
        floats = np.fromfile(p, dtype="<f8")
        if floats.size % 2 != 0:
            raise ValueError(f"File {p} has odd float64 element count ({floats.size})")
        arr = (floats[0::2] + 1j * floats[1::2]).astype(np.complex64)
    elif suffix in (".f32le", ".cf32le", ".f32"):
        floats = np.fromfile(p, dtype="<f4")
        if floats.size % 2 != 0:
            raise ValueError(f"File {p} has odd float32 element count ({floats.size})")
        arr = (floats[0::2] + 1j * floats[1::2]).astype(np.complex64)
    elif suffix == ".mat":
        try:
            import h5py
        except ImportError as exc:
            raise ImportError("h5py is required to read HDF5 .mat archives") from exc
        with h5py.File(p, "r") as h5:
            ds = h5.get("yDataSoft")
            if ds is None:
                for key in h5.keys():
                    obj = h5[key]
                    if hasattr(obj, "shape") and len(obj.shape) >= 2:
                        ds = obj
                        break
            if ds is None:
                raise ValueError(f"No 2D/3D soft-symbol dataset found in {p}")
            if ds.ndim == 3:
                if frame_index < 0 or frame_index >= ds.shape[0]:
                    raise ValueError(f"frame_index={frame_index} out of bounds [0, {ds.shape[0]})")
                raw = ds[frame_index]
            elif ds.ndim == 2:
                raw = ds[:]
            else:
                raise ValueError(f"Unsupported dataset ndim={ds.ndim} in {p}")
            if raw.dtype.names and "real" in raw.dtype.names and "imag" in raw.dtype.names:
                arr = (raw["real"].astype(np.float32) + 1j * raw["imag"].astype(np.float32)).astype(np.complex64)
            else:
                arr = np.asarray(raw, dtype=np.complex64)
    else:
        raise ValueError(f"Unsupported soft-frame file extension: {suffix!r}")

    if arr.ndim == 1:
        if arr.size == n_bins:
            out = arr[_to_slice(bin_range, arr.size)]
        elif arr.size == n_cols * n_bins:
            grid = arr.reshape(n_cols, n_bins)
            out = grid[_to_slice(col_range, n_cols), _to_slice(bin_range, n_bins)]
        elif n_bins > 0 and arr.size % n_bins == 0:
            actual_cols = arr.size // n_bins
            grid = arr.reshape(actual_cols, n_bins)
            out = grid[_to_slice(col_range, actual_cols), _to_slice(bin_range, n_bins)]
        else:
            out = arr[_to_slice(bin_range, arr.size)]
    elif arr.ndim == 2:
        if arr.shape == (n_bins, n_cols) and n_cols != n_bins:
            arr = arr.T
        out = arr[_to_slice(col_range, arr.shape[0]), _to_slice(bin_range, arr.shape[1])]
    else:
        raise ValueError(f"Expected 1D or 2D soft frame array, got shape {arr.shape}")

    out = np.asarray(out, dtype=np.complex64)
    if not np.all(np.isfinite(out)):
        bad = int(np.sum(~np.isfinite(out)))
        raise ValueError(f"Soft frame contains {bad} non-finite sample(s)")
    return out
