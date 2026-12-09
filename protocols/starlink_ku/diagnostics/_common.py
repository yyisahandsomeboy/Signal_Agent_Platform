"""Shared pure-Python Starlink Ku physical-layer reference sequences, PN models, BCC/CRC-8,
and signal resampling helpers for WP2.2 frontend diagnostics.

Matches upstream MATLAB reference definitions (`genPss`, `genSss`, `genEdgePilots`, `pnReference`,
`bccDecode`, `crc8`, `coordinates`) without MATLAB startup latency. Never reads ground truth or judge files.
"""

from functools import lru_cache
from fractions import Fraction
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.io import loadmat
from scipy.signal import resample_poly

PACK_DIR = Path(__file__).resolve().parents[1]
PLATFORM_ROOT = PACK_DIR.parents[1]
for _p in (str(PLATFORM_ROOT), str(PACK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.paths import RUNS_DIR
from core.signal_kit.io_utils import read_iq
from core.storage import PlatformStore


NOMINAL_FS_HZ = 240_000_000.0
NFFT = 1024
CP_LEN = 32
SYM_LEN = NFFT + CP_LEN  # 1056
DATA_COLS = 300
TOTAL_GRID_COLS = 301  # col 0 = SSS, cols 1..300 = data OFDM symbols
FRAME_SAMPLES_240 = 302 * SYM_LEN  # PSS + SSS + 300 data symbols = 318912

# 1-based MATLAB indices from author_sequences.m / coordinates.m
FIT_ROWS_1B = (489, 491, 493, 495, 529, 531, 533, 535)
EVAL_ROWS_1B = (490, 492, 494, 496, 530, 532, 534, 536)
PILOT_ROWS_1B = tuple(range(489, 497)) + tuple(range(529, 537))

# 0-based Python row indices into 1024-point unshifted FFT output
FIT_ROWS_0B = np.array([r - 1 for r in FIT_ROWS_1B], dtype=np.int64)
EVAL_ROWS_0B = np.array([r - 1 for r in EVAL_ROWS_1B], dtype=np.int64)
PILOT_ROWS_0B = np.array([r - 1 for r in PILOT_ROWS_1B], dtype=np.int64)
FREQ_BINS = np.concatenate((np.arange(0, 512), np.arange(-512, 0))).astype(np.float64)


@lru_cache(maxsize=1)
def coordinates() -> Dict[str, np.ndarray]:
    """Exact 0-based replica of `slproto.coordinates()`."""
    active_0b = np.arange(2, 1022, dtype=np.int64)  # MATLAB 3:1022
    order = np.argsort(FREQ_BINS[active_0b], kind="stable")
    loaded_rows = active_0b[order]
    pilot_set = set(int(x) for x in PILOT_ROWS_0B)
    payload_rows = np.array([int(r) for r in loaded_rows if int(r) not in pilot_set], dtype=np.int64)
    assert loaded_rows.size == 1020 and payload_rows.size == 1004
    return {
        "bins": FREQ_BINS,
        "loaded_rows": loaded_rows,
        "pilot_rows": PILOT_ROWS_0B,
        "fit_rows": FIT_ROWS_0B,
        "eval_rows": EVAL_ROWS_0B,
        "payload_rows": payload_rows,
        "payload_bins": FREQ_BINS[payload_rows],
    }


@lru_cache(maxsize=1)
def gen_pss() -> np.ndarray:
    """Exact 1056-sample time-domain PSS at 240 MS/s matching `genPss.m`."""
    state = [0, 0, 1, 1, 0, 1, 0]
    m = 127
    lfsr = np.zeros(m, dtype=np.int32)
    for i in range(m):
        val = (state[2] + state[6]) % 2  # MATLAB 1-based [3, 7] -> 0-based [2, 6]
        state = [val] + state[:-1]
        lfsr[i] = val
    mod = np.concatenate(([0], lfsr[::-1]))
    seq = 2 * mod - 1
    seg = np.exp(-1j * np.pi / 4.0 - 1j * 0.5 * np.pi * np.cumsum(seq))
    body = np.concatenate((-seg, np.tile(seg, 7)))
    cp = body[-CP_LEN:]
    return np.concatenate((-cp, body)).astype(np.complex128)


@lru_cache(maxsize=1)
def load_sss() -> Tuple[np.ndarray, np.ndarray]:
    """Load `sssVec.mat` and return `(sss_time_1056, sss_freq_1024)` matching `genSss.m`."""
    mat_path = PLATFORM_ROOT / "upstream" / "vendor" / "author_pilots" / "reference-template" / "sssVec.mat"
    if not mat_path.is_file():
        mat_path = PLATFORM_ROOT / "vendor" / "author_pilots" / "reference-template" / "sssVec.mat"
    d = loadmat(str(mat_path))
    sss_freq = np.asarray(d["sssVecFull"], dtype=np.complex128).ravel()
    assert sss_freq.size == NFFT
    sss_body = np.sqrt(NFFT) * np.fft.ifft(sss_freq)
    sss_time = np.concatenate((sss_body[-CP_LEN:], sss_body))
    return sss_time.astype(np.complex128), sss_freq


@lru_cache(maxsize=1)
def gen_edge_pilots() -> np.ndarray:
    """Return `(1024, 301)` complex128 pilot matrix matching `author_sequences.m` (`a.pilots = e(:, 2:302)`).

    Column 0 corresponds to SSS (all zeros for edge pilots); columns 1..300 hold the 300 data-symbol pilots.
    """
    mpath = PLATFORM_ROOT / "upstream" / "vendor" / "author_pilots" / "reference-template" / "genEdgePilots.m"
    if not mpath.is_file():
        mpath = PLATFORM_ROOT / "vendor" / "author_pilots" / "reference-template" / "genEdgePilots.m"
    text = mpath.read_text(encoding="utf-8", errors="replace")
    hex_codes: Dict[int, str] = {}
    for match in re.finditer(r"hexCodes\{(\d+)\}\s*=\s*\[(.*?)\];", text, re.S):
        idx = int(match.group(1))
        chunks = re.findall(r"'([0-9A-Fa-f]+)'", match.group(2))
        hex_codes[idx] = "".join(chunks)
    if len(hex_codes) != 16:
        raise RuntimeError(f"Expected 16 edge pilot hex codes in {mpath}, got {len(hex_codes)}")

    pilots = np.zeros((NFFT, TOTAL_GRID_COLS), dtype=np.complex128)
    for k_idx, row0 in enumerate(PILOT_ROWS_0B, 1):
        hstr = hex_codes[k_idx]
        digits = np.empty(2 * len(hstr), dtype=np.int32)
        for hi, ch in enumerate(hstr):
            v = int(ch, 16)
            digits[2 * hi] = (v >> 2) & 3
            digits[2 * hi + 1] = v & 3
        # i in 2..301 maps to 0-based column (i - 1) in a.pilots (i.e. cols 1..300)
        pilots[row0, 1:301] = np.exp(1j * (np.pi / 2.0) * (digits[:300] + 0.5))
    return pilots


@lru_cache(maxsize=8)
def pn_reference(model: str = "utexas_verified_pairclock", col_shift: int = 0) -> np.ndarray:
    """Return `(1024, 301)` unit-modulus PN reference matrix matching `slproto.pnReference`."""
    c = coordinates()
    a = np.arange(1020, dtype=np.int64)[:, None]
    s = np.arange(1, 302, dtype=np.int64)[None, :]  # MATLAB 1:301

    if model == "utexas_verified_pairclock":
        state = [0] * 15
        state[1] = 1
        bits = np.zeros(32767, dtype=np.uint8)
        for j in range(32767):
            bits[j] = state[14]
            nxt = state[13] ^ state[14]
            state = [nxt] + state[:-1]
        clock = 2 * (1020 * (s - 1) + a)
        labels = 2 * bits[clock % 32767].astype(np.int32) + bits[(clock + 1) % 32767].astype(np.int32)
    elif model == "paper_v2_480MHz_capture":
        bits = np.zeros(32767, dtype=np.uint8)
        init_str = "000000100000010"
        for j, ch in enumerate(init_str):
            bits[j] = 1 if ch == "1" else 0
        for j in range(15, 32767):
            bits[j] = bits[j - 14] ^ bits[j - 15]
        d = 1020 * (s - 17) + a
        h = bits[(d + 16327) % 32767].astype(np.int32)
        l = (1 - bits[(d + 16320) % 32767]).astype(np.int32)
        labels = (2 * h + l + 1) % 4
    else:
        raise ValueError(f"Unknown PN model: {model}")

    R = np.ones((NFFT, TOTAL_GRID_COLS), dtype=np.complex128)
    R[c["loaded_rows"], :] = np.exp(1j * (np.pi / 2.0) * labels)
    if col_shift != 0:
        # Circularly shift the 300 payload columns (cols 1..300) for negative-control testing
        R[:, 1:301] = np.roll(R[:, 1:301], int(col_shift), axis=1)
    return R


# --- Control Header BCC (K=7, 1/3, oct 155/123/137) + CRC-8 (0x4D) ---

@lru_cache(maxsize=1)
def _bcc_tables() -> Tuple[np.ndarray, np.ndarray]:
    g = (109, 83, 95)
    expected = np.zeros((64, 2, 3), dtype=np.float64)
    predecessors = np.zeros((64, 2), dtype=np.int32)
    for s in range(64):
        for u in (0, 1):
            v = (s << 1) | u
            ns = v & 63
            predecessors[ns, s >> 5] = s
            for a_i in range(3):
                parity = bin(v & g[a_i]).count("1") & 1
                expected[s, u, a_i] = 1.0 - 2.0 * parity
    return expected, predecessors


def bcc_encode(inputs: np.ndarray) -> Tuple[np.ndarray, int]:
    g = (109, 83, 95)
    inp = np.asarray(inputs, dtype=np.uint8).ravel()
    coded = np.zeros(3 * inp.size, dtype=np.uint8)
    state = 0
    for n, bit in enumerate(inp):
        v = (state << 1) | int(bit & 1)
        for a_i in range(3):
            coded[3 * n + a_i] = bin(v & g[a_i]).count("1") & 1
        state = v & 63
    return coded, state


def bcc_decode(obs114: np.ndarray, polarity: int = 0) -> Dict[str, Any]:
    """Exact 64-state zero-terminated soft Viterbi decoder matching `slproto.bccDecode.m`."""
    expected, predecessors = _bcc_tables()
    obs_re = np.real(np.asarray(obs114, dtype=np.complex128).ravel())
    if obs_re.size != 114:
        raise ValueError(f"Expected 114 observations, got {obs_re.size}")
    x = (obs_re * (1.0 - 2.0 * polarity)).reshape(38, 3)

    metric = np.full(64, np.inf, dtype=np.float64)
    metric[0] = 0.0
    trace = np.zeros((64, 38), dtype=np.uint8)
    u_for_ns = np.arange(64) & 1

    for n in range(38):
        branch = np.sum((expected - x[n][None, None, :]) ** 2, axis=2)  # (64, 2)
        p0 = predecessors[:, 0]
        p1 = predecessors[:, 1]
        c0 = metric[p0] + branch[p0, u_for_ns]
        c1 = metric[p1] + branch[p1, u_for_ns]
        choose1 = c1 < c0
        metric = np.where(choose1, c1, c0)
        trace[:, n] = np.where(choose1, p1, p0).astype(np.uint8)

    state = 0
    inputs = np.zeros(38, dtype=np.uint8)
    for n in range(37, -1, -1):
        inputs[n] = state & 1
        state = int(trace[state, n])

    coded, final_state = bcc_encode(inputs)
    if polarity:
        coded = coded ^ 1
    hard_obs = (obs_re < 0).astype(np.uint8)
    hard_changes = int(np.sum(coded != hard_obs))
    return {
        "inputs": inputs,
        "word_bits": inputs[:32],
        "tail_bits": inputs[32:38],
        "zero_initial_state": state == 0,
        "zero_final_state": final_state == 0,
        "zero_tail": not bool(np.any(inputs[32:38])),
        "hard_changes": hard_changes,
        "soft_path_metric": float(metric[0]),
    }


def crc8_bits(bits: np.ndarray) -> int:
    """Control header CRC-8 (poly=0x4D, init=0xFF, MSB-first) matching `slproto.crc8.m`."""
    r = 0xFF
    for b in np.asarray(bits, dtype=np.uint8).ravel():
        fb = ((r >> 7) & 1) ^ int(b & 1)
        r = (r << 1) & 0xFF
        if fb:
            r ^= 0x4D
    return r


def decode_control_group(stream: np.ndarray, start_r0: int, count: int, polarity: int = 0) -> Dict[str, Any]:
    """Decode a Starlink control header group and verify CRC-8 + zero termination + packing."""
    end_excl = start_r0 + 114 * count
    if start_r0 < 0 or end_excl > stream.size:
        return {"accepted": False, "crc_pass": False, "hard_changes": None, "block_count": count}
    blocks = [bcc_decode(stream[start_r0 + j * 114 : start_r0 + (j + 1) * 114], polarity=polarity) for j in range(count)]
    word_bits = np.concatenate([b["word_bits"] for b in blocks])
    crc_pred = crc8_bits(word_bits[:-8])
    crc_obs = int(np.sum(word_bits[-8:].astype(np.int64) * (1 << np.arange(7, -1, -1))))
    crc_pass = crc_pred == crc_obs
    term_pass = all(b["zero_initial_state"] and b["zero_final_state"] and b["zero_tail"] for b in blocks)
    hard_changes = sum(b["hard_changes"] for b in blocks)

    # Parse packing fields (little-endian bit order matching slproto.parseFields.m)
    def _le(b_arr: np.ndarray) -> int:
        return int(np.sum(b_arr.astype(np.int64) * (1 << np.arange(b_arr.size))))

    blk_field = _le(word_bits[8:11])
    role_bit = int(word_bits[5])
    entry_cnt = _le(word_bits[12:16])
    last = 16 + 20 * entry_cnt
    packing_ok = (entry_cnt >= 1) and (last <= word_bits.size - 8) and ((last + 8 + 31) // 32 == count)
    pad_zero = (not bool(np.any(word_bits[last : word_bits.size - 8]))) if packing_ok else False
    accepted = bool(crc_pass and term_pass and blk_field == count and packing_ok and pad_zero)
    return {
        "accepted": accepted,
        "crc_pass": crc_pass,
        "termination_pass": term_pass,
        "hard_changes": hard_changes,
        "block_count": count,
        "role_bit": role_bit,
        "entry_count": entry_cnt,
        "crc_predicted": crc_pred,
        "crc_observed": crc_obs,
    }


def resample_to_nominal(iq: np.ndarray, fs_hz: float, target_fs_hz: float = NOMINAL_FS_HZ) -> np.ndarray:
    """Zero-phase rational polyphase resampling to nominal 240 MS/s stream."""
    x = np.asarray(iq, dtype=np.complex128).ravel()
    if abs(fs_hz - target_fs_hz) < 1e-3:
        return x - np.mean(x)
    ratio = Fraction(target_fs_hz / fs_hz).limit_denominator(1000)
    up, down = ratio.numerator, ratio.denominator
    y = resample_poly(x, up, down)
    return (y - np.mean(y)).astype(np.complex128)


def resolve_capture_record(
    capture_id: Optional[str] = None,
    path: Optional[str] = None,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve capture metadata from `capture_id`, `run_id`, or explicit file `path`."""
    store = PlatformStore()
    if capture_id:
        cap = store.get_capture(str(capture_id))
        if cap:
            return cap
        raise ValueError(f"Unknown capture_id: {capture_id}")
    if run_id:
        run = store.get_run(str(run_id))
        if run:
            cap = store.get_capture(run["capture_id"])
            if cap:
                return cap
        manifest_path = RUNS_DIR / str(run_id) / "manifest.json"
        if manifest_path.is_file():
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if m.get("capture"):
                return dict(m["capture"])
        raise ValueError(f"Unknown run_id or missing capture metadata: {run_id}")
    if path:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"Capture file not found: {p}")
        sfx = p.suffix.lower()
        return {
            "id": "direct-path",
            "path": str(p.resolve()),
            "input_level": "observed_frequency_grid" if sfx == ".mat" else "raw_iq",
            "format": "mat-grid" if sfx == ".mat" else ("csv-iq" if sfx == ".csv" else "ci16le"),
            "sample_rate_hz": 480_000_000.0 if sfx == ".csv" else (250_000_000.0 if sfx == ".bin" else None),
        }
    raise ValueError("One of capture_id, run_id, or path is required")
