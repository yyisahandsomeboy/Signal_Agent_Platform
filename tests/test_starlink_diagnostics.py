"""Tests for T2.2 (WP2.2): Starlink Ku frontend four diagnostic recipes via MCP tools_rpc (G07, G08, G09)."""

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

import numpy as np

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
STARLINK_DIR = PLATFORM_ROOT / "protocols" / "starlink_ku"
for _p in (str(PLATFORM_ROOT), str(STARLINK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.mcp_server import PlatformMcpBridge, handle_line
from core.registry import ProtocolRegistry
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from diagnostics.sync_alias import inspect_sync_alias_iq
from sources.registry import SourceRegistry


class StarlinkDiagnosticsG07G08G09Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        store = PlatformStore(db_path=Path(cls._tmp.name) / "diag.sqlite3")
        cls.svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.svc))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.bridge = PlatformMcpBridge(f"http://127.0.0.1:{cls.port}", allow_sandbox=True, blind_mode=False)
        handle_line(
            cls.bridge,
            json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).encode("utf-8"),
        )
        cls.ut250 = PLATFORM_ROOT / "upstream" / "data" / "raw" / "exemplar250-257" / "exemplar250-257.bin"
        cls.ut1009 = PLATFORM_ROOT / "data" / "archives" / "ut" / "decodedExemplarFrames_20251019T2214.mat"
        cls.col208 = PLATFORM_ROOT / "data" / "evidence" / "ut9-frame1-col208.f64le"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def _call_mcp(self, req_id: int, tool_name: str, arguments: dict) -> dict:
        resp = handle_line(
            self.bridge,
            json.dumps({
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }).encode("utf-8"),
        )
        self.assertNotIn("error", resp, msg=resp)
        res = resp["result"]
        self.assertFalse(res.get("isError"), msg=res)
        return json.loads(res["content"][0]["text"])

    def test_g07_sync_alias_inspect_ut250_and_noise_negative_control(self):
        self.assertTrue(self.ut250.is_file(), f"Missing D-UT250 at {self.ut250}")
        # Positive: D-UT250 first 4 ms (1,000,000 samples at 250 MS/s)
        res = self._call_mcp(10, "starlink_ku__sync_alias_inspect", {
            "path": str(self.ut250),
            "window_start_sample": 0,
            "window_samples": 1_000_000,
            "sample_rate_hz": 250_000_000.0,
            "format": "ci16le",
        })
        self.assertEqual(res["status"], "accepted_frames_found", msg=res)
        self.assertGreaterEqual(res["accepted_count"], 1)
        accepted = [c for c in res["candidates"] if c["status"] == "accepted"]
        self.assertTrue(len(accepted) >= 1)
        first = accepted[0]
        self.assertEqual(len(first["alias_branches"]), 5)
        self.assertEqual([b["m"] for b in first["alias_branches"]], [-2, -1, 0, 1, 2])
        self.assertAlmostEqual(first["alias_step_hz"], 1_875_000.0, places=1)
        # Main UT250 receiver CFO is near -173 kHz
        self.assertGreater(first["refined_cfo_hz"], -250_000.0)
        self.assertLess(first["refined_cfo_hz"], -100_000.0)
        self.assertGreater(first["primary_to_secondary_ratio"], 1.5)
        self.assertTrue(first["window_complete"])

        # Negative control: pure Gaussian white noise -> must return no_accepted_frame
        rng = np.random.default_rng(2026)
        noise = (rng.standard_normal(400_000) + 1j * rng.standard_normal(400_000)).astype(np.complex64)
        neg = inspect_sync_alias_iq(noise, 240_000_000.0)
        self.assertEqual(neg["status"], "no_accepted_frame", msg=neg)
        self.assertEqual(neg["accepted_count"], 0)

    def test_g08_cfo_sfo_ablation_ut250_reproducible_and_mat_negative_control(self):
        self.assertTrue(self.ut250.is_file())
        r1 = self._call_mcp(20, "starlink_ku__cfo_sfo_ablation", {
            "path": str(self.ut250),
            "frame_id": "1",
            "sample_rate_hz": 250_000_000.0,
            "format": "ci16le",
        })
        self.assertTrue(r1["ok"], msg=r1)
        self.assertEqual(r1["pilot_split"]["fit_rows_1based"], [489, 491, 493, 495, 529, 531, 533, 535])
        self.assertEqual(r1["pilot_split"]["eval_rows_1based"], [490, 492, 494, 496, 530, 532, 534, 536])
        for vname in ("V0_pass1_baseline", "V1_cfo_only", "V2_sfo_only", "V3_joint_cfo_sfo"):
            self.assertIn(vname, r1["variants"])
            v = r1["variants"][vname]
            self.assertIn("eval_pilot_evm_linear", v)
            self.assertIn("residual_phase_slope_rad_per_col", v)
            self.assertIn("residual_delay_slope_samples_per_col", v)
            self.assertGreater(v["inlier_columns"], 50)

        # Determinism / replayability check: second run matches within < 1e-6
        r2 = self._call_mcp(21, "starlink_ku__cfo_sfo_ablation", {
            "path": str(self.ut250),
            "frame_id": "1",
            "sample_rate_hz": 250_000_000.0,
            "format": "ci16le",
        })
        for vname in ("V0_pass1_baseline", "V1_cfo_only", "V2_sfo_only", "V3_joint_cfo_sfo"):
            self.assertAlmostEqual(
                r1["variants"][vname]["eval_pilot_evm_linear"],
                r2["variants"][vname]["eval_pilot_evm_linear"],
                delta=1e-6,
            )

        # Negative control: frequency-grid archive D-UT1009 MUST be rejected with INPUT_LEVEL_MISMATCH
        self.assertTrue(self.ut1009.is_file())
        neg = self._call_mcp(22, "starlink_ku__cfo_sfo_ablation", {
            "path": str(self.ut1009),
            "frame_id": "A0001",
        })
        self.assertFalse(neg["ok"], msg=neg)
        self.assertEqual(neg["error_code"], "INPUT_LEVEL_MISMATCH")

    def test_g09_pn_polarity_check_and_col208_boundary_nll_scan(self):
        # G09a: PN polarity check on D-UT1009 frame 1
        self.assertTrue(self.ut1009.is_file())
        pn = self._call_mcp(30, "starlink_ku__pn_polarity_check", {
            "path": str(self.ut1009),
            "frame_id": "A0001",
        })
        self.assertTrue(pn["ok"], msg=pn)
        by_hyp = {h["hypothesis"]: h for h in pn["hypotheses"]}
        good = by_hyp["utexas_verified_pairclock"]
        bad = by_hyp["wrong_pn_shift_1col_negative_control"]
        self.assertGreaterEqual(good["crc8_passed_headers"], 1, msg=good)
        self.assertGreater(good["binary_control_real_energy_ratio"], 0.70, msg=good)
        self.assertGreater(good["real_to_imag_energy_ratio"], 2.5, msg=good)
        # Mandatory negative control: wrong shifted PN has 0 CRC-8 passing headers
        self.assertEqual(bad["crc8_passed_headers"], 0, msg=bad)

        # G09b: Mixed-modulation column boundary NLL scan on golden D-COL208
        self.assertTrue(self.col208.is_file())
        bn = self._call_mcp(31, "starlink_ku__boundary_nll_scan", {
            "soft_path": str(self.col208),
            "ofdm_column": 208,
            "left_constellation": "16QAM",
            "right_constellation": "32cross",
        })
        self.assertTrue(bn["ok"], msg=bn)
        self.assertEqual(bn["fit_points"], 502)
        self.assertEqual(bn["eval_points"], 502)
        self.assertEqual(bn["best_fit_r0"], 207419)
        self.assertEqual(bn["header_r0"], 207532)
        self.assertAlmostEqual(bn["delta_eval_mean_nll"], 0.01897, delta=0.0001)
        # Mandatory negative control: full-column BPSK held-out eval NLL > 13.0
        self.assertGreater(bn["bpsk_negative_control"]["eval_mean_nll"], 13.0)
        # SVG plot generated and valid
        svg_file = Path(bn["svg_path"])
        self.assertTrue(svg_file.is_file())
        svg_txt = svg_file.read_text(encoding="utf-8")
        self.assertIn("<svg", svg_txt)
        self.assertIn("207419", svg_txt)
        self.assertIn("</svg>", svg_txt)


if __name__ == "__main__":
    unittest.main()
