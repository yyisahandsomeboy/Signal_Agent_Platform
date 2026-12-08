"""Generic isolated DeepSeek Harness (DSH) research session launcher.

Abstracted from the original research harness so ANY protocol pack can run a
leak-free, whitelist-guarded headless DSH scientific exploration session with
structured receipt logging (`events.jsonl`, `dispatch.jsonl`) and post-exit grading.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional


DEFAULT_DSH_APP = Path.home() / "Desktop" / "LuoYu" / "Project" / "Deepseek_harness" / "app"
DEFAULT_NODE_BIN = Path.home() / ".local" / "opt" / "node-v24.22.3-linux-x64" / "bin"


def find_dsh_binary() -> Optional[Path]:
    env_bin = os.environ.get("DSH_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    on_path = shutil.which("dsh")
    if on_path:
        return Path(on_path)
    bundled = DEFAULT_DSH_APP / "node_modules" / ".bin" / "dsh"
    if bundled.is_file():
        return bundled
    return None


def write_whitelist_guard(guard_path: Path, allowed_tool_names: List[str], dispatch_log: Path) -> None:
    """Generate a Cordis tool-dispatch whitelist guard JS module for a research session."""
    allowed_json = json.dumps(allowed_tool_names, ensure_ascii=False)
    log_json = json.dumps(str(dispatch_log), ensure_ascii=False)
    script = (
        f'import {{appendFileSync}} from "node:fs";\n'
        f"const allowed = new Set({allowed_json});\n"
        f"const logFile = {log_json};\n"
        f"export function apply(ctx) {{\n"
        f'  ctx.on("tool/before-execute", (event) => {{\n'
        f'    const name = event?.name || event?.toolName || "";\n'
        f"    const ok = allowed.has(name);\n"
        f'    try {{ appendFileSync(logFile, JSON.stringify({{time: new Date().toISOString(), tool: name, allowed: ok}}) + "\\n"); }} catch {{}}\n'
        f'    if (!ok) throw new Error("Tool blocked by isolated lab guard: " + name);\n'
        f"  }});\n"
        f"}}\n"
    )
    guard_path.write_text(script, encoding="utf-8")


def run_isolated_lab_session(
    *,
    work_dir: Path,
    prompt_text: str,
    lab_server_command: List[str],
    allowed_tools: List[str],
    server_name: str = "lab",
    timeout_seconds: int = 1200,
    extra_env: Optional[Dict[str, str]] = None,
    post_grade_fn: Optional[Callable[[Path], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Launch an isolated headless DSH session restricted strictly to `allowed_tools`."""
    work_dir = Path(work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = work_dir / "workspace"
    ws_dir.mkdir(exist_ok=True)
    state_dir = work_dir / "state"
    state_dir.mkdir(exist_ok=True)

    dsh_bin = find_dsh_binary()
    if dsh_bin is None:
        return {"ok": False, "error": "DSH executable not found (set DSH_BIN)"}

    dispatch_log = work_dir / "dispatch.jsonl"
    guard_path = work_dir / "lab_guard.mjs"
    full_allowed = [
        t if t.startswith(f"mcp__{server_name}__") else f"mcp__{server_name}__{t}"
        for t in allowed_tools
    ]
    write_whitelist_guard(guard_path, full_allowed, dispatch_log)

    patch_lines = [
        "- insert:",
        f"    - id: mcp-{server_name}",
        "      name: '@deepseek-ai/dsh-mcp-client'",
        "      config:",
        f"        serverName: {server_name}",
        "        transport: stdio",
        f"        command: {json.dumps(lab_server_command[0])}",
        f"        args: {json.dumps(lab_server_command[1:])}",
        "    - id: isolated-lab-guard",
        f"      name: {json.dumps(str(guard_path))}",
    ]
    for disabled_id in (
        "tool-bash", "tool-pwsh", "tool-jobs", "tool-fs", "tool-fs-search",
        "tool-web", "tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-workflow",
    ):
        patch_lines.append(f"- id: {disabled_id}\n  disabled: true")
    for cred_id in ("credentials", "authorization", "deepseek-account"):
        patch_lines.append(f"- id: {cred_id}\n  disabled: false")

    patch_path = work_dir / "lab.cordis.patch.yml"
    patch_path.write_text("\n".join(patch_lines) + "\n", encoding="utf-8")

    # Copy credentials cleanly if available while isolating session history
    src_state = DEFAULT_DSH_APP / "state"
    if src_state.is_dir():
        for cred in ("credentials.json", "auth.json", "config.json"):
            s = src_state / cred
            if s.is_file() and not (state_dir / cred).exists():
                shutil.copy2(s, state_dir / cred)

    env = dict(os.environ)
    if DEFAULT_NODE_BIN.is_dir():
        env["PATH"] = f"{DEFAULT_NODE_BIN}:{env.get('PATH', '')}"
    env["DSH_HOME"] = str(state_dir)
    env["DSH_TELEMETRY_DISABLED"] = "1"
    if extra_env:
        env.update(extra_env)

    diag_log = work_dir / "diagnostics.log"
    try:
        with diag_log.open("wb") as log_fh:
            proc = subprocess.run(
                [str(dsh_bin), "--profile", "headless", "--patch", str(patch_path), prompt_text],
                cwd=str(ws_dir),
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                timeout=timeout_seconds,
            )
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        exit_code = -1

    result: Dict[str, Any] = {
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "work_dir": str(work_dir),
        "patch_path": str(patch_path),
        "dispatch_log": str(dispatch_log),
    }
    if post_grade_fn is not None:
        result["grade"] = post_grade_fn(work_dir)
    return result
