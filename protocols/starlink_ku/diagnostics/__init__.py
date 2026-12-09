"""Starlink Ku Frontend Four Diagnostic Recipes (WP2.2: G07, G08, G09)."""

from typing import Any, Dict

from .boundary_nll import run_boundary_nll_scan
from .cfo_sfo import run_cfo_sfo_ablation
from .pn_check import run_pn_polarity_check
from .sync_alias import run_sync_alias_inspect


def register_tools(registry: Dict[str, Dict[str, Any]]) -> None:
    registry["sync_alias_inspect"] = {
        "description": "在指定时域样点窗运行 PSS 128x8 滑动粗相关，枚举 m∈{-2..2} 共 5 个 1.875 MHz 粗 CFO 混叠分支的 PSS+SSS 2112 点联合复相关得分与噪声基线。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "capture_id": {"type": "string", "maxLength": 128},
                "path": {"type": "string", "maxLength": 400},
                "window_start_sample": {"type": "integer", "minimum": 0},
                "window_samples": {"type": "integer", "minimum": 2200},
                "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
                "format": {"type": "string", "maxLength": 32},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_sync_alias_inspect,
    }
    registry["cfo_sfo_ablation"] = {
        "description": "锁定同一帧起点、同一信道平滑窗与 8 行 FIT 奇行 / 8 行 EVAL 偶行导频分工，并排执行 V0 基线 / V1 仅CFO / V2 仅SFO / V3 联合 四路消融（拒绝在频域归档上伪造时域 SFO 重采样）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "maxLength": 128},
                "capture_id": {"type": "string", "maxLength": 128},
                "path": {"type": "string", "maxLength": 400},
                "frame_id": {"type": "string", "maxLength": 64},
                "sample_rate_hz": {"type": "number", "exclusiveMinimum": 0},
                "format": {"type": "string", "maxLength": 32},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_cfo_sfo_ablation,
    }
    registry["pn_polarity_check"] = {
        "description": "在同一校准网格上对比默认 utexas_verified_pairclock、备选 paper_v2_480MHz_capture 与错移 1 列错误 PN 负对照的实轴能量占比、BCC 重编码硬位差与 CRC-8 通过数。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "maxLength": 128},
                "capture_id": {"type": "string", "maxLength": 128},
                "path": {"type": "string", "maxLength": 400},
                "frame_id": {"type": "string", "maxLength": 64},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_pn_polarity_check,
    }
    registry["boundary_nll_scan"] = {
        "description": "对混合调制 OFDM 列的 1,004 个去导频复观测按 r0 奇偶拆分（502 拟合 / 502 留出），扫描高斯混合 NLL 变点，输出相对头部边界的优势、全列 BPSK 负对照及 SVG 曲线工件。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "maxLength": 128},
                "frame_id": {"type": "string", "maxLength": 64},
                "ofdm_column": {"type": "integer", "minimum": 0},
                "left_constellation": {"type": "string", "maxLength": 32},
                "right_constellation": {"type": "string", "maxLength": 32},
                "soft_path": {"type": "string", "maxLength": 400},
                "start_r0": {"type": "integer"},
                "header_r0": {"type": "integer"},
                "gain": {"type": "number", "exclusiveMinimum": 0},
                "variance": {"type": "number", "exclusiveMinimum": 0},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_boundary_nll_scan,
    }
