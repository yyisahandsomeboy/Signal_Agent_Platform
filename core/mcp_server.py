"""Unified stdio MCP Gateway for DeepSeek Harness (strictly protocol-agnostic).

Exposes:
  - Protocol discovery & domain skills: list_protocols, get_protocol_skill
  - Dynamic protocol interactive tools: <protocol_id>__<tool_name> (via protocol.yaml interactive_tools)
  - Dual-mode hard gating: default explore mode vs SIGNAL_BLIND_MODE=1 blind mode
  - Signal sources & live snapshots: list_sources, source_status, source_telemetry, capture_snapshot
  - Captures & runs: list_captures, register_capture, start_run, list_runs, get_run, resume_run, cancel_run
  - Artifacts & exploration sandbox: list_artifacts, read_artifact, run_sandbox_python
  - Backward-compatible aliases: iq_captures, iq_start, iq_runs, iq_evidence
"""

import argparse
from datetime import datetime, timezone
import json
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ID_RE = r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}$"
ID_SCHEMA = {"type": "string", "pattern": ID_RE}
API_LIMIT = 8 * 1024 * 1024


def _tool(name: str, description: str, properties: Dict[str, Any], required: List[str] = ()):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


def build_tools(allow_sandbox: bool = True, *, allow_exploration: bool = True) -> List[Dict[str, Any]]:
    tools = [
        _tool("list_protocols", "列出当前平台已安装的全部协议积木包及其支持的输入层级与阶段。", {}),
        _tool("get_protocol_skill", "读取指定协议包的领域分析规范与口径说明 (SKILL.md)。", {"protocol": ID_SCHEMA}, ["protocol"]),
        _tool("list_sources", "列出全部信号源（离线目录源及实时接收机源）及其状态。", {}),
        _tool("source_status", "查询指定信号源的在线状态、采样率、中心频率、增益与缓冲信息。", {"source_id": ID_SCHEMA}, ["source_id"]),
        _tool("source_telemetry", "读取实时信号源的快通道低速遥测（降采样 PSD、噪底、SNR 与突发触发状态）。", {"source_id": ID_SCHEMA}, ["source_id"]),
        _tool("capture_snapshot", "从实时信号源的环形缓冲区冻结一段不可变 IQ 快照并自动登记为新采集，返回 capture_id。", {
            "source_id": ID_SCHEMA,
            "duration_ms": {"type": "number", "exclusiveMinimum": 0},
            "trigger_reason": {"type": "string", "maxLength": 120},
            "label": {"type": "string", "maxLength": 120},
            "protocol_hint": ID_SCHEMA,
        }, ["source_id"]),
        _tool("list_captures", "列出已登记的离线采集与实时冻结快照及其射频元数据。", {}),
        _tool("register_capture", "按允许目录路径登记一份新的离线信号采集文件。", {
            "path": {"type": "string", "minLength": 1, "maxLength": 400},
            "label": {"type": "string", "maxLength": 120},
            "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
            "format": {"type": "string", "maxLength": 32},
            "protocol_hint": ID_SCHEMA,
            "input_level": ID_SCHEMA,
        }, ["path"]),
        _tool("start_run", "对指定采集发起分析作业。可指定 protocol、parent_run_id 与 scope 进行检查点局部增量重跑，支持幂等 request_key。", {
            "capture_id": ID_SCHEMA,
            "protocol": ID_SCHEMA,
            "request_key": ID_SCHEMA,
            "parent_run_id": ID_SCHEMA,
            "scope": {"type": "object"},
            "options": {"type": "object"},
            "mode": {"type": "string", "enum": ["standard", "explore"]},
            "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
            "format": {"type": "string", "maxLength": 32},
            "budget_seconds": {"type": "integer", "minimum": 1},
            "enable_research": {"type": "boolean"},
            "sync": {"type": "boolean"},
        }, ["capture_id", "request_key"]),
        _tool("compare_runs", "对两次运行执行三层可比性前置校验（输入指纹/协议/范围与分母），同口径时输出共同指标差值表。", {
            "run_a": ID_SCHEMA,
            "run_b": ID_SCHEMA,
        }, ["run_a", "run_b"]),
        _tool("list_runs", "列出历史与进行中的分析作业，可按 protocol 过滤。", {"protocol": ID_SCHEMA}),
        _tool("get_run", "查询指定作业的运行状态、通用指标摘要、协议扩展数据、阶段事件与产物列表。", {"run_id": ID_SCHEMA}, ["run_id"]),
        _tool("resume_run", "补充缺失的采样率/格式或追加预算，恢复处于 needs_input/paused 状态的作业。", {
            "run_id": ID_SCHEMA,
            "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
            "format": {"type": "string", "maxLength": 32},
            "budget_seconds": {"type": "integer", "minimum": 1},
        }, ["run_id"]),
        _tool("cancel_run", "取消正在排队或运行的作业并保留已提交工件。", {"run_id": ID_SCHEMA}, ["run_id"]),
        _tool("list_artifacts", "列出指定作业产出的公开报告、图谱与二进制产物。", {"run_id": ID_SCHEMA}, ["run_id"]),
        _tool("read_artifact", "按相对路径读取指定作业的文本/JSON/SVG 产物内容（截断保护）。", {
            "run_id": ID_SCHEMA,
            "path": {"type": "string", "minLength": 1, "maxLength": 240},
        }, ["run_id", "path"]),
        _tool("search_knowledge", "在协议知识库与源码符号索引中按关键词精确检索文档段落、函数签名与行号区间（盲测态自动先过滤封存等价族再召回）。", {
            "query": {"type": "string", "minLength": 1, "maxLength": 240},
            "protocol": ID_SCHEMA,
            "kind": {"type": "string", "enum": ["all", "code", "doc"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "blocked_terms": {"type": "array", "items": {"type": "string", "maxLength": 120}},
        }, ["query"]),
        _tool("iq_captures", "[兼容别名] 列出已登记的离线与实时信号采集。", {}),
        _tool("iq_runs", "[兼容别名] 列出分析运行与状态。", {}),
        _tool("iq_start", "[兼容别名] 使用默认协议或指定 protocol 启动采集分析。", {
            "capture_id": ID_SCHEMA,
            "request_key": ID_SCHEMA,
            "protocol": ID_SCHEMA,
            "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
            "format": {"type": "string", "maxLength": 32},
        }, ["capture_id", "request_key"]),
        _tool("iq_evidence", "[兼容别名] 查询指定作业的摘要、事件与产物证据。", {
            "run_id": ID_SCHEMA,
            "frame": {"type": "string", "maxLength": 80},
        }, ["run_id"]),
    ]
    if allow_exploration:
        tools.extend([
            _tool("read_investigation", "读取本次运行的观测、假设、反例和待查问题；revision 用于下一次提交。", {
                "run_id": ID_SCHEMA,
            }, ["run_id"]),
            _tool("record_investigation", "逐条记录假设、问题或实验。实验、支持、反驳和回答必须引用实测 metric 或 artifact_id（取 list_artifacts 的 id，区别于文件路径）；target_id 指向原假设或问题。", {
                "run_id": ID_SCHEMA, "expected_revision": {"type": "integer", "minimum": 0},
                "request_key": ID_SCHEMA, "statement": {"type": "string", "maxLength": 1200},
                "action": {"type": "string", "enum": ["propose", "experiment", "support", "refute", "question", "resolve"]},
                "target_id": ID_SCHEMA, "metric": ID_SCHEMA, "artifact_id": ID_SCHEMA,
                "evidence_run_id": ID_SCHEMA,
            }, ["run_id", "expected_revision", "request_key", "statement", "action"]),
            _tool("query_code_catalog", "按发送长度查询编码候选和来源，候选需另用观测验证。", {
                "n": {"type": "integer", "minimum": 1}, "k": {"type": "integer", "minimum": 1},
                "family": ID_SCHEMA,
            }, ["n"]),
        ])
    if allow_sandbox:
        tools.append(_tool(
            "run_sandbox_python",
            "在断网、无凭据、只读挂载的 bwrap 沙箱中执行短 Python 分析脚本（内置 NumPy 与 `import signal_kit as sk`）。"
            "可传 capture_id / run_id 挂载 /data，写入 `/work/exports/` 的白名单产物自动归档进 artifacts.json。",
            {
                "code": {"type": "string", "minLength": 1, "maxLength": 32000},
                "run_id": ID_SCHEMA,
                "capture_id": ID_SCHEMA,
                "timeout_seconds": {"type": "integer", "minimum": 1},
            },
            ["code"],
        ))
    return tools


class InvalidArguments(ValueError):
    pass


class ServiceError(Exception):
    pass


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _local_origin(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise argparse.ArgumentTypeError("API must be a loopback HTTP origin")
    return value.rstrip("/")


def _safe_values(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value[:1600]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if depth >= 6:
        return None
    if isinstance(value, list):
        return [_safe_values(x, depth + 1) for x in value[:64]]
    if isinstance(value, dict):
        return {
            k: _safe_values(v, depth + 1)
            for k, v in list(value.items())[:64]
            if isinstance(k, str) and not re.search(r"(?:token|credential|secret|api_key)", k, re.I)
        }
    return None


class PlatformMcpBridge:
    def __init__(
        self,
        origin: str,
        audit_log: str = "",
        allow_sandbox: bool = True,
        blind_mode: Optional[bool] = None,
    ):
        self.origin = _local_origin(origin)
        self.audit_log = audit_log
        self.blind_mode = (os.environ.get("SIGNAL_BLIND_MODE") == "1") if blind_mode is None else bool(blind_mode)
        self.allow_sandbox = bool(allow_sandbox) and (not self.blind_mode)
        self.http = build_opener(ProxyHandler({}), _NoRedirects())
        self.base_tools = build_tools(allow_sandbox=self.allow_sandbox, allow_exploration=not self.blind_mode)
        self.tools: List[Dict[str, Any]] = list(self.base_tools)
        self.tool_map: Dict[str, Dict[str, Any]] = {t["name"]: t for t in self.tools}
        self.protocol_tools: Dict[str, Dict[str, Any]] = {}
        self._protocol_tools_loaded = False
        self.initialized = False

    def _request(self, path: str, payload: Any = None, raw_bytes: bool = False, timeout: int = 30) -> Any:
        body = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
        req = Request(self.origin + path, body, {"Content-Type": "application/json"} if body is not None else {})
        try:
            with self.http.open(req, timeout=timeout) as resp:
                data = resp.read(API_LIMIT + 1)
            if len(data) > API_LIMIT:
                raise ServiceError("API response exceeded size limit")
            if raw_bytes:
                return data
            return json.loads(data.decode("utf-8"))
        except HTTPError as exc:
            try:
                err_msg = json.loads(exc.read().decode("utf-8")).get("error", f"HTTP {exc.code}")
            except Exception:
                err_msg = f"HTTP {exc.code}"
            raise ServiceError(err_msg) from exc
        except (URLError, OSError, ValueError) as exc:
            raise ServiceError(f"Platform API unavailable: {exc}") from exc

    def refresh_protocol_tools(self) -> None:
        """Discover protocol-pack interactive tools dynamically via the platform REST API."""
        q = "1" if self.blind_mode else "0"
        try:
            resp = self._request(f"/api/v2/protocols/tools?blind_mode={q}", timeout=15)
            discovered = resp.get("tools") if isinstance(resp, dict) else []
        except ServiceError:
            discovered = []

        self.protocol_tools = {}
        merged: List[Dict[str, Any]] = list(self.base_tools)
        for item in discovered or []:
            if not isinstance(item, dict):
                continue
            full_name = str(item.get("full_name") or "")
            if not full_name or "__" not in full_name:
                continue
            if self.blind_mode and not item.get("blind_safe", False):
                continue
            schema = item.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
            tool_def = {
                "name": full_name,
                "description": str(item.get("description") or ""),
                "inputSchema": schema,
            }
            merged.append(tool_def)
            self.protocol_tools[full_name] = {
                "protocol": str(item.get("protocol") or full_name.split("__", 1)[0]),
                "tool_name": str(item.get("name") or full_name.split("__", 1)[1]),
                "blind_safe": bool(item.get("blind_safe", False)),
                "schema": schema,
            }
        self.tools = merged
        self.tool_map = {t["name"]: t for t in self.tools}
        self._protocol_tools_loaded = True

    def _audit(self, name: str, args: Dict[str, Any], ok: bool) -> None:
        if not self.audit_log:
            return
        entry = {
            "time": datetime.now(timezone.utc).isoformat(),
            "tool": name,
            "run_id": args.get("run_id"),
            "capture_id": args.get("capture_id"),
            "protocol": args.get("protocol"),
            "source_id": args.get("source_id"),
            "blind_mode": self.blind_mode,
            "ok": ok,
        }
        try:
            with open(self.audit_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _validate(self, name: str, args: Any) -> None:
        if not self._protocol_tools_loaded:
            self.refresh_protocol_tools()
        if self.blind_mode and name == "run_sandbox_python":
            raise InvalidArguments("run_sandbox_python is disabled in blind mode (SIGNAL_BLIND_MODE=1)")
        if name not in self.tool_map or not isinstance(args, dict):
            if self.blind_mode and "__" in str(name):
                raise InvalidArguments(f"Protocol interactive tool '{name}' is blocked in blind mode (SIGNAL_BLIND_MODE=1)")
            raise InvalidArguments("Unknown tool or invalid arguments")
        schema = self.tool_map[name]["inputSchema"]
        props = schema.get("properties") or {}
        req = schema.get("required") or []
        unknown = set(args) - set(props) if schema.get("additionalProperties", True) is False else set()
        missing = set(req) - set(args)
        if unknown or missing:
            raise InvalidArguments(f"Invalid arguments for {name}: missing={sorted(missing)} unknown={sorted(unknown)}")

    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._validate(name, args)
        if name in self.protocol_tools:
            meta = self.protocol_tools[name]
            pid = quote(meta["protocol"], safe="")
            tname = quote(meta["tool_name"], safe="")
            return _safe_values(
                self._request(
                    f"/api/v2/protocols/{pid}/tools/{tname}",
                    {"arguments": args, "blind_mode": self.blind_mode},
                    timeout=120,
                )
            )
        if name == "list_protocols":
            return _safe_values(self._request("/api/v2/protocols"))
        if name == "get_protocol_skill":
            return _safe_values(self._request(f"/api/v2/protocols/{quote(args['protocol'], safe='')}/skill"))
        if name == "list_sources":
            return _safe_values(self._request("/api/v2/sources"))
        if name == "source_status":
            return _safe_values(self._request(f"/api/v2/sources/{quote(args['source_id'], safe='')}/status"))
        if name == "source_telemetry":
            return _safe_values(self._request(f"/api/v2/sources/{quote(args['source_id'], safe='')}/telemetry"))
        if name == "capture_snapshot":
            sid = quote(args["source_id"], safe="")
            body = {k: v for k, v in args.items() if k != "source_id"}
            return _safe_values(self._request(f"/api/v2/sources/{sid}/snapshot", body))
        if name in ("list_captures", "iq_captures"):
            return _safe_values(self._request("/api/v2/captures"))
        if name == "register_capture":
            return _safe_values(self._request("/api/v2/captures", args))
        if name in ("start_run", "iq_start"):
            return _safe_values(self._request("/api/v2/runs", args))
        if name == "query_code_catalog":
            return _safe_values(self._request("/api/v2/catalog/query", args))
        if name in ("read_investigation", "record_investigation"):
            rid = quote(args["run_id"], safe="")
            payload = None
            if name == "record_investigation":
                payload = {k: v for k, v in args.items() if k != "run_id"}
            state = self._request(f"/api/v2/runs/{rid}/investigation", payload)
            if "history" in state:
                state["history"] = state["history"][-12:]
                state["experiments"] = state["experiments"][-12:]
            return _safe_values(state)
        if name == "compare_runs":
            return _safe_values(self._request("/api/v2/runs/compare", args))
        if name in ("list_runs", "iq_runs"):
            q = f"?protocol={quote(args['protocol'], safe='')}" if args.get("protocol") else ""
            return _safe_values(self._request("/api/v2/runs" + q))
        if name in ("get_run", "iq_evidence"):
            return _safe_values(self._request(f"/api/v2/runs/{quote(args['run_id'], safe='')}"))
        if name == "resume_run":
            rid = quote(args["run_id"], safe="")
            body = {k: v for k, v in args.items() if k != "run_id"}
            return _safe_values(self._request(f"/api/v2/runs/{rid}/resume", body))
        if name == "cancel_run":
            rid = quote(args["run_id"], safe="")
            return _safe_values(self._request(f"/api/v2/runs/{rid}/cancel", {}))
        if name == "list_artifacts":
            rid = quote(args["run_id"], safe="")
            return _safe_values(self._request(f"/api/v2/runs/{rid}/artifacts"))
        if name == "read_artifact":
            rid = quote(args["run_id"], safe="")
            raw = self._request(f"/api/v2/runs/{rid}/artifact?path={quote(args['path'], safe='')}", raw_bytes=True)
            text = raw[:16000].decode("utf-8", errors="replace")
            return {"run_id": args["run_id"], "path": args["path"], "bytes": len(raw), "truncated": len(raw) > 16000, "content": text}
        if name == "search_knowledge":
            payload = dict(args)
            if self.blind_mode:
                env_blocked = [x.strip() for x in os.environ.get("SIGNAL_BLIND_BLOCKED_TERMS", "").split(",") if x.strip()]
                merged_blocked = list(payload.get("blocked_terms") or []) + env_blocked
                payload["blocked_terms"] = merged_blocked
                payload["blind_mode"] = True
            return _safe_values(self._request("/api/v2/knowledge/search", payload))
        if name == "run_sandbox_python":
            return _safe_values(self._request("/api/v2/sandbox/python", args))
        raise InvalidArguments(f"Unhandled tool: {name}")

    def dispatch(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "initialize":
            proposed = params.get("protocolVersion", PROTOCOLS[0])
            self.initialized = True
            return {
                "protocolVersion": proposed if proposed in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "signal-agent-platform", "version": "2.0"},
            }
        if method == "ping":
            return {}
        if not self.initialized:
            raise InvalidArguments("Initialize the MCP session first")
        if method == "tools/list":
            self.refresh_protocol_tools()
            return {"tools": self.tools}
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments", {})
            try:
                data = self.call_tool(name, args)
                msg = json.dumps(data, ensure_ascii=False, allow_nan=False)
                if len(msg) > 24000:
                    msg = msg[:23900] + '..."truncated":true}'
                self._audit(name, args, True)
                return {"content": [{"type": "text", "text": msg}]}
            except (ServiceError, InvalidArguments) as exc:
                self._audit(name, args if isinstance(args, dict) else {}, False)
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        raise NotImplementedError


def handle_line(bridge: PlatformMcpBridge, line: bytes) -> Any:
    req_id = None
    try:
        item = json.loads(line)
        if not isinstance(item, dict) or item.get("jsonrpc") != "2.0" or not isinstance(item.get("method"), str):
            err = (-32600, "Invalid request")
        elif "id" not in item:
            return None
        else:
            req_id = item["id"]
            res = bridge.dispatch(item["method"], item.get("params") or {})
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
    except (json.JSONDecodeError, UnicodeError):
        err = (-32700, "Parse error")
    except NotImplementedError:
        err = (-32601, "Method not found")
    except InvalidArguments as exc:
        err = (-32602, str(exc))
    except Exception as exc:
        err = (-32603, f"Internal MCP error: {exc}")
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": err[0], "message": err[1]}}


def main() -> None:
    parser = argparse.ArgumentParser(description="Signal_Agent_Platform stdio MCP Gateway")
    parser.add_argument("--api", default="http://127.0.0.1:18765")
    parser.add_argument("--audit-log", default="")
    parser.add_argument("--no-sandbox", action="store_true")
    opts = parser.parse_args()

    blind_mode = os.environ.get("SIGNAL_BLIND_MODE") == "1"
    allow_sandbox = (not opts.no_sandbox) and (not blind_mode)
    bridge = PlatformMcpBridge(opts.api, opts.audit_log, allow_sandbox=allow_sandbox, blind_mode=blind_mode)
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        resp = handle_line(bridge, line)
        if resp is not None:
            out = json.dumps(resp, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            sys.stdout.buffer.write(out.encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
