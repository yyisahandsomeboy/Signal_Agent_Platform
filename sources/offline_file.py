"""Offline disk capture source with SigMF metadata auto-detection and directory allowlist."""

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import DATA_DIR, PLATFORM_ROOT, SNAPSHOTS_DIR, UPSTREAM_DIR
from core.storage import PlatformStore
from .base import SignalSource


ALLOWED_INPUT_ROOTS = (
    DATA_DIR,
    UPSTREAM_DIR / "data",
    SNAPSHOTS_DIR,
)


def _infer_format_and_level(path: Path) -> tuple[str, Optional[str]]:
    suffix = path.suffix.lower()
    if suffix in (".mat", ".h5", ".hdf5"):
        return "container", None
    if suffix == ".csv":
        return "raw_iq", "csv-iq"
    if suffix in (".ci16", ".cs16"):
        return "raw_iq", "ci16le"
    if suffix in (".cf32", ".fc32"):
        return "raw_iq", "cf32le"
    return "raw_iq", None


def _read_sigmf_meta(path: Path) -> Dict[str, Any]:
    meta_path = path.with_suffix(".sigmf-meta")
    if not meta_path.is_file():
        return {}
    try:
        doc = json.loads(meta_path.read_text(encoding="utf-8"))
        glob = doc.get("global") or {}
        caps = doc.get("captures") or [{}]
        cap0 = caps[0] if caps else {}
        return {
            "sample_rate_hz": glob.get("core:sample_rate"),
            "datatype": glob.get("core:datatype"),
            "center_freq_hz": cap0.get("core:frequency"),
            "datetime": cap0.get("core:datetime"),
            "description": glob.get("core:description"),
        }
    except (OSError, ValueError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid SigMF metadata for {path.name}") from exc


def normalize_format(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("Expected a format name")
    value = value.lower().strip()
    aliases = {f"{kind}_{end}": kind + end for kind in ("ci16", "cf32") for end in ("le", "be")}
    return aliases.get(value, value)


def positive_rate(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("Expected a positive sample rate in Hz")
    rate = float(value)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("Expected a positive sample rate in Hz")
    return rate


class OfflineFileSource(SignalSource):
    source_id = "offline_disk"
    source_kind = "offline_file"
    label = "离线文件采集源 (data/ · upstream/data/)"

    def __init__(self, extra_roots: Optional[List[Path]] = None):
        self.allowed_roots = [p.resolve() for p in ALLOWED_INPUT_ROOTS]
        if extra_roots:
            self.allowed_roots.extend(Path(p).resolve() for p in extra_roots)

    def _resolve_allowed(self, raw_path: str) -> Path:
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = PLATFORM_ROOT / candidate
        resolved = candidate.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"采集文件不存在: {raw_path}")
        if not any(resolved.is_relative_to(root) for root in self.allowed_roots):
            raise PermissionError(f"采集路径超出允许目录白名单: {raw_path}")
        return resolved

    def register_file(
        self,
        store: PlatformStore,
        *,
        path: str,
        label: Optional[str] = None,
        sample_rate_hz: Optional[float] = None,
        fmt: Optional[str] = None,
        input_level: Optional[str] = None,
        protocol_hint: Optional[str] = None,
        rf_meta: Optional[Dict[str, Any]] = None,
        capture_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved = self._resolve_allowed(path)
        inferred_level, inferred_fmt = _infer_format_and_level(resolved)
        sigmf = _read_sigmf_meta(resolved)

        final_level = input_level or inferred_level
        if final_level == "container":
            raise ValueError("Container requires an explicit input_level and layout metadata")
        declared = normalize_format(sigmf.get("datatype"))
        requested = normalize_format(fmt)
        if requested and declared and requested != declared:
            raise ValueError("format conflicts with SigMF core:datatype")
        final_fmt = requested or declared or inferred_fmt
        fs = positive_rate(sample_rate_hz)
        declared_fs = positive_rate(sigmf.get("sample_rate_hz"))
        if fs and declared_fs and fs != declared_fs:
            raise ValueError("sample_rate_hz conflicts with SigMF core:sample_rate")
        final_fs = fs or declared_fs
        meta_src = "sigmf" if sigmf else ("operator" if (sample_rate_hz or fmt) else "inferred")

        merged_rf = dict(rf_meta or {})
        if sigmf.get("center_freq_hz") and "center_freq_hz" not in merged_rf:
            merged_rf["center_freq_hz"] = sigmf["center_freq_hz"]

        return store.upsert_capture(
            path=resolved,
            label=label or sigmf.get("description") or resolved.name,
            input_level=final_level,
            fmt=final_fmt,
            sample_rate_hz=final_fs,
            metadata_source=meta_src,
            source_kind="offline_file",
            source_id=self.source_id,
            captured_at_utc=sigmf.get("datetime"),
            rf_meta=merged_rf,
            protocol_hint=protocol_hint,
            capture_id=capture_id,
        )

    def get_status(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "label": self.label,
            "online": True,
            "allowed_roots": [str(r) for r in self.allowed_roots],
        }

    def get_telemetry(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "mode": "offline",
            "message": "离线文件源不产生实时遥测流，请使用 register_capture 登记文件。",
        }

    def configure(self, params: Dict[str, Any]) -> Dict[str, Any]:
        raise ValueError("离线文件源不支持实时射频调谐配置")

    def freeze_snapshot(
        self,
        store: PlatformStore,
        *,
        duration_ms: float = 4.0,
        trigger_reason: str = "operator_manual",
        label: Optional[str] = None,
        protocol_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        raise ValueError("离线文件源不支持实时冻结快照，请使用实时源 (如 live_sdr_sim)")
