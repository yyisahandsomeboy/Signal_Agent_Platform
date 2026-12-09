"""Tests for T2.4 (WP2.4): Starlink Ku 4-feature regime fingerprint probe & negative controls (G11)."""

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
from fingerprint import probe_starlink_signature_iq
from sources.live_ringbuffer import LiveRingBufferSource
from sources.registry import SourceRegistry


class StarlinkFingerprintG11Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        store = PlatformStore(db_path=Path(cls._tmp.name) / "fp.sqlite3")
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
        cls.xd480 = PLATFORM_ROOT / "data" / "captures" / "xidian" / "Starlink_Downlink_IQ.csv"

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

    def test_g11_ut250_and_xd480_positive_detection(self):
        # 1. D-UT250 (250 MS/s ci16le) -> likely_starlink_ku with all 4 features matched
        self.assertTrue(self.ut250.is_file())
        r_ut = self._call_mcp(1, "starlink_ku__starlink_signature_probe", {
            "path": str(self.ut250),
            "sample_rate_hz": 250_000_000.0,
            "format": "ci16le",
            "duration_ms": 10.0,
        })
        self.assertEqual(r_ut["verdict"], "likely_starlink_ku", msg=r_ut)
        self.assertEqual(r_ut["recommended_protocol"], "starlink_ku")
        self.assertTrue(r_ut["features"]["F1_bandwidth"]["matched"], msg=r_ut["features"]["F1_bandwidth"])
        self.assertTrue(r_ut["features"]["F2_dc_notch"]["matched"], msg=r_ut["features"]["F2_dc_notch"])
        self.assertTrue(r_ut["features"]["F3_pss_repeat"]["matched"], msg=r_ut["features"]["F3_pss_repeat"])
        self.assertTrue(r_ut["features"]["F4_frame_period"]["matched"], msg=r_ut["features"]["F4_frame_period"])
        self.assertGreaterEqual(r_ut["features"]["F2_dc_notch"]["dc_notch_db"], 6.0)
        self.assertGreaterEqual(r_ut["negative_controls"]["lag128_vs_neg_ratio"], 2.5)

        # 2. D-XD480 (480 MS/s csv-iq) -> likely_starlink_ku with all 4 features matched
        self.assertTrue(self.xd480.is_file())
        r_xd = self._call_mcp(2, "starlink_ku__starlink_signature_probe", {
            "path": str(self.xd480),
            "sample_rate_hz": 480_000_000.0,
            "format": "csv-iq",
            "duration_ms": 4.2,
        })
        self.assertEqual(r_xd["verdict"], "likely_starlink_ku", msg=r_xd)
        self.assertEqual(r_xd["recommended_protocol"], "starlink_ku")
        self.assertTrue(r_xd["features"]["F1_bandwidth"]["matched"], msg=r_xd["features"]["F1_bandwidth"])
        self.assertTrue(r_xd["features"]["F2_dc_notch"]["matched"], msg=r_xd["features"]["F2_dc_notch"])
        self.assertTrue(r_xd["features"]["F3_pss_repeat"]["matched"], msg=r_xd["features"]["F3_pss_repeat"])
        self.assertTrue(r_xd["features"]["F4_frame_period"]["matched"], msg=r_xd["features"]["F4_frame_period"])

    def test_g11_negative_controls_live_sim_narrowband_and_white_noise(self):
        # Negative control 1: D-LIVE-SIM 20 MS/s narrowband snapshot -> not_starlink_ku
        live = LiveRingBufferSource(sample_rate_hz=20_000_000.0, center_freq_hz=2_440_000_000.0)
        cap = live.freeze_snapshot(self.svc.store, duration_ms=2.0, trigger_reason="g11_neg", protocol_hint="generic_iq")
        r_live = self._call_mcp(3, "starlink_ku__starlink_signature_probe", {
            "capture_id": cap["id"],
            "duration_ms": 2.0,
        })
        self.assertEqual(r_live["verdict"], "not_starlink_ku", msg=r_live)
        self.assertEqual(r_live["recommended_protocol"], "generic_iq")
        self.assertTrue(r_live["features"]["F1_bandwidth"]["bandwidth_truncated"])

        # Negative control 2: Complex Gaussian white noise at 250 MS/s -> not_starlink_ku, ratio ~ 1.0
        rng = np.random.default_rng(4242)
        noise = (rng.standard_normal(500_000) + 1j * rng.standard_normal(500_000)).astype(np.complex64)
        r_wn = probe_starlink_signature_iq(noise, 250_000_000.0)
        self.assertEqual(r_wn["verdict"], "not_starlink_ku", msg=r_wn)
        self.assertEqual(r_wn["recommended_protocol"], "generic_iq")
        ratio = r_wn["negative_controls"]["lag128_vs_neg_ratio"]
        self.assertLess(ratio, 1.5, msg=f"White noise lag-128/neg ratio unexpectedly high: {ratio}")
        self.assertGreater(ratio, 0.5)


if __name__ == "__main__":
    unittest.main()
