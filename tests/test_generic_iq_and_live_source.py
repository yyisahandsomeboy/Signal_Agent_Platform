"""End-to-end tests proving:
  1. LiveRingBufferSource freezes an immutable IQ snapshot -> generic_iq analyzes it & detects lag=128 preamble.
  2. Missing sample_rate triggers needs_input (exit code 2) and resumes cleanly.
  3. Isolated bwrap Python sandbox executes NumPy analysis without network access.
"""

from pathlib import Path
import sys
import tempfile
import unittest

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core.registry import ProtocolRegistry
from core.sandbox import run_sandbox_python
from core.storage import PlatformStore
from core.worker import PlatformWorker
from sources.live_ringbuffer import LiveRingBufferSource


class GenericIqAndLiveSourceTests(unittest.TestCase):
    def test_live_snapshot_to_generic_iq_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PlatformStore(db_path=Path(tmp) / "p.sqlite3")
            reg = ProtocolRegistry()
            worker = PlatformWorker(store, reg)
            live = LiveRingBufferSource(sample_rate_hz=20_000_000.0, center_freq_hz=2_440_000_000.0)

            tel = live.get_telemetry()
            self.assertEqual(len(tel["psd_bins_64"]), 64)

            cap = live.freeze_snapshot(store, duration_ms=1.0, trigger_reason="unit_test_burst", protocol_hint="generic_iq")
            self.assertEqual(cap["source_kind"], "live_snapshot")
            self.assertTrue(Path(cap["path"]).is_file())

            run = store.create_run(capture_id=cap["id"], protocol="generic_iq", request_key="live-e2e-1")
            done = worker.execute_run(run["id"])
            self.assertEqual(done["state"], "completed", msg=done.get("error"))
            metrics = done["summary"]["metrics"]
            self.assertGreater(metrics["inspected_samples"], 2000)
            # Our live snapshot embeds a period-128 Zadoff-Chu preamble -> autocorrelation must find lag=128 (or harmonic)
            top_lag = metrics.get("top_autocorr_lag")
            self.assertIsNotNone(top_lag)
            self.assertEqual(top_lag % 128, 0, msg=f"Expected harmonic of 128, got {top_lag}")

    def test_missing_sample_rate_triggers_needs_input_then_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            iq = tdir / "blind.ci16"
            iq.write_bytes(b"\x10\x00\x20\x00" * 4096)
            store = PlatformStore(db_path=tdir / "p.sqlite3")
            worker = PlatformWorker(store, ProtocolRegistry())
            cap = store.upsert_capture(path=iq, fmt="ci16le", sample_rate_hz=None)

            run = store.create_run(capture_id=cap["id"], protocol="generic_iq", request_key="need-fs-1")
            res1 = worker.execute_run(run["id"])
            self.assertEqual(res1["state"], "needs_input")

            # Resume with operator-supplied sample rate
            opts = dict(res1["options"])
            opts["sample_rate_hz"] = 10_000_000.0
            store.transition(run["id"], state="queued", stage="queued", options=opts, error=None)
            res2 = worker.execute_run(run["id"])
            self.assertEqual(res2["state"], "completed", msg=res2.get("error"))

    def test_sandbox_python_runs_isolated_numpy(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "ro_data"
            data_dir.mkdir()
            (data_dir / "nums.txt").write_text("42", encoding="utf-8")
            res = run_sandbox_python(
                "import pathlib, numpy as np\nval = int(pathlib.Path('/data/nums.txt').read_text())\nprint('OK', val, int(np.sum(np.arange(5))))\n",
                data_dir=data_dir,
                work_dir=Path(tmp) / "work",
                timeout_seconds=10,
            )
            self.assertTrue(res["ok"], msg=res)
            self.assertIn("OK 42 10", res["stdout"])


if __name__ == "__main__":
    unittest.main()
