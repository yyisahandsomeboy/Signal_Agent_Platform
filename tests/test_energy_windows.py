"""Regression checks for full-capture coverage and standalone protocol discovery."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import numpy as np

from core.registry import ProtocolRegistry
from core.signal_kit import iter_iq_blocks, scan_energy

ROOT = Path(__file__).resolve().parents[1]


class EnergyWindowTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.raw = self.root / "recording.iq"

    def run_pack(self, pack, fmt, rate=1e6, expected=0, **options):
        # Discover and execute each pack from a copy containing only that pack.
        scratch = self.root / pack
        shutil.copytree(ROOT / "protocols" / pack, scratch / "protocols" / pack)
        shutil.copytree(ROOT / "core", scratch / "core", ignore=shutil.ignore_patterns("__pycache__"))
        registry = ProtocolRegistry(scratch / "protocols")
        self.assertEqual(registry.ids(), [pack])
        cmd = registry.resolve_command(registry.get(pack), "receive")
        capture = dict(path=str(self.raw), format=fmt, sample_rate_hz=rate,
                       sha256=hashlib.sha256(self.raw.read_bytes()).hexdigest())
        manifest = scratch / "manifest.json"
        manifest.write_text(json.dumps(dict(run_id="test", protocol=pack, capture=capture, options=options)))
        out = scratch / "output"
        proc = subprocess.run([*cmd, "--manifest", str(manifest), "--out", str(out)], cwd=scratch,
                              text=True, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary["input_sha256"], capture["sha256"])
        self.assertTrue((out / "events.jsonl").is_file())
        artifacts = json.loads((out / "artifacts.json").read_text())["artifacts"]
        for item in artifacts:
            self.assertTrue((out / item["path"]).is_file())
        if expected == 0:
            self.assertEqual(summary["status"], "completed")
            self.assertIn("energy_windows", {item["id"] for item in artifacts})
        return summary

    def test_late_activity_without_other_protocol_packs(self):
        z = np.zeros(262144, dtype="<c8")
        z[180000:190000] = .25 + .25j
        z.tofile(self.raw)
        for protocol in ("generic_iq", "energy_windows"):
            with self.subTest(protocol=protocol):
                summary = self.run_pack(protocol, "cf32le")
                measurements = summary["metrics"]
                self.assertEqual(measurements["scanned_samples"], len(z))
                self.assertEqual(measurements["coverage_fraction"], 1)
                self.assertAlmostEqual(measurements["rms"], float(np.sqrt(.125 * 10000 / len(z))))
                data = summary["protocol_data"]
                self.assertEqual(data["regions"], [[180000, 190000]])
                if protocol == "generic_iq":
                    start, end = data["inspection_window"]
                    self.assertLessEqual(start, 180000)
                    self.assertGreaterEqual(end, 190000)
                    self.assertEqual(end - start, measurements["inspected_samples"])

    def test_csv_count_independent_of_inspection_limit(self):
        self.raw.write_text("I,Q\n" + "0,0\n" * 144900 + "0,0.5\n" * 100)
        summary = self.run_pack("generic_iq", "csv-iq", max_samples=1024)
        self.assertEqual(summary["metrics"]["total_samples"], 145000)
        self.assertEqual(summary["metrics"]["duration_ms"], 145.0)
        self.assertEqual(summary["metrics"]["inspected_samples"], 1024)
        self.assertEqual(summary["protocol_data"]["regions"], [[144900, 145000]])

    def test_endian_alignment_partial_tail_and_continuous_noise(self):
        expected = [[65510, 65710], [131071, 131103]]
        for fmt, dtype, amplitude in (("ci16be", ">i2", 16384), ("cf32be", ">f4", .5),
                                     ("ci16le", "<i2", 16384), ("cf32le", "<f4", .5)):
            z = np.zeros((131103, 2), dtype=dtype)
            for start, end in expected:
                z[start:end, 1] = amplitude
            z.tofile(self.raw)
            scan = scan_energy(self.raw, fmt)
            self.assertEqual(scan["regions"], expected)
            self.assertEqual(scan["strongest_region"], expected[0])
        rng = np.random.default_rng(11)
        rng.normal(size=(16384, 2)).astype("<f4").tofile(self.raw)
        self.assertEqual(scan_energy(self.raw, "cf32le")["regions"], [])

    def test_no_silent_format_default_or_invalid_payload(self):
        self.raw.write_bytes(bytes(512))
        self.assertEqual(self.run_pack("generic_iq", None, expected=2)["status"], "needs_input")
        self.assertEqual(self.run_pack("energy_windows", "ci16le", rate=None, expected=2)["status"], "needs_input")
        self.raw.write_bytes(bytes(5))
        with self.assertRaisesRegex(ValueError, "Partial complex sample"):
            list(iter_iq_blocks(self.raw, "ci16le"))
        self.raw.write_text("I,Q\n1,2\nmissing\n3,4\n")
        with self.assertRaisesRegex(ValueError, "line 3"):
            scan_energy(self.raw, "csv-iq")


if __name__ == "__main__":
    unittest.main()
