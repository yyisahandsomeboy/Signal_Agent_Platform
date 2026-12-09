"""Tests for T2.1 (WP2.1): Starlink L4->L5 0x01FB descrambling, 0x1F21C5 MAC CRC-24,
Type-A/Type-B descriptor closure, gap mask propagation, and negative controls (G05, G06).
"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
STARLINK_DIR = PLATFORM_ROOT / "protocols" / "starlink_ku"
for _p in (str(PLATFORM_ROOT), str(STARLINK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from receiver_v1 import mac_layer as ml


def _scramble_bytes_to_info_bits(proto_bytes: bytes) -> np.ndarray:
    """Inverse of `descramble_codeword`: protocol bytes (LSB-first) -> pre-descramble system bits."""
    d_bits = np.unpackbits(np.frombuffer(proto_bytes, dtype=np.uint8), bitorder="little")
    mask = ml.scrambler_mask(d_bits.size)
    return np.bitwise_xor(d_bits, mask)


def _append_valid_crc24(body: bytes) -> bytes:
    """Attach valid 3-byte protocol-order MAC CRC-24 to header body `body` (length N-3)."""
    wire_body = body.translate(ml.REVERSE_BYTE)
    crc = ml.crc24_bytes(wire_body)
    wire_crc = crc.to_bytes(3, "big")
    return body + wire_crc.translate(ml.REVERSE_BYTE)


# Observed real Type-A MAC headers from UT archive frames (MCS 5, verified 0x1F21C5 CRC-24)
REAL_UT_TYPE_A_HEADERS = [
    ("A0001", 384, bytes.fromhex("18 00 01 f0 0f 76 08 10 00 ff 60 15 00 01 f0 0f 26 09 80 3a f0 82 5a d8")),
    ("A0002", 768, bytes.fromhex("30 00 01 f0 0f 36 0a 10 00 ff 60 15 00 01 f0 0f 26 03 10 00 ff 60 f1 00 01 f0 0f f6 02 10 00 ff 60 14 00 01 f0 0f 26 09 80 20 f0 ff ff 70 a4 95")),
    ("A0005", 384, bytes.fromhex("18 00 01 f0 0f 36 0a 10 00 ff 60 15 00 01 f0 0f 16 0a 80 0f f0 79 04 78")),
    ("A1001", 512, bytes.fromhex("18 00 01 f0 0f 76 08 10 00 ff 60 15 00 01 f0 0f 16 0f 80 5b f0 1b 3b d2")),
    ("A1002", 512, bytes.fromhex("18 00 01 f0 0f 76 08 10 00 ff 60 15 00 01 f0 0f 26 0f 80 5a f0 d4 66 a3")),
    ("A1003", 256, bytes.fromhex("14 00 01 f0 0f 76 08 10 00 ff 60 15 00 08 05 ff ff e0 b6 87")),
    ("A1005", 640, bytes.fromhex("24 00 01 f0 0f 36 0a 10 00 ff 60 15 00 01 f0 0f 26 03 10 00 ff 60 99 00 01 f0 0f 36 08 80 56 f0 ff e7 3d 22")),
    ("A1006", 384, bytes.fromhex("18 00 01 f0 0f 76 08 10 00 ff 60 15 00 01 f0 0f 36 08 80 49 f0 df 6f 1e")),
    ("A1008", 256, bytes.fromhex("18 00 01 f0 0f 76 08 10 00 ff 60 15 00 01 f0 0f 46 01 80 38 f0 c2 79 f9")),
]

# Observed real UT archive frame 83 empty second-block short header (128B single word)
REAL_UT_SHORT_SECOND = bytes([8, 0, 136, 7, 255, 137, 92, 70]) + bytes(120)


class StarlinkMacG05G06Tests(unittest.TestCase):
    def test_g05_crc24_standard_vector_123456789(self):
        self.assertEqual(ml.crc24_bytes(b"123456789"), 0x95B528)
        bits = [(byte >> (7 - j)) & 1 for byte in b"123456789" for j in range(8)]
        self.assertEqual(ml.crc24_bits(bits), 0x95B528)

    def test_g05_real_headers_crc24_boundary_and_negative_controls(self):
        for name, total_b, hdr in REAL_UT_TYPE_A_HEADERS:
            # Append payload + zero padding to test boundary outside byte N
            payload = hdr + bytes([0xAA]) + bytes(total_b - len(hdr) - 1)
            res = ml.check_mac_header(payload, block_group="first")
            self.assertTrue(res["crc_pass"], msg=f"{name}: {res}")
            self.assertEqual(res["header_type"], "type_a")
            self.assertEqual(res["header_bytes"], len(hdr))

            # Positive boundary check: flip 1 bit of byte N (immediately after CRC) -> MUST still pass
            mut_after = bytearray(payload)
            mut_after[len(hdr)] ^= 0x01
            self.assertTrue(ml.check_mac_header(bytes(mut_after), block_group="first")["crc_pass"])

            # Negative control 1: flip 1 bit inside [0, N-3) -> MUST fail
            mut_in = bytearray(payload)
            mut_in[5] ^= 0x01
            self.assertFalse(ml.check_mac_header(bytes(mut_in), block_group="first")["crc_pass"])

            # Negative control 2: flip 1 bit inside [N-3, N) -> MUST fail
            mut_crc = bytearray(payload)
            mut_crc[len(hdr) - 1] ^= 0x01
            self.assertFalse(ml.check_mac_header(bytes(mut_crc), block_group="first")["crc_pass"])

            # Negative control 3: scrambler seed shift or omitting byte-reverse mask breaks CRC & zero-tail
            word0_bytes = payload[:128]
            u_bits = _scramble_bytes_to_info_bits(word0_bytes)
            _, ok_bytes = ml.descramble_codeword(u_bits)
            self.assertEqual(ok_bytes, word0_bytes)

            _, bad_seed = ml.descramble_codeword(u_bits, seed=(ml.SCRAMBLER_SEED << 1) & 0x7FFF)
            self.assertFalse(ml.check_mac_header(bad_seed, block_group="first")["crc_pass"])

            _, no_rev = ml.descramble_codeword(u_bits, reverse_byte_mask=False)
            self.assertFalse(ml.check_mac_header(no_rev, block_group="first")["crc_pass"])

            # Type-A descriptor closure check
            desc = ml.parse_type_a_descriptors(payload, len(hdr), total_b)
            self.assertTrue(desc["valid_table"], msg=f"{name}: {desc}")
            self.assertTrue(desc["length_closed"], msg=f"{name}: {desc}")
            self.assertTrue(desc["padding_all_zero"], msg=f"{name}: {desc}")

        # Verify empty second-block short header (UT frame 83)
        res_short = ml.check_mac_header(REAL_UT_SHORT_SECOND, block_group="second")
        self.assertTrue(res_short["crc_pass"], msg=res_short)
        self.assertEqual(res_short["header_type"], "type_b_short")

    def test_g06_type_b_prefix_hit_rate_shift_neg_controls_and_gap_propagation(self):
        # Build a realistic 2-allocation Type-B frame with 10 explicit records + 1 terminal record
        # Allocation 0: 3 words * 128B = 384B (pad=10B), Allocation 1: 4 words * 128B = 512B (pad=16B)
        # Build header body: 2B length + 07 00 00 + 8 tag-3 entries (5B each) + tag-7 (2B) + tag-F (2B) + 3B CRC
        # Total header = 5 + 8*5 + 2 + 2 + 3 = 52 bytes
        hdr_len = 52
        rec_lens_a0 = [64, 64, 64, 64, 66]  # sum=322; 52 + 322 + 10 = 384!
        rec_lens_a1 = [120, 120, 120]       # explicit sum=360; terminal implicit = 512-16-360 = 136!
        all_explicit = rec_lens_a0 + rec_lens_a1

        body = bytearray()
        body += hdr_len.to_bytes(2, "little")
        body += bytes([0x07, 0x00, 0x00])
        for idx, rlen in enumerate(all_explicit):
            body += (((idx + 1) << 4) | 0x3).to_bytes(2, "little")
            body += (rlen << 4).to_bytes(3, "little")
        body += ((10 << 4) | 0x7).to_bytes(2, "little")
        body += ((16 << 4) | 0xF).to_bytes(2, "little")
        hdr = _append_valid_crc24(bytes(body))
        self.assertEqual(len(hdr), hdr_len)

        # Fill records with real prefixes {0x80, 0x90, 0xB8} and non-prefix interiors (0x33)
        prefixes = [0x80, 0x90, 0xB8]
        a0_buf = bytearray(hdr)
        for i, rlen in enumerate(rec_lens_a0):
            a0_buf += bytes([prefixes[i % 3]]) + bytes([0x33] * (rlen - 1))
        a0_buf += bytes(10)
        self.assertEqual(len(a0_buf), 384)

        a1_buf = bytearray()
        for i, rlen in enumerate(rec_lens_a1 + [136]):
            a1_buf += bytes([prefixes[(i + 1) % 3]]) + bytes([0x22] * (rlen - 1))
        a1_buf += bytes(16)
        self.assertEqual(len(a1_buf), 512)

        # Case 1: complete (no gaps) -> >= 95% prefix hit, < 5% +/-1 byte shift negative control
        allocs_ok = [
            {"frame_id": "T00", "allocation_id": 0, "mcs": 57, "quantity": 3, "bytes_per_word": 128,
             "total_bytes": 384, "data": bytes(a0_buf), "gap_mask": np.zeros(384, dtype=bool),
             "verified_prefix": bytes(a0_buf)},
            {"frame_id": "T00", "allocation_id": 1, "mcs": 66, "quantity": 4, "bytes_per_word": 128,
             "total_bytes": 512, "data": bytes(a1_buf), "gap_mask": np.zeros(512, dtype=bool),
             "verified_prefix": bytes(a1_buf)},
        ]
        hdr_info = ml.check_mac_header(bytes(a0_buf), block_group="second")
        self.assertTrue(hdr_info["crc_pass"], msg=hdr_info)
        res_ok = ml.analyze_type_b_group(allocs_ok, hdr_info)
        self.assertEqual(res_ok["status"], "payload")
        self.assertGreaterEqual(res_ok["prefix_hit_rate"], 0.95)
        self.assertLess(res_ok["shift_minus1_rate"], 0.05)
        self.assertLess(res_ok["shift_plus1_rate"], 0.05)

        # Case 2: end-to-end process_receiver_dir with 1 failed codeword gap -> gap mask propagates & info_ref untouched
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp) / "receiver"
            bits_dir = rec_dir / "bits"
            bits_dir.mkdir(parents=True)

            words = []
            info_hashes_before = {}
            # Write first group (Type-A, 3 words, all decoded) + second group (alloc 0: 3 words, word 2 FAILED!)
            ta_name, ta_total, ta_hdr = REAL_UT_TYPE_A_HEADERS[0]
            ta_payload = ta_hdr + bytes([0x55] * (ta_total - len(ta_hdr) - 58)) + bytes(58)
            for j in range(3):
                wb = ta_payload[j * 128 : (j + 1) * 128]
                u = _scramble_bytes_to_info_bits(wb)
                rel = f"bits/T00-first-0-{j}-info.bin"
                packed = np.packbits(u, bitorder="big").tobytes()
                (rec_dir / rel).write_bytes(packed)
                info_hashes_before[rel] = hashlib.sha256(packed).hexdigest()
                words.append({
                    "frame_id": "T00", "header_group": "first", "allocation_id": 0, "mcs": 5,
                    "word_ordinal": j, "decode_status": "decoded", "info_bit_length": 1024, "info_ref": rel,
                })

            for j in range(3):
                if j == 2:
                    # Failed codeword: MUST NOT be descrambled or fabricated as zeros
                    words.append({
                        "frame_id": "T00", "header_group": "second", "allocation_id": 0, "mcs": 57,
                        "word_ordinal": j, "decode_status": "failed", "info_bit_length": 1024, "info_ref": None,
                    })
                else:
                    wb = bytes(a0_buf[j * 128 : (j + 1) * 128])
                    u = _scramble_bytes_to_info_bits(wb)
                    rel = f"bits/T00-second-0-{j}-info.bin"
                    packed = np.packbits(u, bitorder="big").tobytes()
                    (rec_dir / rel).write_bytes(packed)
                    info_hashes_before[rel] = hashlib.sha256(packed).hexdigest()
                    words.append({
                        "frame_id": "T00", "header_group": "second", "allocation_id": 0, "mcs": 57,
                        "word_ordinal": j, "decode_status": "decoded", "info_bit_length": 1024, "info_ref": rel,
                    })

            for j in range(4):
                wb = bytes(a1_buf[j * 128 : (j + 1) * 128])
                u = _scramble_bytes_to_info_bits(wb)
                rel = f"bits/T00-second-1-{j}-info.bin"
                packed = np.packbits(u, bitorder="big").tobytes()
                (rec_dir / rel).write_bytes(packed)
                info_hashes_before[rel] = hashlib.sha256(packed).hexdigest()
                words.append({
                    "frame_id": "T00", "header_group": "second", "allocation_id": 1, "mcs": 66,
                    "word_ordinal": j, "decode_status": "decoded", "info_bit_length": 1024, "info_ref": rel,
                })

            result_doc = {
                "frames": [{"frame_id": "T00"}],
                "allocations": [
                    {"frame_id": "T00", "header_group": "first", "allocation_id": 0, "mcs": 5, "quantity": 3},
                    {"frame_id": "T00", "header_group": "second", "allocation_id": 0, "mcs": 57, "quantity": 3},
                    {"frame_id": "T00", "header_group": "second", "allocation_id": 1, "mcs": 66, "quantity": 4},
                ],
                "words": words,
            }
            (rec_dir / "result.json").write_text(json.dumps(result_doc), encoding="utf-8")

            summary = ml.process_receiver_dir(rec_dir)
            self.assertTrue((rec_dir / "mac_summary.json").is_file())
            self.assertEqual(summary["ldpc_layer"]["ldpc_decoded_words"], 9)
            self.assertEqual(summary["ldpc_layer"]["declared_words"], 10)
            self.assertEqual(summary["mac_header_layer"]["mac_headers_crc24_passed"], 2)
            self.assertEqual(summary["mac_header_layer"]["mac_headers_candidates"], 2)
            # Word 2 of second/alloc 0 failed -> records overlapping [256, 384) MUST be counted as gaps!
            self.assertGreater(summary["mac_record_layer"]["records_with_codeword_gaps"], 0)
            self.assertEqual(
                summary["mac_record_layer"]["records_complete"] + summary["mac_record_layer"]["records_with_codeword_gaps"],
                summary["mac_record_layer"]["records_declared"],
            )
            self.assertEqual(summary["cross_frame_rlc_candidates"]["status"], "candidate_unverified")

            # Verify pre-descramble info_ref files are 100% untouched byte-for-byte!
            for rel, expected_sha in info_hashes_before.items():
                actual_sha = hashlib.sha256((rec_dir / rel).read_bytes()).hexdigest()
                self.assertEqual(actual_sha, expected_sha)

            # Verify failed word has NO descrambled_ref fabricated
            updated = json.loads((rec_dir / "result.json").read_text(encoding="utf-8"))
            failed_w = [w for w in updated["words"] if w["decode_status"] == "failed"][0]
            self.assertIsNone(failed_w.get("descrambled_ref"))


if __name__ == "__main__":
    unittest.main()
