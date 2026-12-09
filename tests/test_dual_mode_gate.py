"""Tests for T1.2 (WP1.1): Dynamic protocol interactive_tools passthrough & explore/blind dual-mode gating (G01)."""

from http.server import ThreadingHTTPServer
import json
import os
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


class DualModeGateG01Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        store = PlatformStore(db_path=Path(self._tmp.name) / "g01.sqlite3")
        self.svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.svc))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _rpc(self, bridge: PlatformMcpBridge, req_id: int, method: str, params=None):
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        return handle_line(bridge, line)

    def test_g01_explore_mode_discovers_and_calls_protocol_tools(self):
        bridge = PlatformMcpBridge(self.origin, allow_sandbox=True, blind_mode=False)
        self._rpc(bridge, 1, "initialize", {"protocolVersion": "2025-11-25"})

        tools = self._rpc(bridge, 2, "tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertIn("run_sandbox_python", names)
        starlink_tools = [n for n in names if n.startswith("starlink_ku__")]
        self.assertGreaterEqual(len(starlink_tools), 2, msg=f"Expected starlink_ku__* tools, got {sorted(names)}")
        self.assertIn("starlink_ku__code_inventory_summary", names)

        # Call dynamically discovered protocol interactive tool via JSON-RPC
        call_resp = self._rpc(bridge, 3, "tools/call", {
            "name": "starlink_ku__code_inventory_summary",
            "arguments": {},
        })
        self.assertNotIn("error", call_resp)
        res = call_resp["result"]
        self.assertFalse(res.get("isError"), msg=res)
        payload = json.loads(res["content"][0]["text"])
        self.assertEqual(payload["protocol"], "starlink_ku")
        self.assertEqual(payload["frame_geometry"]["ofdm_data_cols"], 300)
        self.assertEqual(payload["frame_geometry"]["data_subcarriers_per_col"], 1004)
        self.assertGreater(payload["known_modulation_count"], 10)

    def test_g01_blind_mode_hides_and_blocks_sandbox_and_protocol_tools(self):
        old_env = os.environ.get("SIGNAL_BLIND_MODE")
        os.environ["SIGNAL_BLIND_MODE"] = "1"
        try:
            bridge = PlatformMcpBridge(self.origin, allow_sandbox=True)
            self.assertTrue(bridge.blind_mode)
            self.assertFalse(bridge.allow_sandbox)
            self._rpc(bridge, 1, "initialize", {"protocolVersion": "2025-11-25"})

            tools = self._rpc(bridge, 2, "tools/list")["result"]["tools"]
            names = {t["name"] for t in tools}
            # Both run_sandbox_python and non-blind_safe starlink_ku__* tools must disappear
            self.assertNotIn("run_sandbox_python", names)
            self.assertEqual([n for n in names if n.startswith("starlink_ku__")], [])
            # General job tools remain open
            self.assertIn("start_run", names)
            self.assertIn("get_run", names)

            # Negative control 1: forced tools/call to run_sandbox_python must return isError=True
            neg_sb = self._rpc(bridge, 3, "tools/call", {
                "name": "run_sandbox_python",
                "arguments": {"code": "print(1)"},
            })
            self.assertTrue(neg_sb["result"].get("isError"), msg=neg_sb)

            # Negative control 2: forced tools/call to hidden protocol tool must return isError=True
            neg_proto = self._rpc(bridge, 4, "tools/call", {
                "name": "starlink_ku__code_inventory_summary",
                "arguments": {},
            })
            self.assertTrue(neg_proto["result"].get("isError"), msg=neg_proto)
        finally:
            if old_env is None:
                os.environ.pop("SIGNAL_BLIND_MODE", None)
            else:
                os.environ["SIGNAL_BLIND_MODE"] = old_env


if __name__ == "__main__":
    unittest.main()
