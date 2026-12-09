"""Starlink Ku L4 -> L5 MAC Layer: per-codeword 0x01FB descrambling, 0x1F21C5 CRC-24,
Type-A / Type-B descriptor length closure, codeword gap mask propagation, and mac_summary.json.

Preserves pre-descramble `info_ref` (msb0) 100% untouched. Never reads any ground truth or judge files.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

PACK_DIR = Path(__file__).resolve().parents[1]
PLATFORM_ROOT = PACK_DIR.parents[1]
for _p in (str(PLATFORM_ROOT), str(PACK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.contracts import atomic_write_json
from core.signal_kit.gf2_utils import crc_bitwise, lfsr_sequence


SCRAMBLER_SEED = 0x01FB
SCRAMBLER_TAPS = (14, 15)
CRC24_WIDTH = 24
CRC24_POLY = 0x1F21C5
CRC24_INIT = 0xFFFFFF
CRC24_XOR_OUT = 0x000000

REVERSE_BYTE = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))
TYPE_A_ENTRY_5B = b"\x01\xF0\x0F"
TYPE_A_ENTRY_6B = b"\x10\x00\xFF\x60"
TYPE_B_SHORT_PREFIX = b"\x08\x00\x88\x07\xFF"
KNOWN_RECORD_PREFIXES = frozenset((0x80, 0x90, 0xB8))

# Precomputed byte-wise MSB-first CRC-24 lookup table matching crc_bitwise(width=24, poly=0x1F21C5)
def _build_crc24_table() -> Tuple[int, ...]:
    table = []
    for byte_val in range(256):
        reg = byte_val << 16
        for _ in range(8):
            if reg & 0x800000:
                reg = ((reg << 1) ^ CRC24_POLY) & 0xFFFFFF
            else:
                reg = (reg << 1) & 0xFFFFFF
        table.append(reg)
    return tuple(table)


_CRC24_TABLE = _build_crc24_table()
_SCRAMBLER_CACHE: Dict[Tuple[int, int, bool], np.ndarray] = {}


def crc24_bits(bits: Sequence[int]) -> int:
    """Bitwise MSB-first MAC CRC-24 (poly=0x1F21C5, init=0xFFFFFF, xor_out=0)."""
    return crc_bitwise(bits, width=CRC24_WIDTH, poly=CRC24_POLY, init=CRC24_INIT, xor_out=CRC24_XOR_OUT)


def crc24_bytes(data: bytes) -> int:
    """Fast byte-wise MSB-first MAC CRC-24 mathematically identical to `crc24_bits`.

    Standard self-test vector: `crc24_bytes(b"123456789") == 0x95B528`.
    """
    reg = CRC24_INIT
    tbl = _CRC24_TABLE
    for b in data:
        idx = ((reg >> 16) ^ b) & 0xFF
        reg = ((reg << 8) & 0xFFFFFF) ^ tbl[idx]
    return (reg ^ CRC24_XOR_OUT) & 0xFFFFFF


def scrambler_mask(length_bits: int, *, seed: int = SCRAMBLER_SEED, reverse_byte_mask: bool = True) -> np.ndarray:
    """Generate per-codeword 15-stage additive scrambler bit mask (reset at bit 0)."""
    length_bits = int(length_bits)
    if length_bits < 0 or length_bits % 8 != 0:
        raise ValueError(f"Codeword system bit length must be a non-negative multiple of 8, got {length_bits}")
    key = (length_bits, int(seed) & 0x7FFF, bool(reverse_byte_mask))
    cached = _SCRAMBLER_CACHE.get(key)
    if cached is not None:
        return cached
    seed_bits = [(int(seed) >> (14 - i)) & 1 for i in range(15)]
    serial = lfsr_sequence(seed_bits, SCRAMBLER_TAPS, max(length_bits, 15))[:length_bits]
    mask = serial.reshape(-1, 8)[:, ::-1].ravel().copy() if reverse_byte_mask else serial.copy()
    _SCRAMBLER_CACHE[key] = mask
    return mask


def descramble_codeword(
    info_bits: Sequence[int],
    *,
    seed: int = SCRAMBLER_SEED,
    reverse_byte_mask: bool = True,
) -> Tuple[np.ndarray, bytes]:
    """Descramble one LDPC codeword's system bits `u[0..K-1]` and pack into protocol bytes (LSB-first per byte).

    Returns `(descrambled_bits_uint8, protocol_bytes)`.
    """
    u = (np.asarray(info_bits, dtype=np.uint8).ravel() & np.uint8(1))
    k = int(u.size)
    if k == 0 or k % 8 != 0:
        raise ValueError(f"System bit count must be a positive multiple of 8, got {k}")
    m = scrambler_mask(k, seed=seed, reverse_byte_mask=reverse_byte_mask)
    d = np.bitwise_xor(u, m)
    proto_bytes = np.packbits(d.reshape(-1, 8), axis=1, bitorder="little").ravel().tobytes()
    return d, proto_bytes


def check_mac_header(data: bytes, *, block_group: Optional[str] = None) -> Dict[str, Any]:
    """Identify a Starlink MAC header at byte 0 of a verified contiguous allocation prefix and verify CRC-24."""
    if len(data) < 8:
        return {
            "is_candidate": False,
            "header_type": "unknown",
            "header_bytes": None,
            "covered_bytes": None,
            "crc_pass": False,
            "reason": "prefix_shorter_than_8_bytes",
        }
    n = int.from_bytes(data[:2], "little")
    header_type: Optional[str] = None
    if data[2:5] == TYPE_A_ENTRY_5B and (block_group in (None, "first")):
        header_type = "type_a"
    elif data[:5] == TYPE_B_SHORT_PREFIX and (block_group in (None, "second")):
        header_type = "type_b_short"
    elif data[2] == 0x07 and (block_group in (None, "second")):
        header_type = "type_b"

    if header_type is None:
        return {
            "is_candidate": False,
            "header_type": "unknown",
            "header_bytes": n,
            "covered_bytes": None,
            "crc_pass": False,
            "reason": "unrecognized_header_prefix",
        }
    if not (8 <= n <= 512) or n > len(data):
        return {
            "is_candidate": False,
            "header_type": header_type,
            "header_bytes": n,
            "covered_bytes": None,
            "crc_pass": False,
            "reason": "header_length_out_of_bounds",
        }

    # Wire bit order: reverse bits within each protocol byte so MSB-first feeding matches received order d[0..8N-1]
    wire = data[:n].translate(REVERSE_BYTE)
    computed = crc24_bytes(wire[:-3])
    received = int.from_bytes(wire[-3:], "big")
    passed = computed == received
    return {
        "is_candidate": True,
        "header_type": header_type,
        "header_bytes": n,
        "covered_bytes": n - 3,
        "crc_pass": passed,
        "computed_crc": f"{computed:06X}",
        "received_crc": f"{received:06X}",
        "reason": "crc24_passed" if passed else "crc24_mismatch",
    }


def parse_type_a_descriptors(
    data: bytes,
    header_bytes: int,
    total_alloc_bytes: int,
    gap_mask: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Parse Type-A (first-group, e.g. MCS 5) single-allocation MAC descriptors and verify length + zero padding."""
    end = header_bytes - 3
    pos = 2
    record_lengths: List[int] = []
    entries: List[Dict[str, Any]] = []
    padding_bytes: Optional[int] = None
    padding_form: Optional[str] = None

    while pos < end:
        if pos + 5 <= end and data[pos : pos + 3] == TYPE_A_ENTRY_5B:
            raw_val = int.from_bytes(data[pos + 3 : pos + 5], "little")
            rec_len = raw_val >> 4
            record_lengths.append(rec_len)
            entries.append({"kind": "01F00F_5B", "offset": pos, "length": rec_len, "low_nibble": raw_val & 0xF})
            pos += 5
        elif pos + 6 <= end and data[pos : pos + 4] == TYPE_A_ENTRY_6B:
            rec_len = int.from_bytes(data[pos + 4 : pos + 6], "little")
            record_lengths.append(rec_len)
            entries.append({"kind": "1000FF60_6B", "offset": pos, "length": rec_len})
            pos += 6
        elif (
            pos + 3 <= end
            and data[pos] == 0x80
            and (data[pos + 2] & 0xF0) == 0xF0
            and all(b == 0xFF for b in data[pos + 3 : end])
        ):
            padding_bytes = data[pos + 1] + ((data[pos + 2] & 0x0F) << 8)
            padding_form = "80_xx_F0"
            pos = end
            break
        elif pos + 2 <= end and (data[pos] & 0x0F) == 0x08 and all(b == 0xFF for b in data[pos + 2 : end]):
            padding_bytes = int.from_bytes(data[pos : pos + 2], "little") >> 4
            padding_form = "low_nibble_8"
            pos = end
            break
        elif all(b == 0xFF for b in data[pos:end]):
            padding_bytes = 0
            padding_form = "ff_only"
            pos = end
            break
        else:
            return {
                "valid_table": False,
                "length_closed": False,
                "reason": f"unrecognized_descriptor_at_{pos}",
                "record_lengths": record_lengths,
                "records": [],
                "padding_bytes": None,
            }

    if padding_bytes is None:
        padding_bytes = 0
        padding_form = "implicit_zero"

    total_sum = header_bytes + sum(record_lengths) + padding_bytes
    length_closed = total_sum == total_alloc_bytes
    gmask = gap_mask if gap_mask is not None else np.zeros(total_alloc_bytes, dtype=bool)

    records: List[Dict[str, Any]] = []
    cursor = header_bytes
    for ridx, rlen in enumerate(record_lengths):
        r_start = cursor
        r_end = cursor + rlen
        in_bounds = r_end <= total_alloc_bytes
        has_gap = (not in_bounds) or bool(gmask[r_start:r_end].any())
        records.append({
            "index": ridx,
            "start": r_start,
            "end": r_end,
            "length": rlen,
            "has_gap": has_gap,
        })
        cursor = r_end

    pad_start = cursor
    pad_end = cursor + padding_bytes
    pad_in_bounds = pad_end <= total_alloc_bytes
    pad_has_gap = (not pad_in_bounds) or (padding_bytes > 0 and bool(gmask[pad_start:pad_end].any()))
    if padding_bytes == 0:
        pad_all_zero: Optional[bool] = True
    elif pad_has_gap:
        pad_all_zero = None  # Cannot verify padding across a codeword gap
    else:
        pad_all_zero = all(b == 0 for b in data[pad_start:pad_end])

    return {
        "valid_table": True,
        "length_closed": length_closed,
        "header_bytes": header_bytes,
        "sum_record_bytes": sum(record_lengths),
        "padding_bytes": padding_bytes,
        "padding_form": padding_form,
        "padding_start": pad_start,
        "padding_has_gap": pad_has_gap,
        "padding_all_zero": pad_all_zero,
        "total_alloc_bytes": total_alloc_bytes,
        "entries": entries,
        "record_lengths": record_lengths,
        "records": records,
    }


def parse_type_b_descriptors(data: bytes, header_bytes: int) -> Dict[str, Any]:
    """Parse Type-B (`0x07` cross-allocation) MAC descriptor table."""
    end = header_bytes - 3
    pos = 5
    record_entries: List[Dict[str, Any]] = []
    short_entries: List[int] = []
    padding_per_alloc: List[int] = []

    while pos + 2 <= end:
        val = int.from_bytes(data[pos : pos + 2], "little")
        tag = val & 0x0F
        if tag == 3 and pos + 5 <= end:
            size_raw = int.from_bytes(data[pos + 2 : pos + 5], "little")
            if size_raw == 0 or (size_raw & 0x0F) != 0:
                return {"valid_table": False, "reason": f"invalid_tag3_size_at_{pos}"}
            record_entries.append({
                "stream_id_candidate": val >> 4,
                "length": size_raw >> 4,
                "offset": pos,
            })
            pos += 5
        elif tag == 7:
            short_entries.append(val >> 4)
            padding_per_alloc.append(val >> 4)
            pos += 2
        elif tag == 15 and all(b == 0xFF for b in data[pos + 2 : end]):
            padding_per_alloc.append(val >> 4)
            return {
                "valid_table": True,
                "record_entries": record_entries,
                "record_lengths": [e["length"] for e in record_entries],
                "stream_id_candidates": [e["stream_id_candidate"] for e in record_entries],
                "short_entries": short_entries,
                "terminal_padding": val >> 4,
                "padding_per_alloc": padding_per_alloc,
            }
        else:
            return {"valid_table": False, "reason": f"unexpected_tag_{tag}_at_{pos}"}
    return {"valid_table": False, "reason": "missing_terminal_tag_f"}


@dataclass(frozen=True)
class OuterRecordLayout:
    counter: int
    flags: int
    header_bytes: int
    span_lengths: Tuple[int, ...]


def parse_outer_record_layout(rec_bytes: bytes) -> Optional[OuterRecordLayout]:
    """Inspect candidate outer record header (starting with 0x80 / 0x90 / 0xB8)."""
    if len(rec_bytes) < 4 or rec_bytes[0] not in KNOWN_RECORD_PREFIXES:
        return None
    word = int.from_bytes(rec_bytes[2:4], "little")
    flags = word & 31
    first_len = word >> 5
    if flags & 16:
        if first_len and 4 + first_len <= len(rec_bytes):
            return OuterRecordLayout(rec_bytes[1], flags, 4, (first_len,))
        return None
    lengths = [first_len]
    total = first_len
    for bit in range(32, 8 * len(rec_bytes) - 11, 12):
        idx, shift = divmod(bit, 8)
        entry = (int.from_bytes(rec_bytes[idx : idx + 2], "little") >> shift) & 0xFFF
        seg_len = entry >> 1
        hdr_bytes = (bit + 19) // 8
        total += seg_len
        if not seg_len or hdr_bytes + total > len(rec_bytes):
            return None
        lengths.append(seg_len)
        if entry & 1:
            if (bit + 12) % 8 and (rec_bytes[hdr_bytes - 1] & 0xF0):
                return None
            return OuterRecordLayout(rec_bytes[1], flags, hdr_bytes, tuple(lengths))
    return None


def _inner_rlc_identity(raw: bytes) -> Optional[Tuple[str, int]]:
    if len(raw) < 20 or raw[0] != 16 or raw[12:14] != b"\x00\x6b" or raw[17:20] != b"\xb3\xff\xd0":
        return None
    return (raw[10:12] + raw[14:17]).hex().upper(), int.from_bytes(raw[6:8], "big")


def analyze_type_b_group(
    alloc_streams: List[Dict[str, Any]],
    header_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Lay out Type-B records across second-group allocations, propagating codeword gap masks
    and computing prefix `{0x80, 0x90, 0xB8}` hit rate + `-1`/`+1` byte shift negative controls.
    """
    if not alloc_streams or not header_info.get("crc_pass"):
        return {
            "status": "header_crc_unavailable_or_failed",
            "records": [],
            "outer_records": [],
            "prefix_hit_count": 0,
            "prefix_checked": 0,
            "shift_minus1_hits": 0,
            "shift_minus1_checked": 0,
            "shift_plus1_hits": 0,
            "shift_plus1_checked": 0,
        }

    hdr_len = int(header_info["header_bytes"])
    if header_info["header_type"] == "type_b_short":
        a0 = alloc_streams[0]
        if len(alloc_streams) == 1 and a0["total_bytes"] == 128 and not a0["gap_mask"].any():
            pad_zero = all(b == 0 for b in a0["data"][hdr_len:])
            return {
                "status": "empty_second_block" if pad_zero else "short_header_nonzero_padding",
                "records": [],
                "outer_records": [],
                "padding_bytes": 128 - hdr_len,
                "padding_all_zero": pad_zero,
                "prefix_hit_count": 0,
                "prefix_checked": 0,
                "shift_minus1_hits": 0,
                "shift_minus1_checked": 0,
                "shift_plus1_hits": 0,
                "shift_plus1_checked": 0,
            }
        return {
            "status": "short_header_unverified_or_gap",
            "records": [],
            "outer_records": [],
            "prefix_hit_count": 0,
            "prefix_checked": 0,
            "shift_minus1_hits": 0,
            "shift_minus1_checked": 0,
            "shift_plus1_hits": 0,
            "shift_plus1_checked": 0,
        }

    parsed = parse_type_b_descriptors(alloc_streams[0]["verified_prefix"], hdr_len)
    if not parsed.get("valid_table"):
        return {
            "status": "invalid_length_table",
            "reason": parsed.get("reason"),
            "records": [],
            "outer_records": [],
            "prefix_hit_count": 0,
            "prefix_checked": 0,
            "shift_minus1_hits": 0,
            "shift_minus1_checked": 0,
            "shift_plus1_hits": 0,
            "shift_plus1_checked": 0,
        }

    sizes = list(parsed["record_lengths"])
    stream_ids = list(parsed["stream_id_candidates"])
    paddings = list(parsed["padding_per_alloc"])

    # Determine allocation capacities: prefer exact 1-to-1 padding table match; fall back to long zero-tail (>=8 zeros)
    use_exact_paddings = len(paddings) == len(alloc_streams)
    records: List[Dict[str, Any]] = []
    outer_records: List[Dict[str, Any]] = []
    cursor = 0
    layout_valid = True

    for i, a in enumerate(alloc_streams):
        total_b = a["total_bytes"]
        start_pos = hdr_len if i == 0 else 0
        if use_exact_paddings:
            pad = paddings[i]
            end_pos = total_b - pad
        else:
            # Fallback: detect long zero tail (>= 8 consecutive 0x00) on valid tail
            data_b = a["data"]
            gmask = a["gap_mask"]
            if not gmask.any():
                nz = len(data_b)
                while nz > start_pos and data_b[nz - 1] == 0:
                    nz -= 1
                pad = (len(data_b) - nz) if (len(data_b) - nz) >= 8 else 0
                end_pos = len(data_b) - pad
            else:
                pad = 0
                end_pos = total_b

        capacity = end_pos - start_pos
        if capacity <= 0:
            layout_valid = False
            break

        used = 0
        rec_pos = start_pos
        while cursor < len(sizes) and used < capacity:
            rlen = sizes[cursor]
            sid = stream_ids[cursor]
            if used + rlen > capacity:
                layout_valid = False
                break
            records.append({
                "allocation_index": i,
                "allocation_id": a["allocation_id"],
                "mcs": a["mcs"],
                "stream_id_candidate": sid,
                "explicit": True,
                "start": rec_pos,
                "end": rec_pos + rlen,
                "length": rlen,
            })
            rec_pos += rlen
            used += rlen
            cursor += 1
        if not layout_valid:
            break
        if use_exact_paddings and i < len(alloc_streams) - 1 and used != capacity:
            layout_valid = False
            break
        if used < capacity:
            # Terminal implicit record filling remaining capacity up to padding
            rlen = capacity - used
            records.append({
                "allocation_index": i,
                "allocation_id": a["allocation_id"],
                "mcs": a["mcs"],
                "stream_id_candidate": None,
                "explicit": False,
                "start": rec_pos,
                "end": rec_pos + rlen,
                "length": rlen,
            })

    if use_exact_paddings and cursor != len(sizes):
        layout_valid = False

    if not layout_valid:
        return {
            "status": "invalid_length_table",
            "records": [],
            "outer_records": [],
            "prefix_hit_count": 0,
            "prefix_checked": 0,
            "shift_minus1_hits": 0,
            "shift_minus1_checked": 0,
            "shift_plus1_hits": 0,
            "shift_plus1_checked": 0,
        }

    prefix_hits = 0
    prefix_checked = 0
    m1_hits = 0
    m1_checked = 0
    p1_hits = 0
    p1_checked = 0

    for rec in records:
        a = alloc_streams[rec["allocation_index"]]
        gmask = a["gap_mask"]
        data_b = a["data"]
        st, en = rec["start"], rec["end"]
        has_gap = bool(gmask[st:en].any())
        rec["has_gap"] = has_gap
        if not has_gap and en > st:
            b0 = data_b[st]
            rec["first_byte_hex"] = f"{b0:02X}"
            rec["prefix_hit"] = b0 in KNOWN_RECORD_PREFIXES
            prefix_checked += 1
            if rec["prefix_hit"]:
                prefix_hits += 1
            if st > 0 and not gmask[st - 1]:
                m1_checked += 1
                if data_b[st - 1] in KNOWN_RECORD_PREFIXES:
                    m1_hits += 1
            if st + 1 < len(data_b) and not gmask[st + 1]:
                p1_checked += 1
                if data_b[st + 1] in KNOWN_RECORD_PREFIXES:
                    p1_hits += 1

            # Extract outer record candidate for cross-frame RLC inspection
            chunk = data_b[st:en]
            ol = parse_outer_record_layout(chunk)
            if ol is not None:
                spans = []
                off = ol.header_bytes
                for slen in ol.span_lengths:
                    spans.append(chunk[off : off + slen])
                    off += slen
                incoming = spans[0] if (ol.flags & 4) and spans[0] else None
                outgoing_flag = bool(ol.flags & 8)
                middle = spans[1:-1]
                last = spans[-1] if len(spans) > 1 else None
                following = middle[0] if middle else (last if last and not outgoing_flag else b"")
                from_here = spans if not (ol.flags & 4) else spans[1:]
                from_here = [sp for sp in from_here if sp]
                outgoing = from_here[-1] if outgoing_flag and from_here else None
                preceding = from_here[-2] if outgoing and len(from_here) >= 2 else b""
                outer_records.append({
                    "frame_id": a["frame_id"],
                    "allocation_id": a["allocation_id"],
                    "mcs": a["mcs"],
                    "start": st,
                    "end": en,
                    "counter": ol.counter,
                    "flags": ol.flags,
                    "incoming": incoming,
                    "following": following,
                    "outgoing": outgoing,
                    "preceding": preceding,
                })
        else:
            rec["first_byte_hex"] = None
            rec["prefix_hit"] = None

    return {
        "status": "payload",
        "descriptor_summary": {
            "explicit_records": len(sizes),
            "short_entries": len(parsed["short_entries"]),
            "padding_per_alloc": paddings,
            "unique_stream_id_candidates": len(set(stream_ids)),
        },
        "records": records,
        "outer_records": outer_records,
        "prefix_hit_count": prefix_hits,
        "prefix_checked": prefix_checked,
        "prefix_hit_rate": round(prefix_hits / prefix_checked, 6) if prefix_checked else None,
        "shift_minus1_hits": m1_hits,
        "shift_minus1_checked": m1_checked,
        "shift_minus1_rate": round(m1_hits / m1_checked, 6) if m1_checked else None,
        "shift_plus1_hits": p1_hits,
        "shift_plus1_checked": p1_checked,
        "shift_plus1_rate": round(p1_hits / p1_checked, 6) if p1_checked else None,
    }


def _find_cross_frame_rlc_candidates(per_frame_outer: List[Tuple[str, List[Dict[str, Any]]]]) -> List[Dict[str, Any]]:
    """Detect cross-frame splice candidates (always tagged `candidate_unverified`)."""
    candidates: List[Dict[str, Any]] = []
    for idx_a in range(len(per_frame_outer)):
        fid_a, recs_a = per_frame_outer[idx_a]
        for ra in recs_a:
            if not ra.get("outgoing"):
                continue
            for idx_b in range(idx_a + 1, min(len(per_frame_outer), idx_a + 7)):
                fid_b, recs_b = per_frame_outer[idx_b]
                for rb in recs_b:
                    if not rb.get("incoming"):
                        continue
                    spliced = ra["outgoing"] + rb["incoming"]
                    ident = _inner_rlc_identity(spliced)
                    nxt_ident = _inner_rlc_identity(rb["following"])
                    if ident is None or nxt_ident is None:
                        continue
                    if ident[0] != nxt_ident[0] or (nxt_ident[1] - ident[1]) % 65536 != 1:
                        continue
                    if len(ra["outgoing"]) < 20:
                        prev_ident = _inner_rlc_identity(ra["preceding"])
                        if len(ra["preceding"]) != len(spliced) or prev_ident is None:
                            continue
                        if prev_ident[0] != ident[0] or (ident[1] - prev_ident[1]) % 65536 != 1:
                            continue
                    candidates.append({
                        "status": "candidate_unverified",
                        "note": "Cross-frame RLC splice candidate only; inner RLC CRC is not verified.",
                        "from_frame": fid_a,
                        "to_frame": fid_b,
                        "stream_hex": ident[0],
                        "sequence": ident[1],
                        "spliced_bytes": len(spliced),
                    })
    return candidates


def _build_allocation_streams(
    base_dir: Path,
    frame_id: str,
    allocations: List[Dict[str, Any]],
    words: List[Dict[str, Any]],
    *,
    export_descrambled: bool = True,
) -> Dict[str, List[Dict[str, Any]]]:
    """Descramble decoded words per allocation, exporting `descrambled_ref` and building gap masks."""
    words_by_key: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for w in words:
        if w.get("frame_id") != frame_id:
            continue
        key = (str(w.get("header_group")), int(w.get("allocation_id", 0)))
        words_by_key.setdefault(key, []).append(w)

    groups: Dict[str, List[Dict[str, Any]]] = {"first": [], "second": []}
    for alloc in allocations:
        if alloc.get("frame_id") != frame_id:
            continue
        grp = str(alloc.get("header_group"))
        aidx = int(alloc.get("allocation_id", 0))
        qty = int(alloc.get("quantity") or 0)
        awords = sorted(words_by_key.get((grp, aidx), []), key=lambda x: int(x.get("word_ordinal", 0)))
        # Determine byte width per codeword from any word with info_bit_length
        k_bits = next((int(w["info_bit_length"]) for w in awords if w.get("info_bit_length")), None)
        if not k_bits or k_bits % 8 != 0 or qty <= 0:
            continue
        width_b = k_bits // 8
        total_b = qty * width_b
        buf = bytearray(total_b)
        gap_mask = np.ones(total_b, dtype=bool)
        valid_words = [False] * qty

        for w in awords:
            j = int(w.get("word_ordinal", 0))
            if not (0 <= j < qty):
                continue
            if w.get("decode_status") != "decoded" or not w.get("info_ref"):
                # Leave gap_mask=True; NEVER fabricate zeros for failed/unresolved words
                continue
            info_path = base_dir / str(w["info_ref"])
            if not info_path.is_file():
                continue
            packed = np.fromfile(info_path, dtype=np.uint8)
            u_bits = np.unpackbits(packed, bitorder="big")[:k_bits]
            _, proto_b = descramble_codeword(u_bits)
            if export_descrambled:
                desc_rel = str(w["info_ref"]).replace("-info.bin", "-descrambled.bin")
                if desc_rel == str(w["info_ref"]):
                    desc_rel = f"bits/{frame_id}-{grp}-{aidx}-{j}-descrambled.bin"
                desc_path = base_dir / desc_rel
                desc_path.parent.mkdir(parents=True, exist_ok=True)
                desc_path.write_bytes(proto_b)
                w["descrambled_ref"] = desc_rel
            buf[j * width_b : (j + 1) * width_b] = proto_b
            gap_mask[j * width_b : (j + 1) * width_b] = False
            valid_words[j] = True

        # Contiguous verified prefix starting at word 0
        prefix_words = 0
        for ok in valid_words:
            if not ok:
                break
            prefix_words += 1
        verified_prefix = bytes(buf[: prefix_words * width_b])

        groups.setdefault(grp, []).append({
            "frame_id": frame_id,
            "header_group": grp,
            "allocation_id": aidx,
            "mcs": int(alloc.get("mcs", -1)),
            "quantity": qty,
            "bytes_per_word": width_b,
            "total_bytes": total_b,
            "valid_words": valid_words,
            "decoded_words": sum(valid_words),
            "data": bytes(buf),
            "gap_mask": gap_mask,
            "verified_prefix": verified_prefix,
        })
    return groups


def process_receiver_dir(rec_dir: Path, *, export_descrambled: bool = True) -> Dict[str, Any]:
    """Run L4 -> L5 descrambling, MAC CRC-24, and descriptor closure on a receiver_v1 output directory.

    Supports both time-domain receiver output (`result.json` with inline words) and
    frequency-grid archive output (`result.json` with per-frame `ledger_ref`).
    Writes `rec_dir/mac_summary.json` with strictly separated denominators.
    """
    rec_dir = Path(rec_dir)
    result_path = rec_dir / "result.json"
    if not result_path.is_file():
        raise FileNotFoundError(f"Receiver result.json not found in {rec_dir}")
    top_res = json.loads(result_path.read_text(encoding="utf-8"))

    # Collect (base_dir, result_dict, frame_ids) shards
    shards: List[Tuple[Path, Path, Dict[str, Any], List[str]]] = []
    if "words" in top_res and "allocations" in top_res:
        fids = [str(f["frame_id"]) for f in (top_res.get("frames") or []) if "frame_id" in f]
        shards.append((rec_dir, result_path, top_res, fids))
    else:
        for fr in top_res.get("frames") or []:
            lref = fr.get("ledger_ref")
            if not lref:
                continue
            lpath = rec_dir / lref
            if lpath.is_file():
                sdoc = json.loads(lpath.read_text(encoding="utf-8"))
                shards.append((lpath.parent, lpath, sdoc, [str(fr["frame_id"])]))

    ldpc_declared = 0
    ldpc_attempted = 0
    ldpc_decoded = 0

    hdr_candidates = 0
    hdr_passed = 0
    hdr_by_type = {
        "type_a": {"candidates": 0, "passed": 0},
        "type_b": {"candidates": 0, "passed": 0},
        "type_b_short": {"candidates": 0, "passed": 0},
    }

    records_declared = 0
    records_complete = 0
    records_with_gaps = 0

    type_a_closed = 0
    type_a_total = 0
    type_a_zero_pad_verified = 0
    type_b_prefix_hits = 0
    type_b_prefix_checked = 0
    type_b_m1_hits = 0
    type_b_m1_checked = 0
    type_b_p1_hits = 0
    type_b_p1_checked = 0

    frame_reports: List[Dict[str, Any]] = []
    per_frame_outer: List[Tuple[str, List[Dict[str, Any]]]] = []

    for base_dir, shard_path, sdoc, fids in shards:
        words = sdoc.get("words") or []
        allocations = sdoc.get("allocations") or []
        ldpc_declared += len(words)
        ldpc_attempted += sum(1 for w in words if w.get("decode_status") in ("decoded", "failed"))
        ldpc_decoded += sum(1 for w in words if w.get("decode_status") == "decoded")

        for fid in fids:
            groups = _build_allocation_streams(base_dir, fid, allocations, words, export_descrambled=export_descrambled)
            f_entry: Dict[str, Any] = {"frame_id": fid, "first_group": None, "second_group": None}

            # First control group (Type-A candidates)
            first_allocs = groups.get("first") or []
            if first_allocs:
                a0 = first_allocs[0]
                hdr = check_mac_header(a0["verified_prefix"], block_group="first")
                f_first: Dict[str, Any] = {
                    "mcs": a0["mcs"],
                    "decoded_words": a0["decoded_words"],
                    "declared_words": a0["quantity"],
                    "header": hdr,
                }
                if hdr["is_candidate"]:
                    hdr_candidates += 1
                    hdr_by_type[hdr["header_type"]]["candidates"] += 1
                    if hdr["crc_pass"]:
                        hdr_passed += 1
                        hdr_by_type[hdr["header_type"]]["passed"] += 1
                        desc = parse_type_a_descriptors(
                            a0["data"], hdr["header_bytes"], a0["total_bytes"], gap_mask=a0["gap_mask"]
                        )
                        f_first["descriptors"] = {
                            k: v for k, v in desc.items() if k != "entries"
                        }
                        if desc.get("valid_table"):
                            type_a_total += 1
                            if desc.get("length_closed"):
                                type_a_closed += 1
                            if desc.get("padding_all_zero") is True:
                                type_a_zero_pad_verified += 1
                            for rec in desc.get("records") or []:
                                records_declared += 1
                                if rec["has_gap"]:
                                    records_with_gaps += 1
                                else:
                                    records_complete += 1
                f_entry["first_group"] = f_first

            # Second control group (Type-B / Type-B-short candidates)
            second_allocs = groups.get("second") or []
            if second_allocs:
                s0 = second_allocs[0]
                hdr2 = check_mac_header(s0["verified_prefix"], block_group="second")
                f_second: Dict[str, Any] = {
                    "lead_mcs": s0["mcs"],
                    "allocations": len(second_allocs),
                    "header": hdr2,
                }
                if hdr2["is_candidate"]:
                    hdr_candidates += 1
                    hdr_by_type[hdr2["header_type"]]["candidates"] += 1
                    if hdr2["crc_pass"]:
                        hdr_passed += 1
                        hdr_by_type[hdr2["header_type"]]["passed"] += 1
                        b_res = analyze_type_b_group(second_allocs, hdr2)
                        f_second["layout_status"] = b_res["status"]
                        f_second["prefix_hit_count"] = b_res["prefix_hit_count"]
                        f_second["prefix_checked"] = b_res["prefix_checked"]
                        f_second["shift_minus1_hits"] = b_res["shift_minus1_hits"]
                        f_second["shift_plus1_hits"] = b_res["shift_plus1_hits"]
                        for rec in b_res.get("records") or []:
                            records_declared += 1
                            if rec.get("has_gap"):
                                records_with_gaps += 1
                            else:
                                records_complete += 1
                        type_b_prefix_hits += b_res["prefix_hit_count"]
                        type_b_prefix_checked += b_res["prefix_checked"]
                        type_b_m1_hits += b_res["shift_minus1_hits"]
                        type_b_m1_checked += b_res["shift_minus1_checked"]
                        type_b_p1_hits += b_res["shift_plus1_hits"]
                        type_b_p1_checked += b_res["shift_plus1_checked"]
                        if b_res.get("outer_records"):
                            per_frame_outer.append((fid, b_res["outer_records"]))
                f_entry["second_group"] = f_second

            frame_reports.append(f_entry)

        if export_descrambled:
            # Persist updated `descrambled_ref` fields cleanly without touching `info_ref`
            atomic_write_json(shard_path, sdoc)

    rlc_candidates = _find_cross_frame_rlc_candidates(per_frame_outer)

    summary = {
        "schema_version": 1,
        "scrambler": {
            "order": 15,
            "seed_hex": f"0x{SCRAMBLER_SEED:04X}",
            "taps": list(SCRAMBLER_TAPS),
            "byte_bit_order": "lsb0_after_byte_reverse_mask",
        },
        "mac_crc24": {
            "width": CRC24_WIDTH,
            "poly_hex": f"0x{CRC24_POLY:06X}",
            "init_hex": f"0x{CRC24_INIT:06X}",
            "xor_out_hex": f"0x{CRC24_XOR_OUT:06X}",
            "self_test_123456789": f"0x{crc24_bytes(b'123456789'):06X}",
        },
        # Four explicitly separated denominators (SPEC 3.1.3)
        "ldpc_layer": {
            "ldpc_decoded_words": ldpc_decoded,
            "attempted_words": ldpc_attempted,
            "declared_words": ldpc_declared,
        },
        "mac_header_layer": {
            "mac_headers_crc24_passed": hdr_passed,
            "mac_headers_candidates": hdr_candidates,
            "by_type": hdr_by_type,
        },
        "mac_record_layer": {
            "records_complete": records_complete,
            "records_with_codeword_gaps": records_with_gaps,
            "records_declared": records_declared,
            "type_a_closed_allocations": type_a_closed,
            "type_a_checked_allocations": type_a_total,
            "type_a_zero_padding_verified": type_a_zero_pad_verified,
            "type_b_prefix_hits": type_b_prefix_hits,
            "type_b_prefix_checked": type_b_prefix_checked,
            "type_b_prefix_hit_rate": round(type_b_prefix_hits / type_b_prefix_checked, 6) if type_b_prefix_checked else None,
            "type_b_shift_minus1_hits": type_b_m1_hits,
            "type_b_shift_minus1_checked": type_b_m1_checked,
            "type_b_shift_minus1_rate": round(type_b_m1_hits / type_b_m1_checked, 6) if type_b_m1_checked else None,
            "type_b_shift_plus1_hits": type_b_p1_hits,
            "type_b_shift_plus1_checked": type_b_p1_checked,
            "type_b_shift_plus1_rate": round(type_b_p1_hits / type_b_p1_checked, 6) if type_b_p1_checked else None,
        },
        "cross_frame_rlc_candidates": {
            "status": "candidate_unverified",
            "count": len(rlc_candidates),
            "note": "Inner RLC CRC is NOT verified; these are structural splice candidates only.",
            "items": rlc_candidates[:64],
        },
        "frames": frame_reports,
    }
    atomic_write_json(rec_dir / "mac_summary.json", summary)
    return summary
