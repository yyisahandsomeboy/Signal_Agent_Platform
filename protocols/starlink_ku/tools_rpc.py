#!/usr/bin/env python3
"""Starlink Ku Protocol Pack CLI JSON-RPC Interactive Tools Server.

Implements the platform's language-agnostic stdio JSON-line contract:
  - {"op": "list_tools"}
  - {"op": "call_tool", "name": "...", "arguments": {...}, "platform_root": "...", "runtime_dir": "..."}

Exposes Starlink-specific physical-layer inspection, diagnostics (WP2.2), adaptive retry (WP2.3),
and regime fingerprint probe (WP2.4) tools to the outer MCP gateway under `starlink_ku__<tool>`.
"""

import json
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List

PACK_DIR = Path(__file__).resolve().parent
PLATFORM_ROOT = PACK_DIR.parents[1]
for p in (str(PLATFORM_ROOT), str(PACK_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _tool_code_inventory_summary(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Return verified Starlink Ku LDPC code inventory and frame geometry summary."""
    model_dir = Path(ctx["platform_root"]) / "upstream" / "matlab" / "protocol_receiver" / "models"
    catalog_path = model_dir / "ar4ja_observed_mcs.json"
    formats = []
    if catalog_path.is_file():
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        formats = list(catalog.get("formats") or [])

    mcs_ids = sorted(int(x["mcs"]) for x in formats if "mcs" in x)
    mod_counts: Dict[str, int] = {}
    for x in formats:
        mod = str(x.get("modulation") or "unknown")
        mod_counts[mod] = mod_counts.get(mod, 0) + 1

    return {
        "protocol": "starlink_ku",
        "frame_geometry": {
            "fs_nominal_hz": 240_000_000.0,
            "frame_period_s": 1.0 / 750.0,
            "ofdm_data_cols": 300,
            "data_subcarriers_per_col": 1004,
            "pss_segment_len": 128,
            "pss_repeats": 8,
            "cfo_alias_step_hz": 240_000_000.0 / 128.0,
        },
        "known_modulation_count": len(mcs_ids),
        "modulation_histogram": mod_counts,
        "known_ldpc_codes_count": len(mcs_ids),
        "known_ldpc_codes": mcs_ids,
    }


def _tool_capture_quick_check(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect basic size, sample rate, and input level compatibility of a registered capture."""
    from core.storage import PlatformStore

    capture_id = str(args.get("capture_id") or "")
    store = PlatformStore()
    cap = store.get_capture(capture_id)
    if not cap:
        raise ValueError(f"Unknown capture_id: {capture_id}")
    path = Path(cap["path"])
    exists = path.is_file()
    size = path.stat().st_size if exists else int(cap.get("size") or 0)
    fs = cap.get("sample_rate_hz")
    fmt = cap.get("format")
    input_level = cap.get("input_level")

    bytes_per_sample = {"ci16le": 4, "ci16be": 4, "cf32le": 8, "cf32be": 8}.get(str(fmt or "").lower())
    est_samples = (size // bytes_per_sample) if (bytes_per_sample and size > 0) else None
    est_duration_ms = round((est_samples / float(fs)) * 1000.0, 4) if (est_samples and fs) else None

    return {
        "capture_id": cap["id"],
        "label": cap["label"],
        "input_level": input_level,
        "format": fmt,
        "sample_rate_hz": fs,
        "size_bytes": size,
        "exists": exists,
        "estimated_samples": est_samples,
        "estimated_duration_ms": est_duration_ms,
        "supports_time_domain_cfo_sfo": input_level == "raw_iq",
        "supports_frequency_grid_decode": input_level == "observed_frequency_grid",
    }


def _build_registry() -> Dict[str, Dict[str, Any]]:
    registry: Dict[str, Dict[str, Any]] = {
        "code_inventory_summary": {
            "description": "返回 Starlink Ku 下行物理层帧几何常量、已知调制映射统计与已登记 LDPC 码型清单。",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            "blind_safe": False,
            "handler": _tool_code_inventory_summary,
        },
        "capture_quick_check": {
            "description": "快速核查已登记采集的输入层级（raw_iq 或 observed_frequency_grid）、字节大小、采样率与时域/频域工具兼容性。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "capture_id": {"type": "string", "minLength": 1, "maxLength": 128},
                },
                "required": ["capture_id"],
                "additionalProperties": False,
            },
            "blind_safe": False,
            "handler": _tool_capture_quick_check,
        },
    }

    # Optional WP2.2 diagnostic tools (loaded if present)
    try:
        from diagnostics import register_tools as register_diag_tools

        register_diag_tools(registry)
    except ImportError:
        pass

    # Optional WP2.3 adaptive retry tool (loaded if present)
    try:
        from receiver_v1.adaptive_retry import register_tools as register_retry_tools

        register_retry_tools(registry)
    except ImportError:
        pass

    # Optional WP2.4 fingerprint probe tool (loaded if present)
    try:
        from fingerprint import register_tools as register_fp_tools

        register_fp_tools(registry)
    except ImportError:
        pass

    return registry


def handle_request(req: Dict[str, Any], registry: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    op = req.get("op")
    if op == "list_tools":
        tools = [
            {
                "name": name,
                "description": meta["description"],
                "inputSchema": meta["inputSchema"],
                "blind_safe": bool(meta.get("blind_safe", False)),
            }
            for name, meta in registry.items()
        ]
        return {"tools": tools}

    if op == "call_tool":
        name = str(req.get("name") or "")
        if name not in registry:
            return {"ok": False, "error": f"Unknown starlink_ku interactive tool: {name}"}
        args = req.get("arguments") or {}
        if not isinstance(args, dict):
            return {"ok": False, "error": "arguments must be an object"}
        ctx = {
            "platform_root": str(req.get("platform_root") or PLATFORM_ROOT),
            "runtime_dir": str(req.get("runtime_dir") or (PLATFORM_ROOT / "runtime")),
        }
        try:
            handler: Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]] = registry[name]["handler"]
            result = handler(args, ctx)
            return {"ok": True, "result": result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    return {"ok": False, "error": f"Unsupported op: {op!r}"}


def main() -> None:
    registry = _build_registry()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_request(req, registry)
        except Exception as exc:
            resp = {"ok": False, "error": f"RPC error: {exc}"}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False, allow_nan=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
