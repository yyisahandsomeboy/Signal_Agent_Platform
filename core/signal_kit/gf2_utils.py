"""Protocol-agnostic GF(2) linear algebra, sparse parity syndrome, LFSR, and bitwise CRC."""

from typing import Iterable, Sequence, Union

import numpy as np


def gf2_rank(bit_matrix: Union[np.ndarray, Sequence[Sequence[int]]]) -> int:
    """Compute rank over GF(2) using uint64 word-packed Gaussian elimination."""
    mat = np.asarray(bit_matrix, dtype=np.uint8)
    if mat.ndim != 2:
        raise ValueError(f"bit_matrix must be 2D, got ndim={mat.ndim}")
    n_rows, n_cols = mat.shape
    if n_rows == 0 or n_cols == 0:
        return 0

    bits = (mat & np.uint8(1)).astype(np.uint64, copy=False)
    n_words = (n_cols + 63) // 64
    packed = np.zeros((n_rows, n_words), dtype=np.uint64)
    for w in range(n_words):
        c0 = w * 64
        c1 = min(n_cols, c0 + 64)
        shifts = np.arange(c1 - c0, dtype=np.uint64)
        packed[:, w] = np.bitwise_or.reduce(bits[:, c0:c1] << shifts, axis=1)

    rank = 0
    for col in range(n_cols):
        w = col >> 6
        mask = np.uint64(1) << np.uint64(col & 63)
        pivot = -1
        for r in range(rank, n_rows):
            if packed[r, w] & mask:
                pivot = r
                break
        if pivot == -1:
            continue
        if pivot != rank:
            tmp = packed[rank].copy()
            packed[rank] = packed[pivot]
            packed[pivot] = tmp
        pivot_row = packed[rank]
        if rank + 1 < n_rows:
            below = packed[rank + 1 :]
            hits = (below[:, w] & mask) != 0
            if np.any(hits):
                below[hits] ^= pivot_row
        rank += 1
        if rank == n_rows:
            break
    return int(rank)


def syndrome_weight(
    h_rows: Union[Sequence[Sequence[int]], np.ndarray],
    bits: Union[Sequence[int], np.ndarray],
) -> int:
    """Count unsatisfied GF(2) parity-check equations for sparse row index lists or dense H matrix."""
    b = np.asarray(bits, dtype=np.uint8).ravel() & np.uint8(1)
    if isinstance(h_rows, np.ndarray) and h_rows.ndim == 2:
        if h_rows.shape[1] != b.size:
            raise ValueError(f"Dense H columns ({h_rows.shape[1]}) != bits length ({b.size})")
        syn = (h_rows.astype(np.uint8) @ b.astype(np.uint32)) & 1
        return int(np.sum(syn))

    weight = 0
    n_bits = b.size
    for row in h_rows:
        idx = np.asarray(row, dtype=np.int64)
        if idx.size == 0:
            continue
        if np.any(idx < 0) or np.any(idx >= n_bits):
            raise ValueError("Parity-check column index out of bounds")
        if int(np.bitwise_xor.reduce(b[idx])) != 0:
            weight += 1
    return weight


def lfsr_sequence(
    seed_bits: Sequence[int],
    taps: Sequence[int],
    length: int,
) -> np.ndarray:
    """Generate a binary LFSR sequence `s[0..length-1]` with 1-based delay taps.

    For `n < len(seed_bits)`: `s[n] = seed_bits[n] & 1`.
    For `n >= len(seed_bits)`: `s[n] = XOR_{d in taps} s[n - d]`.
    """
    seed = [int(v) & 1 for v in seed_bits]
    order = len(seed)
    length = int(length)
    if order == 0:
        raise ValueError("seed_bits must be non-empty")
    if length < 0:
        raise ValueError(f"length must be >= 0, got {length}")
    tap_list = [int(t) for t in taps]
    if not tap_list or any(t < 1 or t > order for t in tap_list):
        raise ValueError(f"taps must be integers in [1, {order}], got {taps!r}")

    out = np.zeros(length, dtype=np.uint8)
    init_n = min(order, length)
    if init_n:
        out[:init_n] = seed[:init_n]
    for n in range(order, length):
        acc = 0
        for d in tap_list:
            acc ^= int(out[n - d])
        out[n] = acc
    return out


def crc_bitwise(
    bits: Iterable[int],
    width: int,
    poly: int,
    init: int,
    xor_out: int = 0,
) -> int:
    """Compute arbitrary-width MSB-first (non-reflected) bitwise CRC."""
    width = int(width)
    if width <= 0:
        raise ValueError(f"CRC width must be > 0, got {width}")
    mask = (1 << width) - 1
    poly_masked = int(poly) & mask
    reg = int(init) & mask
    shift = width - 1

    for b in bits:
        bit = int(b) & 1
        fb = ((reg >> shift) & 1) ^ bit
        reg = (reg << 1) & mask
        if fb:
            reg ^= poly_masked
    return (reg ^ int(xor_out)) & mask
