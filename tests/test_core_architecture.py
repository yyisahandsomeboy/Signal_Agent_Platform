"""Unit tests for core decoupling red-line, ProtocolRegistry, PlatformStore, and 3-file contracts."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core.contracts import parse_simple_yaml
from core.registry import ProtocolNotFound, ProtocolRegistry
from core.storage import IdempotencyConflict, PlatformStore


class CoreArchitectureTests(unittest.TestCase):
    def test_decoupling_redline_script_passes(self):
        proc = subprocess.run(
            [sys.executable, str(PLATFORM_ROOT / "scripts" / "check_decoupling.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

    def test_protocol_registry_discovers_both_packs_and_skips_template(self):
        reg = ProtocolRegistry()
        ids = reg.ids()
        self.assertIn("starlink_ku", ids)
        self.assertIn("generic_iq", ids)
        self.assertNotIn("_template", ids)
        self.assertEqual(reg.default_protocol_id(), "generic_iq")
        self.assertIn("energy_windows", ids)
        with self.assertRaises(ProtocolNotFound):
            reg.get("nonexistent_protocol")

    def test_storage_idempotency_and_realtime_capture_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            iq = tdir / "sample.cf32"
            iq.write_bytes(b"\x00" * 1024)
            store = PlatformStore(db_path=tdir / "test.sqlite3")
            cap = store.upsert_capture(
                path=iq,
                label="live-burst-test",
                sample_rate_hz=20e6,
                fmt="cf32le",
                source_kind="live_snapshot",
                source_id="usrp-ch0",
                rf_meta={"center_freq_hz": 2440e6, "rf_gain_db": 30.0},
                trigger_meta={"reason": "energy_burst"},
                protocol_hint="generic_iq",
            )
            self.assertEqual(cap["source_kind"], "live_snapshot")
            self.assertEqual(cap["rf_meta"]["center_freq_hz"], 2440e6)

            r1 = store.create_run(capture_id=cap["id"], protocol="generic_iq", request_key="k-1")
            r2 = store.create_run(capture_id=cap["id"], protocol="generic_iq", request_key="k-1")
            self.assertEqual(r1["id"], r2["id"])
            with self.assertRaises(IdempotencyConflict):
                store.create_run(capture_id=cap["id"], protocol="starlink_ku", request_key="k-1")

    def test_yaml_parser_handles_nested_manifests(self):
        doc = parse_simple_yaml("id: demo\ncommands:\n  receive: [\"a\", \"b\"]\nmetadata:\n  is_default: true\n")
        self.assertEqual(doc["id"], "demo")
        self.assertEqual(doc["commands"]["receive"], ["a", "b"])
        self.assertTrue(doc["metadata"]["is_default"])


if __name__ == "__main__":
    unittest.main()
