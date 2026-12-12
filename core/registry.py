"""Dynamic Protocol Pack Registry.

Discovers every protocol under `protocols/<id>/protocol.yaml` (skipping entries
prefixed with `_` or `.`). Core never imports protocol implementation code directly.
Supports optional CLI JSON-RPC `interactive_tools` discovery and blind-mode gating.
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
from typing import Any, Dict, List, Optional

from .contracts import ProtocolSpec, STAGES, parse_simple_yaml
from .paths import PLATFORM_ROOT, PROTOCOLS_DIR, RUNTIME_DIR, scientific_python


class ProtocolNotFound(KeyError):
    """Raised when an unknown protocol ID is requested."""


class ProtocolToolError(RuntimeError):
    """Raised when a protocol interactive tool fails or returns an error."""


class ProtocolRegistry:
    def __init__(self, protocols_dir: Path = PROTOCOLS_DIR):
        self.protocols_dir = Path(protocols_dir)
        self._specs: Dict[str, ProtocolSpec] = {}
        self._tool_cache: Dict[str, List[Dict[str, Any]]] = {}
        self.reload()

    def reload(self) -> None:
        specs: Dict[str, ProtocolSpec] = {}
        if not self.protocols_dir.is_dir():
            self._specs = {}
            self._tool_cache.clear()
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
            if pid in specs:
                raise ValueError(f"Duplicate protocol ID: {pid}")
            commands: Dict[str, List[str]] = {}
            raw_cmds = raw.get("commands")
            if not isinstance(raw_cmds, dict) or "receive" not in raw_cmds:
                raise ValueError(f"{pid}: commands.receive is required")
            for stage, cmd in raw_cmds.items():
                if stage not in STAGES:
                    raise ValueError(f"{pid}: unsupported stage {stage}")
                if isinstance(cmd, str):
                    cmd = shlex.split(cmd)
                if not isinstance(cmd, list) or not cmd or not all(
                    isinstance(token, str) and token.strip() for token in cmd
                ):
                    raise ValueError(f"{pid}: invalid command for {stage}")
                commands[stage] = cmd
            interactive_tools: Dict[str, Any] = {}
            raw_it = raw.get("interactive_tools")
            if isinstance(raw_it, dict):
                raw_cmd = raw_it.get("command")
                if isinstance(raw_cmd, list):
                    it_cmd = [str(x) for x in raw_cmd]
                elif isinstance(raw_cmd, str) and raw_cmd.strip():
                    it_cmd = raw_cmd.strip().split()
                else:
                    it_cmd = []
                blind_safe = raw_it.get("blind_safe_tools") or []
                if isinstance(blind_safe, list):
                    blind_safe_list = [str(x) for x in blind_safe]
                else:
                    blind_safe_list = []
                if it_cmd:
                    interactive_tools = {
                        "command": it_cmd,
                        "blind_safe_tools": blind_safe_list,
                    }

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
                interactive_tools=interactive_tools,
                skill_path=skill_path,
                capabilities=[str(x) for x in (raw.get("capabilities") or [])],
                metadata=dict(raw.get("metadata") or {}) if isinstance(raw.get("metadata"), dict) else {},
            )
            specs[pid] = spec

        defaults = [s.id for s in specs.values() if s.metadata.get("is_default") is True]
        if len(defaults) > 1:
            raise ValueError(f"Conflicting default protocol IDs: {defaults}")
        self._specs = specs
        self._tool_cache.clear()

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
            if spec.metadata.get("is_default") is True:
                return spec.id
        return None

    def _substitute_cmd(self, spec: ProtocolSpec, template: List[str]) -> List[str]:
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

    def resolve_command(self, spec: ProtocolSpec, stage: str) -> Optional[List[str]]:
        template = spec.commands.get(stage)
        if not template:
            return None
        return self._substitute_cmd(spec, template)

    def resolve_interactive_command(self, spec: ProtocolSpec) -> Optional[List[str]]:
        it = spec.interactive_tools or {}
        template = it.get("command")
        if not template:
            return None
        return self._substitute_cmd(spec, list(template))

    def _invoke_rpc(
        self,
        spec: ProtocolSpec,
        request: Dict[str, Any],
        timeout_seconds: int = 15,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        cmd = self.resolve_interactive_command(spec)
        if not cmd:
            raise ProtocolToolError(f"Protocol '{spec.id}' does not declare interactive_tools")
        env = dict(os.environ)
        env["SIGNAL_PLATFORM_ROOT"] = str(PLATFORM_ROOT)
        env["SIGNAL_PLATFORM_RUNTIME"] = str(RUNTIME_DIR)
        if extra_env:
            env.update(extra_env)
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n"
        try:
            proc = subprocess.run(
                cmd,
                input=payload.encode("utf-8"),
                cwd=str(PLATFORM_ROOT),
                env=env,
                capture_output=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProtocolToolError(f"Interactive tool RPC timed out after {timeout_seconds}s") from exc
        if proc.returncode != 0:
            err_tail = proc.stderr.decode("utf-8", errors="replace").strip()[-500:]
            raise ProtocolToolError(f"Interactive tool RPC failed (exit {proc.returncode}): {err_tail}")
        raw_out = proc.stdout.decode("utf-8", errors="replace").strip()
        if not raw_out:
            raise ProtocolToolError("Interactive tool RPC returned empty stdout")
        last_line = raw_out.splitlines()[-1]
        try:
            return json.loads(last_line)
        except json.JSONDecodeError as exc:
            raise ProtocolToolError(f"Invalid JSON from interactive tool RPC: {last_line[:200]}") from exc

    def discover_interactive_tools(self, protocol_id: str, *, use_cache: bool = True) -> List[Dict[str, Any]]:
        spec = self.get(protocol_id)
        if not self.resolve_interactive_command(spec):
            return []
        if use_cache and protocol_id in self._tool_cache:
            return list(self._tool_cache[protocol_id])

        resp = self._invoke_rpc(spec, {"op": "list_tools"}, timeout_seconds=10)
        raw_tools = resp.get("tools") if isinstance(resp, dict) else []
        if not isinstance(raw_tools, list):
            raw_tools = []
        manifest_blind_safe = set(spec.interactive_tools.get("blind_safe_tools") or [])

        normalized: List[Dict[str, Any]] = []
        for item in raw_tools:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            tname = str(item["name"])
            schema = item.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
            normalized.append({
                "protocol": spec.id,
                "name": tname,
                "full_name": f"{spec.id}__{tname}",
                "description": str(item.get("description") or ""),
                "inputSchema": schema,
                "blind_safe": tname in manifest_blind_safe,
            })
        self._tool_cache[protocol_id] = normalized
        return list(normalized)

    def list_all_interactive_tools(self, *, blind_mode: bool = False) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for pid in self._specs:
            try:
                tools = self.discover_interactive_tools(pid)
            except ProtocolToolError:
                continue
            for t in tools:
                if blind_mode and not t.get("blind_safe", False):
                    continue
                out.append(t)
        return out

    def call_interactive_tool(
        self,
        protocol_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        blind_mode: bool = False,
        timeout_seconds: int = 120,
        db_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        spec = self.get(protocol_id)
        if not self.resolve_interactive_command(spec):
            raise ProtocolToolError(f"Protocol '{protocol_id}' has no interactive tools")

        manifest_blind_safe = set(spec.interactive_tools.get("blind_safe_tools") or [])
        if blind_mode and tool_name not in manifest_blind_safe:
            raise PermissionError(
                f"Interactive tool '{protocol_id}__{tool_name}' is blocked in blind mode"
            )

        extra_env = {"SIGNAL_PLATFORM_DB": str(Path(db_path).resolve())} if db_path else None
        resp = self._invoke_rpc(
            spec,
            {
                "op": "call_tool",
                "name": tool_name,
                "arguments": dict(arguments or {}),
                "platform_root": str(PLATFORM_ROOT),
                "runtime_dir": str(RUNTIME_DIR),
            },
            timeout_seconds=timeout_seconds,
            extra_env=extra_env,
        )
        if not isinstance(resp, dict):
            raise ProtocolToolError("Malformed response from interactive tool RPC")
        if not resp.get("ok"):
            raise ProtocolToolError(str(resp.get("error") or "Interactive tool returned ok=false"))
        return resp.get("result") if isinstance(resp.get("result"), dict) else {"value": resp.get("result")}
