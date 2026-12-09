"""Tests for T1.1 (WP1.2): core/signal_kit library and bwrap sandbox export auto-harvesting (G02)."""

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

import numpy as np

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core import signal_kit as sk
from core.mcp_server import PlatformMcpBridge, handle_line
from core.registry import ProtocolRegistry
from core.sandbox import run_sandbox_python
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from sources.registry import SourceRegistry


class SignalKitUnitTests(unittest.TestCase):
    def test_io_utils_formats_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # ci16le
            raw_i16 = np.array([16384, -16384, 8192, 0, -32768, 16384], dtype="<i2")
            p_ci16 = tdir / "test.ci16le"
            raw_i16.tofile(p_ci16)
            z = sk.read_iq(p_ci16, fmt="ci16le", offset_samples=1, count=2)
            self.assertEqual(z.dtype, np.complex64)
            self.assertEqual(z.shape, (2,))
            self.assertAlmostEqual(float(z[0].real), 0.25, places=4)
            self.assertAlmostEqual(float(z[1].real), -1.0, places=4)

            # cf32be
            raw_f32 = np.array([0.5, -0.25, 1.25, 0.75], dtype=">f4")
            p_cf32 = tdir / "test.cf32be"
            raw_f32.tofile(p_cf32)
            z2 = sk.read_iq(p_cf32, fmt="cf32be", offset_samples=0, count=2)
            self.assertAlmostEqual(float(z2[1].real), 1.25, places=5)

            # csv-iq with header
            p_csv = tdir / "test.csv"
            p_csv.write_text("I,Q\n0.1,0.2\n0.3,-0.4\n", encoding="utf-8")
            z3 = sk.read_iq(p_csv, fmt="csv-iq", offset_samples=1, count=1)
            self.assertEqual(z3.size, 1)
            self.assertAlmostEqual(float(z3[0].imag), -0.4, places=5)

            # Out-of-bounds offset raises ValueError
            with self.assertRaises(ValueError):
                sk.read_iq(p_ci16, fmt="ci16le", offset_samples=10, count=2)

            # Non-finite raises ValueError
            p_nan = tdir / "nan.cf32le"
            np.array([1.0, float("nan")], dtype="<f4").tofile(p_nan)
            with self.assertRaises(ValueError):
                sk.read_iq(p_nan, fmt="cf32le", count=1)

    def test_read_soft_frame_on_col208_and_synthetic_grid(self):
        col208 = PLATFORM_ROOT / "data" / "evidence" / "ut9-frame1-col208.f64le"
        if col208.is_file():
            vec = sk.read_soft_frame(col208, bin_range=(0, 1004), n_bins=1004)
            self.assertEqual(vec.shape, (1004,))
            self.assertEqual(vec.dtype, np.complex64)

        with tempfile.TemporaryDirectory() as tmp:
            grid = (np.arange(12, dtype=np.float32) + 1j * np.arange(12, dtype=np.float32)).reshape(3, 4)
            p = Path(tmp) / "grid.npy"
            np.save(p, grid)
            sub = sk.read_soft_frame(p, col_range=(1, 3), bin_range=(1, 4), n_cols=3, n_bins=4)
            self.assertEqual(sub.shape, (2, 3))
            self.assertEqual(sub.dtype, np.complex64)

    def test_spectral_welch_stft_and_autocorr(self):
        fs = 20_000_000.0
        n = 16384
        t = np.arange(n) / fs
        # Primitive period-128 complex sequence (true period = 128)
        rng = np.random.default_rng(12345)
        period = 128
        base = rng.standard_normal(period) + 1j * rng.standard_normal(period)
        z = np.tile(base, n // period).astype(np.complex64)
        psd = sk.welch_psd(z, fs, nfft=512)
        self.assertEqual(len(psd["freqs_mhz"]), 512)
        self.assertGreater(psd["occupied_bw_95_mhz"], 0.0)
        self.assertIn("dc_notch_db", psd)

        wf = sk.stft_waterfall(z, fs, nfft=256, hop=128, max_rows=32)
        self.assertLessEqual(wf["n_rows"], 32)
        self.assertEqual(len(wf["freqs_mhz"]), 256)

        ac = sk.autocorr_scan(z, min_lag=16, max_lag=512, win_len=1024)
        self.assertTrue(len(ac["top_peaks"]) >= 1)
        self.assertEqual(ac["top_peaks"][0]["lag"] % 128, 0)
        self.assertGreater(ac["top_peaks"][0]["magnitude"], 0.95)

    def test_gf2_utils_rank_syndrome_lfsr_and_crc24_vector(self):
        mat = np.array([
            [1, 0, 1, 1],
            [0, 1, 1, 0],
            [1, 1, 0, 1],  # row0 ^ row1
        ], dtype=np.uint8)
        self.assertEqual(sk.gf2_rank(mat), 2)

        # Sparse syndrome
        h_rows = [[0, 1, 2], [1, 2, 3]]
        self.assertEqual(sk.syndrome_weight(h_rows, [1, 1, 0, 1]), 0)
        self.assertEqual(sk.syndrome_weight(h_rows, [0, 1, 0, 1]), 1)

        # LFSR recurrence
        seed = [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 0, 1, 1]  # 0x01FB MSB-first
        seq = sk.lfsr_sequence(seed, taps=(14, 15), length=64)
        self.assertEqual(seq.shape, (64,))
        for idx in range(15, 64):
            self.assertEqual(int(seq[idx]), int(seq[idx - 14]) ^ int(seq[idx - 15]))

        # Standard CRC-24 test vector: "123456789" -> 0x95B528 (poly 0x1F21C5, init 0xFFFFFF)
        msg_bytes = b"123456789"
        bits = [(byte >> (7 - j)) & 1 for byte in msg_bytes for j in range(8)]
        crc = sk.crc_bitwise(bits, width=24, poly=0x1F21C5, init=0xFFFFFF, xor_out=0)
        self.assertEqual(crc, 0x95B528)

    def test_plot_svg_generators(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = sk.save_psd_svg(tdir / "psd.svg", [-10, 0, 10], [-60, -20, -60], title="Test PSD")
            p2 = sk.save_constellation_svg(tdir / "const.svg", [1 + 1j, -1 + 1j, -1 - 1j, 1 - 1j], title="QPSK")
            p3 = sk.save_series_svg(tdir / "series.svg", [0, 1, 2, 3], [0.5, 0.2, 0.9, 0.1], markers=[{"x": 2, "label": "peak"}])
            p4 = sk.save_bit_raster_svg(tdir / "bits.svg", [1, 0, 1, 1, 0, 0, 1, 0] * 8, stride=16)
            for p in (p1, p2, p3, p4):
                txt = Path(p).read_text(encoding="utf-8")
                self.assertIn("<svg", txt)
                self.assertIn("</svg>", txt)


class SandboxSignalKitG02Tests(unittest.TestCase):
    """Gate G02: sandbox signal_kit execution on D-UT250, SVG export auto-archival, and negative controls."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        store = PlatformStore(db_path=Path(self._tmp.name) / "g02.sqlite3")
        self.svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.svc))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.bridge = PlatformMcpBridge(f"http://127.0.0.1:{self.port}", allow_sandbox=True)
        self._created_run_ids = []
        handle_line(
            self.bridge,
            json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).encode("utf-8"),
        )

    def tearDown(self):
        import shutil
        from core.paths import RUNS_DIR
        for rid in self._created_run_ids:
            shutil.rmtree(RUNS_DIR / rid, ignore_errors=True)
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _call_tool(self, req_id: int, name: str, arguments: dict):
        line = json.dumps({
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }).encode("utf-8")
        resp = handle_line(self.bridge, line)
        self.assertNotIn("error", resp, msg=resp)
        res = resp["result"]
        self.assertFalse(res.get("isError"), msg=res)
        return json.loads(res["content"][0]["text"])

    def test_g02_ut250_signal_kit_svg_auto_harvest_and_negative_controls(self):
        ut250 = PLATFORM_ROOT / "upstream" / "data" / "raw" / "exemplar250-257" / "exemplar250-257.bin"
        self.assertTrue(ut250.is_file(), f"Missing benchmark D-UT250 at {ut250}")

        cap = self.svc.store.upsert_capture(
            path=ut250,
            label="D-UT250-g02",
            fmt="ci16le",
            sample_rate_hz=250_000_000.0,
        )
        run = self.svc.store.create_run(capture_id=cap["id"], protocol="generic_iq", request_key="g02-run-1")
        self._created_run_ids.append(run["id"])

        # < 25 lines script using signal_kit on D-UT250, saving 2 SVGs + 1 forbidden .sh
        script = "\n".join([
            "import signal_kit as sk",
            "z = sk.read_iq('/data/exemplar250-257.bin', fmt='ci16le', offset_samples=0, count=65536)",
            "psd = sk.welch_psd(z, fs_hz=250e6, nfft=512)",
            "ac = sk.autocorr_scan(z, min_lag=16, max_lag=512, win_len=1024)",
            "sk.save_psd_svg('/work/exports/ut250_psd.svg', psd['freqs_mhz'], psd['psd_db'], title='D-UT250 PSD')",
            "sk.save_series_svg('/work/exports/ut250_ac.svg', ac['lags'], ac['magnitudes'], title='D-UT250 Autocorr')",
            "open('/work/exports/blocked.sh', 'w').write('#!/bin/sh\\necho bad\\n')",
            "open('/work/exports/blocked.exe', 'wb').write(b'MZ')",
            "print('BW95', psd['occupied_bw_95_mhz'], 'DC_NOTCH', psd['dc_notch_db'])",
        ])
        self.assertLess(len(script.splitlines()), 25)

        sb = self._call_tool(1, "run_sandbox_python", {
            "capture_id": cap["id"],
            "run_id": run["id"],
            "code": script,
            "timeout_seconds": 15,
        })
        self.assertTrue(sb["ok"], msg=sb)
        self.assertTrue(sb["isolated_bwrap"], msg="Expected bwrap isolation active on gpu4090")
        self.assertTrue(sb["signal_kit_mounted"])
        self.assertEqual(len(sb["exported_artifacts"]), 2)
        exported_names = {a["filename"] for a in sb["exported_artifacts"]}
        self.assertEqual(exported_names, {"ut250_psd.svg", "ut250_ac.svg"})
        # Negative control 2: .sh and .exe must be rejected from artifacts.json
        skipped_names = {s["filename"] for s in sb["skipped_exports"]}
        self.assertIn("blocked.sh", skipped_names)
        self.assertIn("blocked.exe", skipped_names)

        arts = self._call_tool(2, "list_artifacts", {"run_id": run["id"]})["artifacts"]
        art_paths = [a["path"] for a in arts]
        self.assertEqual(len(art_paths), 2)
        self.assertFalse(any(p.endswith(".sh") or p.endswith(".exe") for p in art_paths))

        for rel_path in art_paths:
            art = self._call_tool(3, "read_artifact", {"run_id": run["id"], "path": rel_path})
            self.assertIn("<svg", art["content"])
            self.assertIn("<polyline", art["content"])
            self.assertIn("</svg>", art["content"])

        # Negative control 1: network socket & host ~/.ssh access must fail inside bwrap
        neg_net = run_sandbox_python(
            "import socket\ns = socket.socket()\ns.settimeout(2)\ns.connect(('1.1.1.1', 53))\n",
            timeout_seconds=8,
        )
        self.assertFalse(neg_net["ok"], msg=neg_net)
        self.assertTrue(neg_net["isolated_bwrap"])

        neg_ssh = run_sandbox_python(
            "import pathlib\nfor p in ('/home/yeah/.ssh', '/root/.ssh', '/work/.ssh'):\n  assert not pathlib.Path(p).exists(), p\nprint('NO_SSH_OK')\n",
            timeout_seconds=8,
        )
        self.assertTrue(neg_ssh["ok"], msg=neg_ssh)
        self.assertIn("NO_SSH_OK", neg_ssh["stdout"])


if __name__ == "__main__":
    unittest.main()
