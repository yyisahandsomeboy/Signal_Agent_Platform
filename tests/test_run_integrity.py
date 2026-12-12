"""Protocol lifecycle regressions with disposable CLI fixtures and isolated SQLite."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core.registry import ProtocolRegistry
from core.storage import IdempotencyConflict, PlatformStore
from core.worker import PlatformWorker


RUNNER = """
import json, sys, os
from pathlib import Path
out = Path(os.environ['SIGNAL_RUN_DIR'])
manifest = json.loads(Path(os.environ['SIGNAL_MANIFEST']).read_text())
case = manifest['options'].get('case')
with (out / 'calls').open('a') as fh:
    fh.write(sys.argv[1] + '\\n')
if sys.argv[1] != 'receive':
    sys.exit(0)
if case == 'missing':
    sys.exit(0)
if case == 'bad_cli':
    sys.exit(2)
summary = {
    'contract_version': '1.0', 'run_id': manifest['run_id'],
    'protocol': manifest['protocol'], 'input_sha256': manifest['capture']['sha256'],
    'status': 'completed', 'metrics': {'n': 16}
}
if case in ('failed', 'partial', 'invalid'):
    summary['status'] = case
if case in ('run_id', 'protocol', 'input_sha256'):
    summary[case] = 'wrong'
if case == 'need_rate' and not manifest['options'].get('sample_rate_hz'):
    summary['status'] = 'needs_input'
    (out/'summary.json').write_text(json.dumps(summary))
    sys.exit(2)
(out/'summary.json').write_text(json.dumps(summary))
artifacts = []
if case == 'outside':
    artifacts.append({'id': 'foreign', 'path': '../other.bin', 'label': 'bad',
                      'kind': 'report', 'mime': 'application/octet-stream'})
if case != 'no_artifacts':
    (out/'artifacts.json').write_text(json.dumps({'contract_version': '1.0', 'artifacts':artifacts}))
"""


class RunIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.patch = patch("core.worker.RUNS_DIR", self.runs)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.store = PlatformStore(self.root / "test.sqlite3")
        self.source = self.root / "input.cf32"
        self.source.write_bytes(bytes(128))
        self.cap = self.store.upsert_capture(path=self.source, fmt="cf32le")
        self.pack = self.root / "packs" / "test"
        self.pack.mkdir(parents=True)
        (self.pack / "runner.py").write_text(RUNNER)
        self.commands = {stage: [sys.executable, "{pack_dir}/runner.py", stage]
                         for stage in ("receive", "research", "judge")}
        self.configure(self.commands)
        self.registry = ProtocolRegistry(self.pack.parent)
        self.worker = PlatformWorker(self.store, self.registry)

    def configure(self, commands):
        self.manifest = self.pack / "protocol.json"
        self.manifest.write_text(json.dumps({"id": "test", "commands": commands}))

    def create(self, **options):
        return self.store.create_run(capture_id=self.cap["id"], protocol="test", options=options)

    def test_refuse_invalid_stage_or_duplicate(self):
        for bad in ({"detect": ["dummy"]}, {}, {"receive": []},
                    {"receive": ["ok"], "unused": ["dummy"]}, {"receive": [None]}):
            with self.subTest(commands=bad):
                self.configure(bad)
                with self.assertRaises(ValueError):
                    self.registry.reload()
                self.assertEqual(self.registry.get("test").commands, self.commands)
        self.configure(self.commands)
        duplicate = self.pack.parent / "other"
        duplicate.mkdir()
        (duplicate / "protocol.json").write_bytes(self.manifest.read_bytes())
        with self.assertRaises(ValueError):
            self.registry.reload()

    def test_no_false_success(self):
        for bad in ("failed", "missing", "bad_cli", "run_id", "protocol", "input_sha256",
                    "invalid", "outside", "no_artifacts"):
            with self.subTest(case=bad):
                run = self.create(case=bad)
                result = self.worker.execute_run(run["id"])
                self.assertEqual(result["state"], "failed", result)
                self.assertTrue(result["error"])

    def test_partial_and_noop_optional_stages(self):
        run = self.create(case="partial")
        self.assertEqual(self.worker.execute_run(run["id"])["state"], "partial")
        self.assertEqual((self.runs / run["id"] / "calls").read_text().splitlines(),
                         ["receive", "research", "judge"])

    def test_immutable_capture_and_request(self):
        args = dict(path=self.source, fmt="cf32le", sample_rate_hz=1000000)
        second = self.store.upsert_capture(**args)
        self.assertNotEqual(self.cap["id"], second["id"])
        self.assertIsNone(self.store.get_capture(self.cap["id"])["sample_rate_hz"])
        self.assertEqual(second["id"], self.store.upsert_capture(**args)["id"])
        with self.assertRaises(ValueError):
            self.store.upsert_capture(**args, capture_id=self.cap["id"])
        one = self.store.create_run(capture_id=self.cap["id"], protocol="test", request_key="repeat")
        self.assertEqual(one["id"], self.store.create_run(
            capture_id=self.cap["id"], protocol="test", request_key="repeat")["id"])
        with self.assertRaises(IdempotencyConflict):
            self.store.create_run(capture_id=second["id"], protocol="test", request_key="repeat")

    def test_concurrent_requests_claim_only_once(self):
        run = self.create()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.worker.execute_run, [run["id"], run["id"]]))
        self.assertEqual(self.store.get_run(run["id"])["state"], "completed")
        self.assertEqual((self.runs / run["id"] / "calls").read_text().splitlines(),
                         ["receive", "research", "judge"])

    def test_opening_another_store_does_not_interrupt_jobs(self):
        run = self.create()
        self.store.transition(run["id"], state="running")
        other = PlatformStore(self.store.db_path)
        self.assertEqual(other.get_run(run["id"])["state"], "running")
        self.worker.recover_pending()
        self.assertEqual(other.get_run(run["id"])["state"], "paused")

    def test_resume_only_fills_missing_input(self):
        run = self.create(case="need_rate")
        rid = run["id"]
        self.assertEqual(self.worker.execute_run(rid)["state"], "needs_input")
        options = dict(run["options"], sample_rate_hz=1000000)
        self.store.transition(rid, state="queued", options=options)
        self.assertEqual(self.worker.execute_run(rid)["state"], "completed")
        manifest = json.loads((self.runs / rid / "manifest.json").read_text())
        self.assertEqual(manifest["effective_input"]["sample_rate_hz"], 1000000)
        self.assertEqual(manifest["effective_input"]["format"], "cf32le")

    def test_preflight_failure_persisted(self):
        run = self.create(budget_seconds="invalid")
        self.assertEqual(self.worker.execute_run(run["id"])["state"], "failed")

    def test_unmarked_pack_has_no_implicit_default(self):
        self.assertIsNone(self.registry.default_protocol_id())

    def test_stale_output_cannot_certify_a_retry(self):
        run = self.create(case="missing")
        rid = run["id"]
        folder = self.runs / rid
        folder.mkdir()
        from core.contracts import write_summary, write_artifacts
        write_summary(folder, run_id=rid, protocol="test", input_sha256=self.cap["sha256"],
                      metrics={}, status="completed")
        write_artifacts(folder, [])
        self.assertEqual(self.worker.execute_run(rid)["state"], "failed")

    def test_restart_requeues_waiting_jobs(self):
        run = self.create()
        with patch.object(self.worker, "enqueue") as enqueue:
            self.worker.recover_pending()
            enqueue.assert_called_once_with(run["id"])

    def test_resume_cannot_replace_existing_interpretation(self):
        run = self.create(case="failed", sample_rate_hz=1000000)
        rid = run["id"]
        self.assertEqual(self.worker.execute_run(rid)["state"], "failed")
        before = (self.runs / rid / "manifest.json").read_bytes()
        self.store.transition(rid, state="queued", options=dict(run["options"], sample_rate_hz=2000000))
        outcome = self.worker.execute_run(rid)
        self.assertIn("sample_rate_hz", outcome["error"])
        self.assertEqual((self.runs / rid / "manifest.json").read_bytes(), before)
