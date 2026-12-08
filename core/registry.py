"""Dynamic Protocol Pack Registry.

Discovers every protocol under `protocols/<id>/protocol.yaml` (skipping entries
prefixed with `_` or `.`). Core never imports protocol implementation code directly.
"""

from pathlib import Path
from typing import Dict, List, Optional

from .contracts import ProtocolSpec, parse_simple_yaml
from .paths import PLATFORM_ROOT, PROTOCOLS_DIR, scientific_python


class ProtocolNotFound(KeyError):
    """Raised when an unknown protocol ID is requested."""


class ProtocolRegistry:
    def __init__(self, protocols_dir: Path = PROTOCOLS_DIR):
        self.protocols_dir = Path(protocols_dir)
        self._specs: Dict[str, ProtocolSpec] = {}
        self.reload()

    def reload(self) -> None:
        self._specs.clear()
        if not self.protocols_dir.is_dir():
            return
        for child in sorted(self.protocols_dir.iterdir()):
            if not child.is_dir() or child.name.startswith(("_", ".")):
                continue
            manifest = child / "protocol.yaml"
            if not manifest.is_file():
                manifest = child / "protocol.json"
            if not manifest.is_file():
                continue
            raw = parse_simple_yaml(manifest.read_text(encoding="utf-8"))
            pid = str(raw.get("id") or child.name)
            commands: Dict[str, List[str]] = {}
            raw_cmds = raw.get("commands") or {}
            if isinstance(raw_cmds, dict):
                for stage, cmd in raw_cmds.items():
                    if isinstance(cmd, list):
                        commands[str(stage)] = [str(x) for x in cmd]
                    elif isinstance(cmd, str) and cmd.strip():
                        commands[str(stage)] = cmd.strip().split()
            skill_rel = raw.get("skill") or "SKILL.md"
            skill_path = str((child / skill_rel).resolve()) if (child / skill_rel).is_file() else None
            spec = ProtocolSpec(
                id=pid,
                name=str(raw.get("name") or pid),
                version=str(raw.get("version") or "1.0"),
                description=str(raw.get("description") or ""),
                directory=str(child.resolve()),
                supported_input_levels=[str(x) for x in (raw.get("supported_input_levels") or ["raw_iq"])],
                supported_formats=[str(x) for x in (raw.get("supported_formats") or [])],
                default_mode=str(raw.get("default_mode") or "standard"),
                commands=commands,
                skill_path=skill_path,
                capabilities=[str(x) for x in (raw.get("capabilities") or [])],
                metadata=dict(raw.get("metadata") or {}) if isinstance(raw.get("metadata"), dict) else {},
            )
            self._specs[pid] = spec

    def list_protocols(self) -> List[Dict]:
        return [spec.to_public_dict() for spec in self._specs.values()]

    def ids(self) -> List[str]:
        return list(self._specs.keys())

    def get(self, protocol_id: str) -> ProtocolSpec:
        if protocol_id not in self._specs:
            raise ProtocolNotFound(f"Unknown protocol pack: {protocol_id}")
        return self._specs[protocol_id]

    def default_protocol_id(self) -> Optional[str]:
        for spec in self._specs.values():
            if spec.metadata.get("is_default"):
                return spec.id
        return next(iter(self._specs), None)

    def resolve_command(self, spec: ProtocolSpec, stage: str) -> Optional[List[str]]:
        template = spec.commands.get(stage)
        if not template:
            return None
        subst = {
            "{python}": scientific_python(),
            "{pack_dir}": spec.directory,
            "{platform_root}": str(PLATFORM_ROOT),
        }
        resolved: List[str] = []
        for token in template:
            out = token
            for k, v in subst.items():
                out = out.replace(k, v)
            resolved.append(out)
        return resolved
