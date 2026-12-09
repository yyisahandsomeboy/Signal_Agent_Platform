"""Tests for T2.3 (WP2.3): Adaptive 3-tier hard-codeword retry, 4 hard gates,
1-bit parity flip negative control, and verification_tier evidence tagging (G10).
"""

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
STARLINK_DIR = PLATFORM_ROOT / "protocols" / "starlink_ku"
for _p in (str(PLATFORM_ROOT), str(STARLINK_DIR), str(PLATFORM_ROOT / "upstream" / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from receiver_v1 import adaptive_retry as ar
from receiver_v1.decode import Decoder
from research_v1.evidence_registry import Registry, VERIFICATION_TIERS, classify_verification_tier


class AdaptiveRetryG10Tests(unittest.TestCase):
    def test_g10_verification_tier_enum_and_evidence_registry(self):
        self.assertEqual(classify_verification_tier(1, 1), "tier_1_intra_frame_holdout")
        self.assertEqual(classify_verification_tier(1, 3), "tier_2_multi_frame_same_capture")
        self.assertEqual(classify_verification_tier(2, 2), "tier_3_cross_capture_verified")
        for t in VERIFICATION_TIERS:
            self.assertIn(t, (
                "tier_1_intra_frame_holdout",
                "tier_2_multi_frame_same_capture",
                "tier_3_cross_capture_verified",
            ))

        # Check Decoder annotates every known MCS profile with valid verification_tier
        dec = Decoder(set())
        try:
            self.assertGreater(len(dec.config), 15)
            for mcs, cfg in dec.config.items():
                self.assertIn(cfg.get("verification_tier"), VERIFICATION_TIERS, msg=f"MCS {mcs} missing verification_tier")
        finally:
            dec.close()

        # Check evidence_registry.Registry tracks verification_tier across frames & captures
        with tempfile.TemporaryDirectory() as tmp:
            reg = Registry(Path(tmp) / "ev.sqlite3")
            try:
                rng = np.random.default_rng(7)
                pieces = []
                for i in range(4):
                    z = (rng.standard_normal(512) + 1j * rng.standard_normal(512)).astype(np.complex64).tobytes()
                    pieces.append(({"frame_id": "F0", "header_group": "second", "allocation_id": 0, "word_ordinal": i,
                                    "resource_start": i * 512, "resource_end": (i + 1) * 512}, z))
                cap_a = "a" * 64
                cap_b = "b" * 64
                reg.reserve("case-1", cap_a, 99, pieces)
                reg.opened("case-1")
                desc1 = reg.describe("case-1")
                self.assertEqual(desc1["verification_tier"], "tier_1_intra_frame_holdout")
                self.assertEqual(reg.verification_tier(99), "tier_1_intra_frame_holdout")

                # Add a verified scored claim from a second frame in the same capture -> tier_2
                z2 = (rng.standard_normal(512) + 1j * rng.standard_normal(512)).astype(np.complex64).tobytes()
                reg.score("case-1", cap_a, 99, {"frame_id": "F1", "header_group": "second", "allocation_id": 0, "word_ordinal": 0, "resource_start": 0, "resource_end": 512}, z2)
                self.assertEqual(reg.verification_tier(99), "tier_2_multi_frame_same_capture")

                # Add a verified scored claim from a second independent capture -> tier_3
                z3 = (rng.standard_normal(512) + 1j * rng.standard_normal(512)).astype(np.complex64).tobytes()
                reg.score("case-1", cap_b, 99, {"frame_id": "F0", "header_group": "second", "allocation_id": 0, "word_ordinal": 0, "resource_start": 0, "resource_end": 512}, z3)
                self.assertEqual(reg.verification_tier(99), "tier_3_cross_capture_verified")
            finally:
                reg.close()

    def test_g10_adaptive_word_retry_and_parity_bit_flip_negative_control(self):
        import recover_ut_ldpc_archive as operators

        bank = operators.Codes()
        alphabets = operators.alphabets()

        # Copy real UT shards with failed known-MCS words (including high-rate punctured MCS 92 in A0004 & MCS 5/70 in A0000/A0006)
        ut17 = Path("/tmp/ut17_check/frames")
        with tempfile.TemporaryDirectory() as tmp:
            work_rec = Path(tmp) / "receiver"
            if ut17.is_dir() and (ut17 / "A0004" / "result.json").is_file() and (ut17 / "A0006" / "result.json").is_file():
                f_entries = []
                for fid in ("A0000", "A0004", "A0006"):
                    if (ut17 / fid / "result.json").is_file():
                        shutil.copytree(ut17 / fid, work_rec / "frames" / fid)
                        f_entries.append({"frame_id": fid, "ledger_ref": f"frames/{fid}/result.json"})
                (work_rec / "result.json").write_text(json.dumps({"frames": f_entries}), encoding="utf-8")

                report = ar.retry_failed_words(work_rec, max_words=20, write_outputs=True)
                self.assertTrue(report["ok"])
                self.assertGreater(report["attempted_failed_words"], 0)
                self.assertGreater(report["recovered_words"], 0, msg=report)

                # Verify EVERY recovered codeword satisfies all 4 hard gates AND fails 1-bit parity flip negative control!
                for item in report["rescued"]:
                    ver = item["verification"]
                    self.assertTrue(ver["accepted"])
                    self.assertEqual(ver["syndrome_weight"], 0)
                    self.assertTrue(ver["reencode_exact"])
                    self.assertGreaterEqual(ver["raw_parity_hard_agreement"], 0.88)
                    self.assertGreater(ver["raw_mean_signed_llr"], 0.0)
                    self.assertEqual(item["evidence_role"], "adaptive_rescue")

                    # Mandatory G10 negative control: flip 1 parity bit -> independent verifier MUST immediately reject!
                    mcs = int(item["mcs"])
                    spec = operators.Profile(mcs, bank, alphabets[bank.formats[mcs]["modulation"]])
                    h_rows = spec.rows
                    fdir = work_rec / "frames" / item["frame_id"]
                    sdoc = json.loads((fdir / "result.json").read_text(encoding="utf-8"))
                    wrec = next(
                        w for w in sdoc["words"]
                        if w["header_group"] == item["header_group"]
                        and w["allocation_id"] == item["allocation_id"]
                        and w["word_ordinal"] == item["word_ordinal"]
                    )
                    cw = np.unpackbits(np.fromfile(fdir / item["codeword_ref"], dtype=np.uint8), bitorder="big")[: spec.n]
                    grid = np.memmap(fdir / wrec["soft_ref"], dtype="<c8", mode="r")
                    raw_soft = np.asarray(grid[wrec["resource_start"] : wrec["resource_end"]], dtype=np.complex128)

                    # Confirm unmutated codeword passes independent verifier
                    ok_ver = ar.verify_rescued_codeword(spec, cw, raw_soft, effective_h_rows=h_rows)
                    self.assertTrue(ok_ver["accepted"], msg=ok_ver)

                    # Flip 1 parity bit at index K (first parity bit) -> MUST be rejected with syndrome_weight > 0!
                    cw_mut = cw.copy()
                    cw_mut[spec.k] ^= 1
                    bad_ver = ar.verify_rescued_codeword(spec, cw_mut, raw_soft, effective_h_rows=h_rows)
                    self.assertFalse(bad_ver["accepted"], msg=bad_ver)
                    self.assertGreater(bad_ver["syndrome_weight"], 0)
                    self.assertFalse(bad_ver["reencode_exact"])
            else:
                # Self-contained fallback test of independent verifier + parity flip negative control on MCS 92
                mcs = 92
                spec = operators.Profile(mcs, bank, alphabets[bank.formats[mcs]["modulation"]])
                h_rows = spec.rows
                rng = np.random.default_rng(92)
                u = rng.integers(0, 2, size=spec.k, dtype=np.uint8)
                cw = ar.encode_systematic_bits(spec, u)
                # Map to noiseless constellation symbols (using exact spec.q symbols, padding partial last symbol)
                width = spec.width
                n_sym = spec.q
                padded = np.zeros(n_sym * width, dtype=np.uint8)
                padded[: spec.n] = cw
                sym_idx = padded.reshape(n_sym, width) @ (1 << np.arange(width))
                soft = spec.points[sym_idx]
                ok_ver = ar.verify_rescued_codeword(spec, cw, soft, effective_h_rows=h_rows)
                self.assertTrue(ok_ver["accepted"], msg=ok_ver)

                cw_mut = cw.copy()
                cw_mut[spec.k] ^= 1
                bad_ver = ar.verify_rescued_codeword(spec, cw_mut, soft, effective_h_rows=h_rows)
                self.assertFalse(bad_ver["accepted"], msg=bad_ver)
                self.assertGreater(bad_ver["syndrome_weight"], 0)


if __name__ == "__main__":
    unittest.main()
