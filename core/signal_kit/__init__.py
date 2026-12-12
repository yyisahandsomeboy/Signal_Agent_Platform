"""Protocol-agnostic physical-layer signal processing toolkit for sandbox & platform use.

Pure Python + NumPy standard library with zero protocol-specific identifiers and zero GUI dependencies.
Mounted read-only inside bwrap sandboxes at `/opt/signal_kit` (`import signal_kit as sk`).
"""

from . import gf2_utils, io_utils, plot_svg, spectral
from .energy import iter_iq_blocks, scan_energy
from .gf2_utils import crc_bitwise, gf2_rank, lfsr_sequence, syndrome_weight
from .io_utils import read_iq, read_soft_frame
from .plot_svg import (
    save_bit_raster_svg,
    save_constellation_svg,
    save_psd_svg,
    save_series_svg,
)
from .spectral import autocorr_scan, stft_waterfall, welch_psd

__all__ = [
    "io_utils",
    "spectral",
    "gf2_utils",
    "plot_svg",
    "read_iq",
    "iter_iq_blocks",
    "scan_energy",
    "read_soft_frame",
    "welch_psd",
    "stft_waterfall",
    "autocorr_scan",
    "gf2_rank",
    "syndrome_weight",
    "lfsr_sequence",
    "crc_bitwise",
    "save_psd_svg",
    "save_constellation_svg",
    "save_series_svg",
    "save_bit_raster_svg",
]
