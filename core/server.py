"""Protocol-agnostic loopback HTTP REST server for Signal_Agent_Platform.

Exposes:
  - /api/v2/protocols, /api/v2/sources, /api/v2/captures, /api/v2/runs, /api/v2/sandbox/python
  - Backward-compatible /api/iq/* aliases bound to ProtocolRegistry.default_protocol_id()
Contains ZERO protocol-specific identifiers.
"""

import argparse
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from .contracts import read_artifacts, read_events, read_json_optional
from .paths import PLATFORM_ROOT, RUNS_DIR
from .routing import choose_pack, validate_input, comparison_issues
from .investigation import Investigation, ensure_exploration
from .code_catalog import query_catalog
from .registry import ProtocolNotFound, ProtocolRegistry, ProtocolToolError
from .knowledge import search_knowledge
from .sandbox import run_sandbox_python
from .storage import IdempotencyConflict, PlatformStore, RunStateConflict, sha256_file
from sources.registry import SourceRegistry


class PlatformService:
    def __init__(
        self,
        store: Optional[PlatformStore] = None,
        protocols: Optional[ProtocolRegistry] = None,
        sources: Optional[SourceRegistry] = None,
    ):
        self.store = store or PlatformStore()
        self.protocols = protocols or ProtocolRegistry()
        self.sources = sources or SourceRegistry()
        self.investigation = Investigation(self)
        from .worker import PlatformWorker
        import threading
        self.worker = PlatformWorker(self.store, self.protocols)
        if store is None:
            threading.Thread(target=self._bootstrap_known_local_captures, daemon=True, name="capture-bootstrap").start()

    def _bootstrap_known_local_captures(self) -> None:
        """Only associate bundled metadata with the exact provisioned captures."""
        catalog = PLATFORM_ROOT / "sources" / "builtin_captures.json"
        known = {(c["path"], c["sha256"]) for c in self.store.list_captures(limit=500)}
        for item in read_json_optional(catalog, []):
            path = (PLATFORM_ROOT / item["path"]).resolve()
            if (str(path), item["sha256"]) in known or not path.is_file():
                continue
            try:
                if sha256_file(path) != item["sha256"]:
                    logging.warning("Skipping changed capture %s", path.name)
                    continue
                self.sources.offline.register_file(
                    self.store, path=str(path), label=path.stem, fmt=item["format"],
                    input_level=item["input_level"], sample_rate_hz=item.get("sample_rate_hz"),
                )
            except (OSError, ValueError) as exc:
                logging.warning("Capture registration failed for %s: %s", path.name, exc)

    def _safe_artifact_path(self, run_id: str, rel_path: str) -> Path:
        if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
            raise ValueError("Invalid artifact path")
        parts = rel_path.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise ValueError("Invalid artifact path segment")
        # Block access to private judge or state internals
        if any(p in ("judge", "state", "private-policy.json") for p in parts):
            raise PermissionError("Artifact path is restricted")
        if not self.store.get_run(run_id):
            raise KeyError("Unknown run")
        run_dir = (RUNS_DIR / run_id).resolve()
        if not any(item.get("path") == rel_path for item in read_artifacts(run_dir)):
            raise PermissionError("Only published artifacts may be downloaded")
        target = (run_dir / rel_path).resolve()
        if not target.is_relative_to(run_dir) or not target.is_file():
            raise FileNotFoundError(f"Artifact not found: {rel_path}")
        return target

    def run_detail(self, run_id: str) -> Dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(f"Unknown run_id: {run_id}")
        cap = self.store.get_capture(run["capture_id"])
        run_dir = RUNS_DIR / run_id
        manifest = read_json_optional(run_dir / "manifest.json", {})
        if manifest.get("run_id") == run_id:
            cap = manifest.get("capture") or cap
            run["protocol_version"] = manifest.get("protocol_version")
            run["route_source"] = manifest.get("route_source")
        summary = read_json_optional(run_dir / "summary.json", run.get("summary") or {})
        disk_events = read_events(run_dir, limit=200)
        db_events = self.store.get_run_events(run_id, limit=100)
        artifacts = read_artifacts(run_dir)
        return {
            "run": run,
            "capture": cap,
            "summary": summary,
            "events": disk_events if disk_events else db_events,
            "artifacts": artifacts,
        }

    def compare_runs(self, run_a_id: str, run_b_id: str) -> Dict[str, Any]:
        """Pairwise run comparison with 3-tier comparability pre-check."""
        da = self.run_detail(run_a_id)
        db = self.run_detail(run_b_id)
        ra, rb = da["run"], db["run"]
        ca, cb = da["capture"] or {}, db["capture"] or {}
        sa, sb = da["summary"] or {}, db["summary"] or {}
        ma = dict(sa.get("metrics") or {})
        mb = dict(sb.get("metrics") or {})

        sha_a = sa.get("input_sha256") or ca.get("sha256")
        sha_b = sb.get("input_sha256") or cb.get("sha256")
        scope_a = ra.get("scope") or (sa.get("lineage") or {}).get("scope")
        scope_b = rb.get("scope") or (sb.get("lineage") or {}).get("scope")

        base_resp: Dict[str, Any] = {
            "run_a": run_a_id,
            "run_b": run_b_id,
            "protocol_a": ra["protocol"],
            "protocol_b": rb["protocol"],
            "input_sha256_a": sha_a,
            "input_sha256_b": sha_b,
            "scope_a": scope_a,
            "scope_b": scope_b,
            "metrics_a": ma,
            "metrics_b": mb,
            "deltas": [],
        }

        # Tier 1: Input fingerprint check
        if sha_a != sha_b:
            base_resp["comparability"] = "INPUT_MISMATCH"
            base_resp["causal_attribution_allowed"] = False
            base_resp["reason"] = "两次运行对应的输入原件 SHA-256 不同，禁止直接做差。"
            return base_resp

        # Tier 2: Protocol check
        if ra["protocol"] != rb["protocol"]:
            base_resp["comparability"] = "PROTOCOL_MISMATCH"
            base_resp["causal_attribution_allowed"] = False
            base_resp["reason"] = "两次运行使用的协议包不同，不可直接比较指标。"
            return base_resp

        # Tier 3: Scope and denominator check
        def _norm_scope(sc: Any) -> Any:
            if not sc:
                return None
            return {
                "unit": sc.get("unit"),
                "ids": sorted(str(x) for x in (sc.get("ids") or [])),
            }

        denom_keys = ("frames", "accepted_frames", "declared_words", "total_samples", "inspected_samples")
        issues = comparison_issues(da, db)
        base_resp["comparison_issues"] = issues
        denom_diffs = []
        for k in denom_keys:
            if ma.get(k) != mb.get(k):
                denom_diffs.append({"metric": k, "run_a": ma.get(k), "run_b": mb.get(k)})

        if _norm_scope(scope_a) != _norm_scope(scope_b) or denom_diffs or issues:
            base_resp["comparability"] = "SCOPE_OR_DENOMINATOR_MISMATCH"
            base_resp["causal_attribution_allowed"] = False
            base_resp["denominator_mismatches"] = denom_diffs
            base_resp["reason"] = "采样解释、覆盖、版本或统计分母不一致，或缺少可比证据。"
            return base_resp

        # Comparable: compute deltas for all shared numeric metrics
        deltas = []
        for k in sorted(set(ma.keys()) & set(mb.keys())):
            va, vb = ma[k], mb[k]
            if isinstance(va, bool) or isinstance(vb, bool):
                continue
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                deltas.append({
                    "metric": k,
                    "run_a": va,
                    "run_b": vb,
                    "delta_b_minus_a": round(float(vb) - float(va), 6),
                })

        base_resp["comparability"] = "COMPARABLE"
        base_resp["causal_attribution_allowed"] = True
        base_resp["reason"] = "同输入、同协议、同范围与同分母，可直接对比差值。"
        base_resp["deltas"] = deltas
        return base_resp


def make_handler(svc: PlatformService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            if n > 2_000_000:
                raise ValueError("Payload too large")
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            q1 = lambda k, d=None: (qs.get(k) or [d])[0]

            try:
                if path in ("/api/health", "/api/v2/health"):
                    self._send_json({
                        "status": "ok",
                        "service": "signal-agent-platform",
                        "protocols": svc.protocols.ids(),
                        "sources": [s["source_id"] for s in svc.sources.list_sources()],
                    })
                    return

                # --- Protocols ---
                if path == "/api/v2/protocols":
                    self._send_json({
                        "default_protocol": svc.protocols.default_protocol_id(),
                        "protocols": svc.protocols.list_protocols(),
                    })
                    return
                if path == "/api/v2/protocols/tools":
                    blind = (os.environ.get("SIGNAL_BLIND_MODE") == "1") or (q1("blind_mode") == "1")
                    self._send_json({
                        "blind_mode": blind,
                        "tools": svc.protocols.list_all_interactive_tools(blind_mode=blind),
                    })
                    return
                if path.startswith("/api/v2/protocols/") and path.endswith("/skill"):
                    pid = unquote(path.split("/")[4])
                    spec = svc.protocols.get(pid)
                    text = Path(spec.skill_path).read_text(encoding="utf-8") if spec.skill_path else ""
                    self._send_json({"protocol": pid, "skill": text})
                    return

                # --- Sources ---
                if path == "/api/v2/sources":
                    self._send_json({"sources": svc.sources.list_sources()})
                    return
                if path.startswith("/api/v2/sources/"):
                    parts = path.split("/")
                    sid = unquote(parts[4])
                    src = svc.sources.get(sid)
                    if len(parts) == 5 or parts[5] == "status":
                        self._send_json(src.get_status())
                        return
                    if parts[5] == "telemetry":
                        self._send_json(src.get_telemetry())
                        return

                # --- Captures (v2 + legacy /api/iq/captures alias) ---
                if path in ("/api/v2/captures", "/api/iq/captures"):
                    self._send_json({"captures": svc.store.list_captures()})
                    return

                # --- Runs (v2 + legacy /api/iq/runs alias) ---
                if path == "/api/v2/runs/compare":
                    ra = q1("run_a") or ""
                    rb = q1("run_b") or ""
                    if not ra or not rb:
                        raise ValueError("run_a and run_b query parameters are required")
                    self._send_json(svc.compare_runs(ra, rb))
                    return

                if path in ("/api/v2/runs", "/api/iq/runs"):
                    proto = q1("protocol")
                    self._send_json({"runs": svc.store.list_runs(protocol=proto)})
                    return

                if path.startswith("/api/v2/runs/") or path.startswith("/api/iq/runs/"):
                    parts = path.split("/")
                    # /api/v2/runs/<id>[/sub]
                    rid = unquote(parts[4])
                    sub = parts[5] if len(parts) > 5 else None
                    if sub is None:
                        self._send_json(svc.run_detail(rid))
                        return
                    if sub == "investigation":
                        if q1("blind_mode") == "1":
                            raise PermissionError("Unavailable in blind mode")
                        self._send_json(svc.investigation.read(rid))
                        return
                    if sub == "report":
                        self._send_json(svc.run_detail(rid))
                        return
                    if sub == "artifacts":
                        detail = svc.run_detail(rid)
                        self._send_json({"run_id": rid, "artifacts": detail["artifacts"]})
                        return
                    if sub == "artifact":
                        rel = q1("path") or ""
                        target = svc._safe_artifact_path(rid, rel)
                        data = target.read_bytes()
                        ctype, _ = mimetypes.guess_type(str(target))
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", ctype or "application/octet-stream")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(data)
                        return

                self._send_json({"error": f"Not found: {path}"}, status=404)
            except (KeyError, ProtocolNotFound, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=404)
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, status=403)
            except (ValueError, ProtocolToolError) as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path.rstrip("/")
            try:
                body = self._read_json()

                # --- Register offline capture ---
                if path in ("/api/v2/captures", "/api/iq/captures"):
                    cap = svc.sources.offline.register_file(
                        svc.store,
                        path=str(body.get("path") or ""),
                        label=body.get("label"),
                        sample_rate_hz=body.get("sample_rate_hz"),
                        fmt=body.get("format"),
                        input_level=body.get("input_level"),
                        protocol_hint=body.get("protocol_hint"),
                        rf_meta=body.get("rf_meta"),
                    )
                    self._send_json({"capture": cap}, status=201)
                    return

                # --- Live source configure & freeze snapshot ---
                if path.startswith("/api/v2/sources/"):
                    parts = path.split("/")
                    sid = unquote(parts[4])
                    action = parts[5] if len(parts) > 5 else ""
                    src = svc.sources.get(sid)
                    if action == "configure":
                        self._send_json({"status": src.configure(body)})
                        return
                    if action == "snapshot":
                        cap = src.freeze_snapshot(
                            svc.store,
                            duration_ms=float(body.get("duration_ms") or 2.0),
                            trigger_reason=str(body.get("trigger_reason") or "operator_manual"),
                            label=body.get("label"),
                            protocol_hint=body.get("protocol_hint"),
                        )
                        self._send_json({"capture": cap}, status=201)
                        return

                # --- Compare two runs (3-tier comparability pre-check) ---
                if path == "/api/v2/runs/compare":
                    ra = str(body.get("run_a") or "").strip()
                    rb = str(body.get("run_b") or "").strip()
                    if not ra or not rb:
                        raise ValueError("run_a and run_b are required")
                    self._send_json(svc.compare_runs(ra, rb))
                    return

                # --- Start analysis run ---
                if path in ("/api/v2/runs", "/api/iq/runs"):
                    cid = str(body.get("capture_id") or "")
                    cap = svc.store.get_capture(cid)
                    if not cap:
                        raise KeyError(f"Unknown capture_id: {cid}")
                    spec, route_source = choose_pack(svc.protocols, cap, body.get("protocol"))
                    options = dict(body.get("options") or {})
                    for k in ("sample_rate_hz", "format", "budget_seconds", "enable_research", "skip_research", "skip_judge", "limit", "workers"):
                        if k in body and body[k] is not None:
                            options[k] = body[k]
                    options["route_source"] = route_source
                    validate_input(spec, cap, options)
                    run = svc.store.create_run(
                        capture_id=cid,
                        protocol=spec.id,
                        mode=str(body.get("mode") or spec.default_mode),
                        options=options,
                        request_key=body.get("request_key"),
                        parent_run_id=body.get("parent_run_id"),
                        scope=body.get("scope"),
                    )
                    if run["state"] == "queued":
                        if body.get("sync"):
                            run = svc.worker.execute_run(run["id"])
                        else:
                            svc.worker.enqueue(run["id"])
                    self._send_json({"run": run}, status=200 if body.get("sync") else 202)
                    return

                # --- Run lifecycle: cancel / resume ---
                if path.startswith("/api/v2/runs/") or path.startswith("/api/iq/runs/"):
                    parts = path.split("/")
                    rid = unquote(parts[4])
                    op = parts[5] if len(parts) > 5 else ""
                    run = svc.store.get_run(rid)
                    if not run:
                        raise KeyError(f"Unknown run_id: {rid}")
                    if op == "investigation":
                        if body.get("blind_mode"):
                            raise PermissionError("Unavailable in blind mode")
                        self._send_json(svc.investigation.append(rid, body))
                        return
                    if op == "cancel":
                        if run["state"] not in {"queued", "running", "paused", "needs_input", "cancelled"}:
                            raise ValueError("Finished runs cannot be cancelled")
                        updated = svc.store.transition(
                            rid, state="cancelled", stage="cancelled", message="已请求取消",
                            expected_states=("queued", "running", "paused", "needs_input", "cancelled"),
                        )
                        self._send_json({"run": updated})
                        return
                    if op == "resume":
                        if run["state"] not in {"paused", "needs_input", "failed", "cancelled"}:
                            raise ValueError("This run is not resumable")
                        opts = dict(run["options"] or {})
                        for k in ("sample_rate_hz", "format", "budget_seconds"):
                            if k in body and body[k] is not None:
                                opts[k] = body[k]
                        validate_input(svc.protocols.get(run["protocol"]), svc.store.get_capture(run["capture_id"]), opts)
                        updated = svc.store.transition(
                            rid, state="queued", stage="queued", message="已补充参数并重新入队", options=opts,
                            expected_states=("paused", "needs_input", "failed", "cancelled"),
                        )
                        if body.get("sync"):
                            updated = svc.worker.execute_run(rid)
                        else:
                            svc.worker.enqueue(rid)
                        self._send_json({"run": updated})
                        return

                if path == "/api/v2/catalog/query":
                    ensure_exploration()
                    if body.get("blind_mode"):
                        raise PermissionError("Catalogue unavailable in blind mode")
                    self._send_json(query_catalog(body))
                    return

                # --- Dynamic protocol interactive tool invocation ---
                if path.startswith("/api/v2/protocols/") and "/tools/" in path:
                    parts = path.split("/")
                    if len(parts) >= 7 and parts[5] == "tools":
                        pid = unquote(parts[4])
                        tname = unquote(parts[6])
                        blind = (os.environ.get("SIGNAL_BLIND_MODE") == "1") or bool(body.get("blind_mode"))
                        args = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
                        res = svc.protocols.call_interactive_tool(
                            pid, tname, args, blind_mode=blind, db_path=svc.store.db_path
                        )
                        self._send_json(res)
                        return

                # --- Knowledge & source symbol search (with blind-mode blocked_terms pre-filter) ---
                if path == "/api/v2/knowledge/search":
                    q = str(body.get("query") or "").strip()
                    if not q:
                        raise ValueError("query is required")
                    blocked = list(body.get("blocked_terms") or [])
                    if os.environ.get("SIGNAL_BLIND_MODE") == "1" or bool(body.get("blind_mode")):
                        env_b = [x.strip() for x in os.environ.get("SIGNAL_BLIND_BLOCKED_TERMS", "").split(",") if x.strip()]
                        blocked.extend(env_b)
                    res = search_knowledge(
                        q,
                        protocol=body.get("protocol"),
                        kind=str(body.get("kind") or "all"),
                        limit=int(body.get("limit") or 5),
                        blocked_terms=blocked if blocked else None,
                    )
                    self._send_json(res)
                    return

                if path == "/api/v2/sandbox/python":
                    if os.environ.get("SIGNAL_BLIND_MODE") == "1" or bool(body.get("blind_mode")):
                        raise PermissionError("Sandbox execution is disabled in blind mode")
                    data_dir = None
                    run_id_arg = str(body["run_id"]) if body.get("run_id") else None
                    if run_id_arg:
                        bound = svc.store.get_run(run_id_arg)
                        if not bound:
                            raise KeyError("Unknown sandbox run")
                        ensure_exploration(bound)
                        if body.get("capture_id") and bound["capture_id"] != body["capture_id"]:
                            raise ValueError("Sandbox capture does not match run")
                    if body.get("capture_id"):
                        cap = svc.store.get_capture(str(body["capture_id"]))
                        if cap:
                            data_dir = Path(cap["path"]).resolve().parent
                    elif run_id_arg:
                        candidate = (RUNS_DIR / run_id_arg).resolve()
                        if candidate.is_dir():
                            data_dir = candidate
                    res = run_sandbox_python(
                        str(body.get("code") or ""),
                        data_dir=data_dir,
                        run_id=run_id_arg,
                        timeout_seconds=min(30, max(3, int(body.get("timeout_seconds") or 15))),
                    )
                    self._send_json(res)
                    return

                self._send_json({"error": f"Not found: {path}"}, status=404)
            except (IdempotencyConflict, RunStateConflict) as exc:
                self._send_json({"error": str(exc)}, status=409)
            except (KeyError, ProtocolNotFound, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=404)
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, status=403)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Signal_Agent_Platform Loopback REST Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()

    svc = PlatformService()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(svc))
    svc.worker.recover_pending()
    print(f"Signal_Agent_Platform listening on http://{args.host}:{args.port} (root={PLATFORM_ROOT})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
