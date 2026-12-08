"""End-to-end JSON-RPC tests for the unified DSH stdio MCP gateway (`core/mcp_server.py`)."""

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core.mcp_server import PlatformMcpBridge, handle_line
from core.registry import ProtocolRegistry
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from sources.registry import SourceRegistry


class McpGatewayTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        store = PlatformStore(db_path=Path(self._tmp.name) / "mcp.sqlite3")
        svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.bridge = PlatformMcpBridge(f"http://127.0.0.1:{self.port}", allow_sandbox=True)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _rpc(self, req_id, method, params=None):
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        return handle_line(self.bridge, line)

    def test_full_dialog_workflow_via_mcp(self):
        init = self._rpc(1, "initialize", {"protocolVersion": "2025-11-25"})
        self.assertIn("result", init)

        tools = self._rpc(2, "tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        for required in ("list_protocols", "capture_snapshot", "start_run", "get_run", "run_sandbox_python", "iq_captures", "iq_start"):
            self.assertIn(required, names)

        # 1. List protocols
        protos = json.loads(self._rpc(3, "tools/call", {"name": "list_protocols", "arguments": {}})["result"]["content"][0]["text"])
        proto_ids = {p["id"] for p in protos["protocols"]}
        self.assertIn("starlink_ku", proto_ids)
        self.assertIn("generic_iq", proto_ids)

        # 2. Freeze a live snapshot via MCP
        snap = json.loads(self._rpc(4, "tools/call", {
            "name": "capture_snapshot",
            "arguments": {"source_id": "live_sdr_sim", "duration_ms": 1.0, "protocol_hint": "generic_iq"},
        })["result"]["content"][0]["text"])
        cid = snap["capture"]["id"]

        # 3. Analyze snapshot synchronously via generic_iq
        started = json.loads(self._rpc(5, "tools/call", {
            "name": "start_run",
            "arguments": {"capture_id": cid, "protocol": "generic_iq", "request_key": "mcp-e2e-1", "sync": True},
        })["result"]["content"][0]["text"])
        rid = started["run"]["id"]
        self.assertEqual(started["run"]["state"], "completed")

        # 4. Read artifacts via MCP
        arts = json.loads(self._rpc(6, "tools/call", {"name": "list_artifacts", "arguments": {"run_id": rid}})["result"]["content"][0]["text"])
        self.assertGreaterEqual(len(arts["artifacts"]), 2)

        # 5. Execute bwrap sandbox Python against the run directory
        sb = json.loads(self._rpc(7, "tools/call", {
            "name": "run_sandbox_python",
            "arguments": {"run_id": rid, "code": "import json, pathlib\nd = json.loads(pathlib.Path('/data/summary.json').read_text())\nprint('SANDBOX_PROTO', d['protocol'])\n"},
        })["result"]["content"][0]["text"])
        self.assertTrue(sb["ok"], msg=sb)
        self.assertIn("SANDBOX_PROTO generic_iq", sb["stdout"])


if __name__ == "__main__":
    unittest.main()
