"""Tests for T1.3 (WP1.4): Protocol knowledge & symbol search with pre-recall blind-mode isolation (G04)."""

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

from core.knowledge import KnowledgeIndex
from core.mcp_server import PlatformMcpBridge, handle_line
from core.registry import ProtocolRegistry
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from sources.registry import SourceRegistry


class KnowledgeIsolationG04Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = KnowledgeIndex()
        cls.index.rebuild()
        # Load real MCS 5 H_sha256 from catalog solely to verify zero leakage in blind test assertions
        cat_path = PLATFORM_ROOT / "upstream" / "matlab" / "protocol_receiver" / "models" / "ar4ja_observed_mcs.json"
        cat = json.loads(cat_path.read_text(encoding="utf-8"))
        cls.mcs5_hash = next(x["H_sha256"] for x in cat["formats"] if int(x["mcs"]) == 5).lower()

    def test_g04_refine_offsets_and_crc24_precision_and_latency(self):
        # Query 1: "refineOffsets SFO ppm" -> must hit refineOffsets.m signature, line range, unit
        r1 = self.index.search("refineOffsets SFO ppm", protocol="starlink_ku", kind="all", limit=5)
        self.assertLess(r1["elapsed_ms"], 200.0)
        self.assertTrue(len(r1["results"]) >= 1)
        hit1 = r1["results"][0]
        self.assertIn("refineOffsets.m", hit1["path"])
        self.assertIn("refineOffsets", hit1["symbol"])
        self.assertGreaterEqual(hit1["line_start"], 1)
        self.assertGreaterEqual(hit1["line_end"], hit1["line_start"])
        self.assertIn("ppm", hit1["snippet"].lower())

        # Query 2: "MAC CRC-24 0x1F21C5" -> must hit CRC-24 parameter table / source within < 200ms
        r2 = self.index.search("MAC CRC-24 0x1F21C5", protocol="starlink_ku", kind="all", limit=5)
        self.assertLess(r2["elapsed_ms"], 200.0)
        self.assertTrue(len(r2["results"]) >= 1)
        combined = "\n".join(x["path"] + " " + x["snippet"] for x in r2["results"])
        self.assertIn("0x1F21C5", combined)
        self.assertTrue(
            any("MCS_PAYLOAD_HEADER_CRC" in x["path"] or "mac_layer.py" in x["path"] for x in r2["results"]),
            msg=[x["path"] for x in r2["results"]],
        )

    def test_g04_blind_mode_blocked_terms_zero_leakage_across_synonyms(self):
        blocked = ["mcs 5", "kb=4"]
        forbidden_tokens = [
            "mcs 5", "mcs5", "mcs_5", "code 5", "code5",
            "kb=4", self.mcs5_hash, self.mcs5_hash[:12],
        ]
        # Test direct query AND synonym queries (code 5, kb=4 m=512, hash prefix)
        for query in ("MCS 5 matrix", "code 5 LDPC", "kb=4 m=512 parity", self.mcs5_hash[:12]):
            res = self.index.search(query, protocol="starlink_ku", kind="all", limit=10, blocked_terms=blocked)
            self.assertLess(res["elapsed_ms"], 200.0)
            self.assertGreater(res["filtered_by_blind_policy"], 0)
            for item in res["results"]:
                blob = (
                    item["path"] + "\n" + item["symbol"] + "\n"
                    + " ".join(item.get("tags") or []) + "\n" + item["snippet"]
                ).lower()
                for bad in forbidden_tokens:
                    self.assertNotIn(
                        bad,
                        blob,
                        msg=f"LEAKAGE for query={query!r}: token {bad!r} found in {item['chunk_id']}",
                    )

    def test_g04_mcp_search_knowledge_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = PlatformStore(db_path=Path(tmp) / "g04.sqlite3")
            svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                bridge = PlatformMcpBridge(f"http://127.0.0.1:{port}", allow_sandbox=True, blind_mode=False)
                handle_line(
                    bridge,
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).encode("utf-8"),
                )
                resp = handle_line(
                    bridge,
                    json.dumps({
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "search_knowledge",
                            "arguments": {"query": "refineOffsets SFO ppm", "protocol": "starlink_ku", "limit": 3},
                        },
                    }).encode("utf-8"),
                )
                self.assertFalse(resp["result"].get("isError"), msg=resp)
                data = json.loads(resp["result"]["content"][0]["text"])
                self.assertIn("refineOffsets.m", data["results"][0]["path"])
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
