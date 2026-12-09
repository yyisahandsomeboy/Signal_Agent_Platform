"""Tests for T1.4 (WP1.3): Checkpoint-addressed fast incremental rerun (`parent_run_id + scope`)
and 3-tier comparability pre-check in `compare_runs` (G03).
"""

import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
if str(PLATFORM_ROOT) not in sys.path:
    sys.path.insert(0, str(PLATFORM_ROOT))

from core.mcp_server import PlatformMcpBridge, handle_line
from core.paths import RUNS_DIR
from core.registry import ProtocolRegistry
from core.server import PlatformService, make_handler
from core.storage import PlatformStore
from sources.registry import SourceRegistry


def _dir_snapshot(root: Path) -> dict:
    snap = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return snap


class CheckpointAndCompareG03Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._created_run_ids = []
        store = PlatformStore(db_path=Path(self._tmp.name) / "g03.sqlite3")
        self.svc = PlatformService(store=store, protocols=ProtocolRegistry(), sources=SourceRegistry())
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.svc))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.bridge = PlatformMcpBridge(f"http://127.0.0.1:{self.port}", allow_sandbox=True, blind_mode=False)
        self._rpc(0, "initialize", {"protocolVersion": "2025-11-25"})

    def tearDown(self):
        for rid in self._created_run_ids:
            shutil.rmtree(RUNS_DIR / rid, ignore_errors=True)
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _rpc(self, req_id: int, method: str, params=None):
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        return handle_line(self.bridge, line)

    def _call(self, req_id: int, name: str, arguments: dict):
        resp = self._rpc(req_id, "tools/call", {"name": name, "arguments": arguments})
        self.assertNotIn("error", resp, msg=resp)
        return resp["result"]

    def test_g03_parent_checkpoint_incremental_rerun_and_compare_runs_tiers(self):
        # Create two distinct synthetic captures for INPUT_MISMATCH negative control
        tdir = Path(self._tmp.name)
        iq_a = tdir / "cap_a.ci16le"
        iq_b = tdir / "cap_b.ci16le"
        iq_a.write_bytes(b"\x10\x00\x20\x00" * 4096)
        iq_b.write_bytes(b"\x30\x00\x40\x00" * 4096)

        cap_a = self.svc.store.upsert_capture(path=iq_a, label="capA", fmt="ci16le", sample_rate_hz=20_000_000.0)
        cap_b = self.svc.store.upsert_capture(path=iq_b, label="capB", fmt="ci16le", sample_rate_hz=20_000_000.0)

        # 1. Run generic_iq on cap_a twice -> must be COMPARABLE with delta == 0
        r_a1 = json.loads(self._call(1, "start_run", {
            "capture_id": cap_a["id"], "protocol": "generic_iq", "request_key": "g03-a1", "sync": True,
        })["content"][0]["text"])["run"]
        self._created_run_ids.append(r_a1["id"])
        r_a2 = json.loads(self._call(2, "start_run", {
            "capture_id": cap_a["id"], "protocol": "generic_iq", "request_key": "g03-a2", "sync": True,
        })["content"][0]["text"])["run"]
        self._created_run_ids.append(r_a2["id"])

        cmp_ok = json.loads(self._call(3, "compare_runs", {"run_a": r_a1["id"], "run_b": r_a2["id"]})["content"][0]["text"])
        self.assertEqual(cmp_ok["comparability"], "COMPARABLE", msg=cmp_ok)
        self.assertTrue(cmp_ok["causal_attribution_allowed"])
        self.assertGreater(len(cmp_ok["deltas"]), 0)
        self.assertTrue(all(d["delta_b_minus_a"] == 0.0 for d in cmp_ok["deltas"]))

        # 2. Negative control: INPUT_MISMATCH (different capture_id / sha256)
        r_b1 = json.loads(self._call(4, "start_run", {
            "capture_id": cap_b["id"], "protocol": "generic_iq", "request_key": "g03-b1", "sync": True,
        })["content"][0]["text"])["run"]
        self._created_run_ids.append(r_b1["id"])

        cmp_in = json.loads(self._call(5, "compare_runs", {"run_a": r_a1["id"], "run_b": r_b1["id"]})["content"][0]["text"])
        self.assertEqual(cmp_in["comparability"], "INPUT_MISMATCH")
        self.assertFalse(cmp_in["causal_attribution_allowed"])
        self.assertEqual(cmp_in["deltas"], [])

        # 3. Negative control: PARENT_INPUT_MISMATCH when parent_run_id belongs to a different capture
        bad_parent = self._call(6, "start_run", {
            "capture_id": cap_b["id"],
            "protocol": "generic_iq",
            "parent_run_id": r_a1["id"],
            "scope": {"unit": "frame_ids", "ids": ["T00"]},
            "request_key": "g03-bad-parent",
            "sync": True,
        })
        self.assertTrue(bad_parent.get("isError"), msg=bad_parent)
        self.assertIn("PARENT_INPUT_MISMATCH", bad_parent["content"][0]["text"])

    def test_g03_starlink_single_frame_checkpoint_reuse_fast_and_parent_immutable(self):
        proxy = Path(self._tmp.name) / "ut_proxy.mat"
        proxy.write_bytes(b"UT_ARCHIVE_PROXY_G03")
        cap = self.svc.store.upsert_capture(
            path=proxy, label="ut-proxy", input_level="observed_frequency_grid", fmt="mat-grid"
        )

        # Create completed parent run with 2 frames (A0001, A0002) either from /tmp/ut17_check or synthetic empty-header grids
        parent = self.svc.store.create_run(capture_id=cap["id"], protocol="starlink_ku", request_key="g03-parent-sl")
        self._created_run_ids.append(parent["id"])
        parent_dir = RUNS_DIR / parent["id"]
        ut17 = Path("/tmp/ut17_check/frames")
        use_real = ut17.is_dir() and (ut17 / "A0001" / "frontend.json").is_file() and (ut17 / "A0002" / "frontend.json").is_file()
        for fid in ("A0001", "A0002"):
            dst = parent_dir / "receiver" / "frames" / fid
            dst.mkdir(parents=True, exist_ok=True)
            if use_real:
                shutil.copyfile(ut17 / fid / "frontend.json", dst / "frontend.json")
                shutil.copyfile(ut17 / fid / "grid.cf32", dst / "grid.cf32")
            else:
                import numpy as np
                np.zeros(300 * 1004, dtype="<c8").tofile(dst / "grid.cf32")
                fake_meta = {"input_layer": "observed_frequency_grid", "frames": [{
                    "frame_id": fid, "soft_ref": "grid.cf32",
                    "first": {"accepted": False}, "second": None,
                }]}
                (dst / "frontend.json").write_text(json.dumps(fake_meta), encoding="utf-8")
        parent_summary = {
            "contract_version": "1.0",
            "run_id": parent["id"],
            "protocol": "starlink_ku",
            "status": "completed",
            "input_sha256": cap["sha256"],
            "metrics": {"frames": 2, "accepted_frames": 2, "declared_words": 100, "decoded_words": 98},
        }
        (parent_dir / "summary.json").write_text(json.dumps(parent_summary), encoding="utf-8")
        self.svc.store.transition(parent["id"], state="completed", stage="report", summary=parent_summary)

        # Snapshot parent directory mtimes & SHA-256 hashes BEFORE child incremental run
        snap_before = _dir_snapshot(parent_dir)

        # Execute scoped single-frame child rerun (`A0001` only) reusing parent's frontend checkpoint!
        t0 = time.perf_counter()
        child_res = self._call(10, "start_run", {
            "capture_id": cap["id"],
            "protocol": "starlink_ku",
            "parent_run_id": parent["id"],
            "scope": {"unit": "frame_ids", "ids": ["A0001"], "reuse_stage": "frontend_sync"},
            "request_key": "g03-child-a0001-1",
            "sync": True,
        })
        elapsed = time.perf_counter() - t0
        self.assertFalse(child_res.get("isError"), msg=child_res)
        child = json.loads(child_res["content"][0]["text"])["run"]
        self._created_run_ids.append(child["id"])

        self.assertEqual(child["state"], "completed", msg=child.get("error"))
        self.assertLess(elapsed, 5.0, msg=f"Incremental single-frame rerun took {elapsed:.2f}s (expected < 5s)")

        # Verify lineage recorded and parent directory 100% immutable (zero mtime or hash changes!)
        child_detail = json.loads(self._call(11, "get_run", {"run_id": child["id"]})["content"][0]["text"])
        self.assertEqual(child_detail["summary"]["lineage"]["parent_run_id"], parent["id"])
        self.assertGreater(len(child_detail["summary"]["lineage"]["reused_artifacts"]), 0)
        self.assertEqual(_dir_snapshot(parent_dir), snap_before)

        # Negative control: compare parent (2 frames) vs child (1 frame) -> SCOPE_OR_DENOMINATOR_MISMATCH!
        cmp_scope = json.loads(
            self._call(12, "compare_runs", {"run_a": parent["id"], "run_b": child["id"]})["content"][0]["text"]
        )
        self.assertEqual(cmp_scope["comparability"], "SCOPE_OR_DENOMINATOR_MISMATCH", msg=cmp_scope)
        self.assertFalse(cmp_scope["causal_attribution_allowed"])
        self.assertEqual(cmp_scope["deltas"], [])

        # Positive control: second child with SAME scope (A0001) -> COMPARABLE!
        child2_res = self._call(13, "start_run", {
            "capture_id": cap["id"],
            "protocol": "starlink_ku",
            "parent_run_id": parent["id"],
            "scope": {"unit": "frame_ids", "ids": ["A0001"], "reuse_stage": "frontend_sync"},
            "request_key": "g03-child-a0001-2",
            "sync": True,
        })
        child2 = json.loads(child2_res["content"][0]["text"])["run"]
        self._created_run_ids.append(child2["id"])
        cmp_same = json.loads(
            self._call(14, "compare_runs", {"run_a": child["id"], "run_b": child2["id"]})["content"][0]["text"]
        )
        self.assertEqual(cmp_same["comparability"], "COMPARABLE", msg=cmp_same)
        self.assertTrue(cmp_same["causal_attribution_allowed"])
        self.assertGreater(len(cmp_same["deltas"]), 0)


if __name__ == "__main__":
    unittest.main()
