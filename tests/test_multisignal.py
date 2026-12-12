"""Black-box routing, sample interpretation and evidence lifecycle regressions."""
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import numpy as np

from core.mcp_server import PlatformMcpBridge, InvalidArguments, ServiceError
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from sources.offline_file import OfflineFileSource
from sources.registry import SourceRegistry


class PlatformRoundTrip(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        sources = SourceRegistry()
        sources.offline = OfflineFileSource(extra_roots=[self.path])
        self.store = PlatformStore(self.path / "sandbox.sqlite3")
        self.service = PlatformService(store=self.store, sources=sources)
        runs = self.path / "runs"
        for where in ("core.server", "core.worker"):
            patcher = patch(where + ".RUNS_DIR", runs)
            patcher.start()
            self.addCleanup(patcher.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.service))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.mcp = PlatformMcpBridge(self.origin)
        self.file = self.path / "signal.cf32"
        samples = np.zeros(262144, dtype="<c8")
        samples[180000:190000] = .25+.25j
        samples.tofile(self.file)

    def register(self, sample_rate_hz=1000000, path=None, **kw):
        args = dict(kw, path=str(path or self.file))
        if sample_rate_hz is not None:
            args["sample_rate_hz"] = sample_rate_hz
        return self.mcp.call_tool("register_capture", args)["capture"]

    def start(self, cap, key="run", **kwargs):
        data = dict(kwargs, capture_id=cap["id"], request_key=key, sync=True)
        return self.mcp.call_tool("start_run", data)["run"]

    def test_defaults_explicit_protocol_and_comparison(self):
        cap = self.register()
        a = self.start(cap)
        self.assertEqual((a["state"], a["protocol"], a["mode"]), ("completed", "generic_iq", "explore"))
        self.assertEqual(a["summary"]["metrics"]["scanned_samples"], 262144)
        b = self.start(cap, "custom", protocol="energy_windows")
        self.assertEqual(b["summary"]["metrics"]["region_count"], 1)
        other = self.register(2000000)
        self.assertNotEqual(cap["id"], other["id"])
        newer = self.start(other, "higher")
        comparison = self.service.compare_runs(a["id"], newer["id"])
        self.assertFalse(comparison["causal_attribution_allowed"])
        self.assertIn("sample_interpretation", comparison["comparison_issues"])

    def test_sigmf_no_implicit_float_override(self):
        source = self.path / "example.sigmf-data"
        np.arange(512, dtype="<i2").tofile(source)
        meta = {"global": {"core:datatype": "ci16_le", "core:sample_rate": 1e6}}
        source.with_suffix(".sigmf-meta").write_text(json.dumps(meta))
        capture = self.register(None, source)
        self.assertEqual(capture["format"], "ci16le")
        self.assertEqual(self.start(capture)["summary"]["metrics"]["total_samples"], 256)
        with self.assertRaises(ServiceError):
            self.register(None, source, format="cf32le")
        with self.assertRaises(ServiceError):
            self.register(2000000, source)

    def test_container_and_missing_fields(self):
        raw = self.path / "a.bin"
        raw.write_bytes(self.file.read_bytes())
        run = self.start(self.register(None, raw))
        self.assertEqual(run["state"], "needs_input")
        data = {"sample_rate_hz": 1e6, "format": "cf32_le", "sync": True}
        resumed = self.mcp._request("/api/v2/runs/" + run["id"] + "/resume", data)
        self.assertEqual(resumed["run"]["state"], "completed")
        grid = self.path / "container.mat"
        grid.write_bytes(b"container")
        with self.assertRaises(ServiceError):
            self.register(None, grid)
        cap = self.register(None, grid, input_level="observed_frequency_grid", format="mat-grid")
        with self.assertRaises(ServiceError):
            self.start(cap, "incompatible", protocol="generic_iq")

    def test_state_replay_evidence_and_access(self):
        cap = self.register()
        rid = self.start(cap)["id"]
        peer = self.start(cap, "peer", protocol="energy_windows")["id"]
        alt = self.start(self.register(2000000), "other")["id"]
        first = dict(run_id=rid, expected_revision=0, request_key="one",
                     action="propose", statement="No activity")
        def record(data):
            return self.mcp.call_tool("record_investigation", data)

        a = record(first)
        self.assertEqual(a, record(first))
        update = dict(first, expected_revision=1, request_key="two", action="refute",
                      target_id=a["id"], statement="Late activity", artifact_id="energy_windows")
        with self.assertRaises(ServiceError):
            record(dict(update, evidence_run_id=alt))
        with self.assertRaises(ServiceError):
            record(dict(update, artifact_id="not_published"))
        with self.assertRaises(ServiceError):
            record(dict(update, target_id="e99"))
        updates = [dict(update, request_key=k, evidence_run_id=peer) for k in ("a", "b")]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(record, row) for row in updates]
        self.assertEqual(sum(f.exception() is None for f in futures), 1)
        self.assertEqual(sum(isinstance(f.exception(), ServiceError) for f in futures), 1)
        state = PlatformMcpBridge(self.origin).call_tool("read_investigation", {"run_id": rid})
        self.assertEqual(state["revision"], 2)
        self.assertEqual(state["hypotheses"][0]["status"], "refuted")
        self.assertEqual(len(state["experiments"][0]["evidence"]["sha256"]), 64)
        blind = PlatformMcpBridge(self.origin, blind_mode=True)
        for tool in ("read_investigation", "record_investigation", "query_code_catalog"):
            with self.assertRaises(InvalidArguments):
                blind.call_tool(tool, {})
        with self.assertRaises(ServiceError):
            self.mcp.call_tool("read_artifact", {"run_id": rid, "path": "manifest.json"})
