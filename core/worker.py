"""Protocol-agnostic background job worker.

Dispatches runs strictly by looking up `ProtocolRegistry.get(run["protocol"])`
and running the protocol pack's declared CLI commands (`receive`, `research`, `judge`),
reading back the 3 standard contract files (`summary.json`, `events.jsonl`, `artifacts.json`).
Contains ZERO protocol-specific logic.
"""

import logging
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

from .contracts import STAGES, append_event, atomic_write_json, read_artifacts, read_json_optional, validate_stage_result
from .paths import PLATFORM_ROOT, RUNS_DIR
from .registry import ProtocolRegistry
from .routing import validate_input
from .storage import PlatformStore, RunStateConflict, sha256_file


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
        self._attempts = threading.Condition()
        self._active: set[str] = set()

    def recover_pending(self) -> None:
        for run_id in self.store.recover_pending():
            self.enqueue(run_id)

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
                logging.exception("Unhandled error dispatching run %s", run_id)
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
        # The foreground API and the queue can receive the same request. A duplicate
        # must never start another subprocess or overwrite the current attempt's files.
        with self._attempts:
            self._attempts.wait_for(lambda: run_id not in self._active)
            self._active.add(run_id)
        try:
            return self._claim_and_execute(run_id)
        except RunStateConflict:
            return self.store.get_run(run_id) or {}
        finally:
            with self._attempts:
                self._active.remove(run_id)
                self._attempts.notify_all()

    def _claim_and_execute(self, run_id: str) -> Dict[str, Any]:
        if not self.store.get_run(run_id):
            return {}
        run = self.store.transition(
            run_id, state="running", stage="fingerprint", expected_states=("queued",),
            message="核对原件指纹和协议包配置",
        )
        run_dir = RUNS_DIR / run_id
        try:
            return self._execute_claimed(run, run_dir)
        except _Stopped:
            return self.store.get_run(run_id) or {}
        except _Paused as exc:
            state, error, message = "paused", None, str(exc)
        except RunStateConflict:
            raise
        except Exception as exc:
            state, error, message = "failed", str(exc), str(exc)
        result = self.store.transition(
            run_id, state=state, stage=state, message=message, error=error,
            expected_states=("running",),
        )
        try:
            append_event(run_dir, state, message)
        except OSError:
            logging.exception("Cannot write event for run %s", run_id)
        return result

    def _execute_claimed(self, run: dict, run_dir: Path) -> Dict[str, Any]:
        run_id = run["id"]
        capture = self.store.get_capture(run["capture_id"])
        if not capture:
            raise ValueError("关联采集不存在")
        spec = self.registry.get(run["protocol"])
        options = dict(run["options"] or {})
        validate_input(spec, capture, options)
        deadline = time.monotonic() + options.get("budget_seconds", 3600)

        run_dir.mkdir(parents=True, exist_ok=True)
        append_event(run_dir, "fingerprint", f"校验采集 {capture['id']} ({capture['source_kind']})")
        src_path = Path(capture["path"])
        if not src_path.is_file():
            raise FileNotFoundError(f"采集文件不可读: {src_path}")
        if sha256_file(src_path) != capture["sha256"]:
            raise ValueError("采集原件指纹已变化，请重新登记")

        effective = {
            "sha256": capture["sha256"],
            "input_level": capture["input_level"],
            "format": options.get("format") or capture.get("format"),
            "sample_rate_hz": options.get("sample_rate_hz") or capture.get("sample_rate_hz"),
        }
        parent_run_id = run.get("parent_run_id")
        scope = run.get("scope")
        parent_run_dir = None
        if parent_run_id:
            parent = self.store.get_run(parent_run_id)
            if not parent or parent["protocol"] != spec.id or parent["state"] not in ("partial", "completed"):
                raise ValueError("Parent checkpoint must belong to the same protocol and be complete")
            parent_dir = (RUNS_DIR / parent_run_id).resolve()
            if not parent_dir.is_relative_to(RUNS_DIR.resolve()) or not parent_dir.is_dir():
                raise ValueError(f"PARENT_RUN_DIR_MISSING: parent_run_id '{parent_run_id}' artifacts unavailable")
            prior = read_json_optional(parent_dir / "manifest.json", {})
            parent_input = prior.get("effective_input")
            if parent_input is None:
                parent_input = {
                    key: parent["options"].get(key) or capture.get(key)
                    for key in effective
                }
            if parent_input != effective:
                raise ValueError("PARENT_INPUT_MISMATCH: parent sample interpretation differs")
            if prior.get("protocol_version", spec.version) != spec.version:
                raise ValueError("Parent checkpoint was written by another protocol version")
            parent_run_dir = str(parent_dir)

        manifest = {
            "run_id": run_id,
            "protocol": spec.id,
            "protocol_version": spec.version,
            "mode": run["mode"],
            "capture": capture,
            "effective_input": effective,
            "route_source": options.get("route_source", "explicit"),
            "options": options,
            "parent_run_id": parent_run_id,
            "parent_run_dir": parent_run_dir,
            "scope": scope,
            "created_at": run["created_at"],
        }
        manifest_path = run_dir / "manifest.json"
        prior = read_json_optional(manifest_path)
        if prior is not None:
            if prior.get("protocol_version") != spec.version or prior.get("capture") != capture:
                raise ValueError("Run input or protocol version changed; start a new run")
            old_effective = prior.get("effective_input") or {
                key: prior.get("options", {}).get(key) or capture.get(key)
                for key in effective
            }
            for key, value in old_effective.items():
                if value is not None and effective.get(key) != value:
                    raise ValueError(f"Cannot change {key} on resume; start a new run")
            if prior != manifest:
                atomic_write_json(run_dir / "attempts" / f"{time.time_ns()}.json", prior)
        atomic_write_json(manifest_path, manifest)

        env = dict(os.environ)
        env.update(
            SIGNAL_PLATFORM_ROOT=str(PLATFORM_ROOT), SIGNAL_RUN_ID=run_id,
            SIGNAL_RUN_DIR=str(run_dir), SIGNAL_MANIFEST=str(manifest_path),
        )
        executed_stages = []
        summary = None
        for stage in STAGES:
            cmd_base = self.registry.resolve_command(spec, stage)
            if not cmd_base or (stage != "receive" and options.get(f"skip_{stage}")):
                continue

            if time.monotonic() >= deadline:
                raise _Paused("作业预算已用尽，请补充预算后继续")
            self.store.transition(
                run_id, stage=stage, message=f"执行阶段: {spec.id}/{stage}",
                expected_states=("running",),
            )
            append_event(run_dir, stage, f"开始执行 {stage}")
            # A resumed receiver must actively republish its result. Optional
            # no-op stages are allowed to retain the receiver's current summary.
            if stage == "receive":
                for name in ("summary.json", "artifacts.json"):
                    path = run_dir / name
                    if path.exists():
                        previous = run_dir / "attempts" / f"{time.time_ns()}-{name}"
                        previous.parent.mkdir(exist_ok=True)
                        path.replace(previous)
            cmd = [*cmd_base, "--manifest", str(manifest_path), "--out", str(run_dir)]
            code = self._run_subprocess(run_id, stage, cmd, run_dir / f"stage_{stage}", deadline, env)
            if code not in (0, 2):
                raise RuntimeError(f"协议阶段 {spec.id}/{stage} 退出码 {code}")
            summary = validate_stage_result(run_dir, manifest, code)
            executed_stages.append(stage)
            if code == 2:
                return self.store.transition(
                    run_id, state="needs_input", stage=stage, expected_states=("running",),
                    message=summary.get("message") or "请补充元数据后继续", summary=summary,
                )
        if summary is None or "receive" not in executed_stages:
            raise ValueError("The protocol pack did not execute its receive stage")
        if parent_run_id and "lineage" not in summary:
            summary["lineage"] = {
                "parent_run_id": parent_run_id,
                "reused_artifacts": [],
                "recomputed_stages": executed_stages,
                "scope": scope,
            }
            atomic_write_json(run_dir / "summary.json", summary)
        final_state = summary["status"]
        artifacts = read_artifacts(run_dir)
        append_event(run_dir, "report", f"作业结束 ({final_state})，产出 {len(artifacts)} 个工件")
        return self.store.transition(
            run_id, state=final_state, stage="report", expected_states=("running",),
            message=summary.get("message") or "作业完成", summary=summary,
        )
