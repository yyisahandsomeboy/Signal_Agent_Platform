"""Protocol Pack manifest schema and 3-file output contract helpers.

Every protocol pack communicates with core via three simple JSON/JSONL files
written inside each run directory:
  1. summary.json   - Common status, metrics, message, and free-form protocol_data
  2. events.jsonl   - Append-only stage / agent experiment receipts
  3. artifacts.json - Manifest of downloadable plots, binaries, tables, and reports
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional


CONTRACT_VERSION = "1.0"
STAGES = ("receive", "research", "judge")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    fh = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    tmp = Path(fh.name)
    try:
        with fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_json_optional(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_scalar(text: str) -> Any:
    val = text.strip()
    if not val or val in ("null", "~", "None"):
        return None
    if val in ("true", "True"):
        return True
    if val in ("false", "False"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            return [_parse_scalar(x) for x in inner.split(",") if x.strip()]
    if val.startswith("{") and val.endswith("}"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val
    try:
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        return val


def parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Dependency-free parser for clean protocol.yaml manifests (supports dicts & lists)."""
    stripped = text.strip()
    if stripped.startswith("{"):
        return json.loads(stripped)

    root: Dict[str, Any] = {}
    stack: List[tuple[int, Any]] = [(-1, root)]
    lines = text.splitlines()

    for idx, raw in enumerate(lines):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        # Strip inline comment outside quotes
        if " #" in line and not (line.startswith('"') or line.startswith("'")):
            line = line.split(" #", 1)[0].rstrip()

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if line.startswith("- "):
            item_text = line[2:].strip()
            if isinstance(parent, list):
                parent.append(_parse_scalar(item_text))
            continue

        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        if rest == "":
            # Peek next non-empty line to decide list vs dict
            next_is_list = False
            for nxt in lines[idx + 1 :]:
                ns = nxt.strip()
                if not ns or ns.startswith("#"):
                    continue
                next_is_list = ns.startswith("- ")
                break
            container: Any = [] if next_is_list else {}
            if isinstance(parent, dict):
                parent[key] = container
                stack.append((indent, container))
        else:
            if isinstance(parent, dict):
                parent[key] = _parse_scalar(rest)
    return root


@dataclass
class ProtocolSpec:
    id: str
    name: str
    version: str
    description: str
    directory: str
    supported_input_levels: List[str] = field(default_factory=lambda: ["raw_iq"])
    supported_formats: List[str] = field(default_factory=list)
    default_mode: str = "standard"
    commands: Dict[str, List[str]] = field(default_factory=dict)
    interactive_tools: Dict[str, Any] = field(default_factory=dict)
    skill_path: Optional[str] = None
    capabilities: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "supported_input_levels": self.supported_input_levels,
            "supported_formats": self.supported_formats,
            "default_mode": self.default_mode,
            "stages": sorted(self.commands.keys()),
            "has_interactive_tools": bool(self.interactive_tools.get("command")),
            "blind_safe_tools": list(self.interactive_tools.get("blind_safe_tools") or []),
            "has_skill": bool(self.skill_path and Path(self.skill_path).is_file()),
            "capabilities": self.capabilities,
            "metadata": self.metadata,
        }


def write_summary(
    run_dir: Path,
    *,
    run_id: str,
    protocol: str,
    status: str,
    input_sha256: str,
    metrics: Dict[str, Any],
    message: str = "",
    protocol_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    doc = {
        "contract_version": CONTRACT_VERSION,
        "run_id": run_id,
        "protocol": protocol,
        "status": status,
        "input_sha256": input_sha256,
        "updated_at": utc_now(),
        "message": message,
        "metrics": metrics,
        "protocol_data": protocol_data or {},
    }
    atomic_write_json(run_dir / "summary.json", doc)
    return doc


def append_event(run_dir: Path, stage: str, message: str, **extra: Any) -> Dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": utc_now(),
        "stage": stage,
        "message": message,
        **extra,
    }
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
    return entry


def read_events(run_dir: Path, limit: int = 200) -> List[Dict[str, Any]]:
    path = run_dir / "events.jsonl"
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out[-limit:] if limit > 0 else out


def write_artifacts(run_dir: Path, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    doc = {
        "contract_version": CONTRACT_VERSION,
        "updated_at": utc_now(),
        "artifacts": items,
    }
    atomic_write_json(run_dir / "artifacts.json", doc)
    return doc


def read_artifacts(run_dir: Path) -> List[Dict[str, Any]]:
    doc = read_json_optional(run_dir / "artifacts.json", {})
    return list(doc.get("artifacts") or []) if isinstance(doc, dict) else []


def validate_stage_result(run_dir: Path, manifest: dict, exit_code: int) -> dict:
    """Reject missing, stale or unowned output before it can become a completed run."""
    for filename in ("summary.json", "artifacts.json"):
        if (run_dir / filename).is_symlink():
            raise ValueError(f"Run descriptors must be local files: {filename}")
    summary = read_json_optional(run_dir / "summary.json")
    if not isinstance(summary, dict) or not isinstance(summary.get("metrics"), dict):
        raise ValueError("Missing or invalid summary.json")
    json.dumps(summary, allow_nan=False)
    expected = {
        "contract_version": CONTRACT_VERSION,
        "run_id": manifest["run_id"],
        "protocol": manifest["protocol"],
        "input_sha256": manifest["capture"]["sha256"],
    }
    for field, value in expected.items():
        if summary.get(field) != value:
            raise ValueError(f"summary.json: mismatched {field}")
    status = summary.get("status")
    if exit_code == 2 and status == "needs_input":
        return summary
    if exit_code != 0 or status not in ("completed", "partial"):
        raise ValueError(f"Invalid stage result: exit={exit_code}, status={status}, {summary.get('message', '')}")

    doc = read_json_optional(run_dir / "artifacts.json")
    if not isinstance(doc, dict) or doc.get("contract_version") != CONTRACT_VERSION:
        raise ValueError("Missing or invalid artifacts.json")
    if not isinstance(doc.get("artifacts"), list):
        raise ValueError("artifacts.json needs an artifacts array")
    seen = set()
    for item in doc["artifacts"]:
        fields = ("id", "kind", "path", "label", "mime")
        if not isinstance(item, dict) or not all(
            isinstance(item.get(field), str) and item[field].strip() for field in fields
        ):
            raise ValueError("Incomplete artifact descriptor")
        if item["id"] in seen:
            raise ValueError(f"Duplicate artifact ID: {item['id']}")
        seen.add(item["id"])
        rel = Path(item["path"])
        target = (run_dir / rel).resolve()
        if any(part in ("judge", "state", "private-policy.json") for part in rel.parts):
            raise ValueError(f"Restricted artifact: {rel}")
        if rel.is_absolute() or ".." in rel.parts or not target.is_relative_to(run_dir.resolve()):
            raise ValueError(f"Artifact outside this run: {rel}")
        if not target.is_file():
            raise ValueError(f"Missing artifact: {rel}")
    return summary
