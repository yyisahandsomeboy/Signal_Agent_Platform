"""Protocol-agnostic background job worker.

Dispatches runs strictly by looking up `ProtocolRegistry.get(run["protocol"])`
and running the protocol pack's declared CLI commands (`receive`, `research`, `judge`),
reading back the 3 standard contract files (`summary.json`, `events.jsonl`, `artifacts.json`).
Contains ZERO protocol-specific logic.
"""

import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

from .contracts import append_event, atomic_write_json, read_artifacts, read_json_optional, utc_now
from .paths import PLATFORM_ROOT, RUNS_DIR
from .registry import ProtocolRegistry
from .storage import PlatformStore, sha256_file


class _Paused(Exception):
    pass


class _Stopped(Exception):
    pass


def _terminate_pg(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait()


class PlatformWorker:
    def __init__(self, store: PlatformStore, registry: ProtocolRegistry):
        self.store = store
        self.registry = registry
        self._q: "queue.Queue[str]" = queue.Queue()
        self._started = False
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._loop, daemon=True, name="platform-worker")
            self._thread.start()

    def enqueue(self, run_id: str) -> None:
        self.ensure_started()
        self._q.put(run_id)

    def _loop(self) -> None:
        while True:
            run_id = self._q.get()
            try:
                self.execute_run(run_id)
            except Exception:
                pass
            finally:
                self._q.task_done()

    def _run_subprocess(
        self,
        run_id: str,
        stage: str,
        cmd: List[str],
        stage_dir: Path,
        deadline: float,
        env: Dict[str, str],
    ) -> int:
        stage_dir.mkdir(parents=True, exist_ok=True)
        log_path = stage_dir / "execution.log"
        with log_path.open("ab") as log_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PLATFORM_ROOT),
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                while proc.poll() is None:
                    cur = self.store.get_run(run_id)
                    if not cur or cur["state"] != "running":
                        raise _Stopped()
                    if time.monotonic() >= deadline:
                        raise _Paused("本次作业预算已耗尽，已保留检查点，可补充预算续跑")
                    time.sleep(0.25)
                return proc.returncode
            finally:
                if proc.poll() is None:
                    _terminate_pg(proc)

    def execute_run(self, run_id: str) -> Dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run or run["state"] not in ("queued", "paused", "needs_input"):
            return run or {}

        capture = self.store.get_capture(run["capture_id"])
        if not capture:
            return self.store.transition(run_id, state="failed", stage="validate", error="关联采集不存在")

        spec = self.registry.get(run["protocol"])
        options = dict(run["options"] or {})
        budget_seconds = int(options.get("budget_seconds") or 3600)
        deadline = time.monotonic() + budget_seconds

        run_dir = RUNS_DIR / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        self.store.transition(
            run_id,
            state="running",
            stage="fingerprint",
            message=f"核对原件指纹并启动协议包 {spec.id}",
        )
        append_event(run_dir, "fingerprint", f"校验采集 {capture['id']} ({capture['source_kind']})")

        try:
            src_path = Path(capture["path"])
            if not src_path.is_file():
                raise FileNotFoundError(f"采集文件不可读: {src_path}")
            if sha256_file(src_path) != capture["sha256"]:
                raise ValueError("采集原件指纹已变化，请重新登记")

            # Write immutable run manifest for protocol pack CLI
            parent_run_id = run.get("parent_run_id") or options.get("parent_run_id")
            scope = run.get("scope") or options.get("scope")
            parent_run_dir = None
            if parent_run_id:
                cand_parent = (RUNS_DIR / str(parent_run_id)).resolve()
                if not str(cand_parent).startswith(str(RUNS_DIR.resolve())) or not cand_parent.is_dir():
                    raise ValueError(f"PARENT_RUN_DIR_MISSING: parent_run_id '{parent_run_id}' artifacts unavailable")
                parent_run_dir = str(cand_parent)

            manifest = {
                "run_id": run_id,
                "protocol": spec.id,
                "protocol_version": spec.version,
                "mode": run["mode"],
                "capture": capture,
                "options": options,
                "parent_run_id": parent_run_id,
                "parent_run_dir": parent_run_dir,
                "scope": scope,
                "created_at": utc_now(),
            }
            manifest_path = run_dir / "manifest.json"
            atomic_write_json(manifest_path, manifest)

            env = dict(os.environ)
            env["SIGNAL_PLATFORM_ROOT"] = str(PLATFORM_ROOT)
            env["SIGNAL_RUN_ID"] = run_id
            env["SIGNAL_RUN_DIR"] = str(run_dir)
            env["SIGNAL_MANIFEST"] = str(manifest_path)

            # Execute declared stages in deterministic order
            stage_order = ("receive", "research", "judge")
            executed_stages: List[str] = []
            for stage in stage_order:
                cmd_base = self.registry.resolve_command(spec, stage)
                if not cmd_base:
                    continue
                if stage == "research" and options.get("skip_research"):
                    continue
                if stage == "judge" and options.get("skip_judge"):
                    continue

                self.store.transition(run_id, stage=stage, message=f"执行阶段: {spec.id}/{stage}")
                append_event(run_dir, stage, f"开始执行 {stage}")
                cmd = [
                    *cmd_base,
                    "--manifest", str(manifest_path),
                    "--out", str(run_dir),
                ]
                code = self._run_subprocess(run_id, stage, cmd, run_dir / f"stage_{stage}", deadline, env)
                executed_stages.append(stage)
                if code == 2:
                    # Standard exit code 2 => protocol pack requests additional operator metadata
                    summary = read_json_optional(run_dir / "summary.json", {})
                    msg = summary.get("message") or "需要操作员补充采样率或格式元数据后继续"
                    return self.store.transition(
                        run_id,
                        state="needs_input",
                        stage=stage,
                        message=msg,
                        summary=summary,
                    )
                if code != 0:
                    raise RuntimeError(f"协议阶段 {spec.id}/{stage} 退出码 {code}")

            summary = read_json_optional(run_dir / "summary.json", {})
            artifacts = read_artifacts(run_dir)
            if not summary:
                summary = {
                    "contract_version": "1.0",
                    "run_id": run_id,
                    "protocol": spec.id,
                    "status": "completed",
                    "input_sha256": capture["sha256"],
                    "metrics": {"executed_stages": executed_stages, "artifact_count": len(artifacts)},
                    "message": "执行完成",
                    "protocol_data": {},
                }
                if parent_run_id:
                    summary["lineage"] = {
                        "parent_run_id": parent_run_id,
                        "reused_artifacts": [],
                        "recomputed_stages": executed_stages,
                        "scope": scope,
                    }
                atomic_write_json(run_dir / "summary.json", summary)
            elif parent_run_id and "lineage" not in summary:
                summary["lineage"] = {
                    "parent_run_id": parent_run_id,
                    "reused_artifacts": [],
                    "recomputed_stages": executed_stages,
                    "scope": scope,
                }
                atomic_write_json(run_dir / "summary.json", summary)

            final_state = "partial" if summary.get("status") == "partial" else "completed"
            append_event(run_dir, "report", f"作业结束 ({final_state})，产出 {len(artifacts)} 个工件")
            return self.store.transition(
                run_id,
                state=final_state,
                stage="report",
                message=summary.get("message") or "作业完成",
                summary=summary,
            )
        except _Paused as exc:
            append_event(run_dir, "paused", str(exc))
            return self.store.transition(run_id, state="paused", stage="paused", message=str(exc))
        except _Stopped:
            append_event(run_dir, "cancelled", "作业已被操作员取消")
            return self.store.transition(run_id, state="cancelled", stage="cancelled", message="已取消")
        except Exception as exc:
            append_event(run_dir, "failed", str(exc))
            return self.store.transition(run_id, state="failed", stage="failed", error=str(exc), message=str(exc))
