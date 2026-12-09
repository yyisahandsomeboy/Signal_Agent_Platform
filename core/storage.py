"""Protocol-agnostic SQLite persistence for captures, runs, and stage events.

Includes forward-compatible capture metadata columns for real-time receiver
ingestion (`source_kind`, `source_id`, `captured_at_utc`, `rf_meta`, `trigger_meta`)
and generic `protocol` routing on runs.
"""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, Iterator, List, Optional
import uuid

from .contracts import utc_now
from .paths import DB_PATH, ensure_runtime_dirs


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS captures (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    input_level TEXT NOT NULL,
    format TEXT,
    sample_rate_hz REAL,
    metadata_source TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'offline_file',
    source_id TEXT,
    captured_at_utc TEXT,
    rf_meta_json TEXT NOT NULL DEFAULT '{}',
    trigger_meta_json TEXT NOT NULL DEFAULT '{}',
    protocol_hint TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    capture_id TEXT NOT NULL,
    protocol TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'standard',
    state TEXT NOT NULL,
    stage TEXT NOT NULL,
    request_key TEXT,
    request_fingerprint TEXT,
    options_json TEXT NOT NULL DEFAULT '{}',
    summary_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(capture_id) REFERENCES captures(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_request_key
    ON runs(request_key) WHERE request_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    time TEXT NOT NULL,
    stage TEXT NOT NULL,
    message TEXT NOT NULL,
    extra_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(run_id) REFERENCES runs(id)
);
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class IdempotencyConflict(ValueError):
    """Raised when a reused request_key has conflicting run parameters."""


class PlatformStore:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = Path(db_path)
        self.lock = threading.RLock()
        ensure_runtime_dirs()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Recover any orphaned running jobs after process restart
            conn.execute(
                "UPDATE runs SET state='paused', stage='interrupted', "
                "message='服务重启前运行中断，可恢复续跑', updated_at=? WHERE state='running'",
                (utc_now(),),
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    @staticmethod
    def _row_to_capture(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "label": row["label"],
            "path": row["path"],
            "sha256": row["sha256"],
            "size": row["size"],
            "input_level": row["input_level"],
            "format": row["format"],
            "sample_rate_hz": row["sample_rate_hz"],
            "metadata_source": row["metadata_source"],
            "source_kind": row["source_kind"],
            "source_id": row["source_id"],
            "captured_at_utc": row["captured_at_utc"],
            "rf_meta": json.loads(row["rf_meta_json"] or "{}"),
            "trigger_meta": json.loads(row["trigger_meta_json"] or "{}"),
            "protocol_hint": row["protocol_hint"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
        opts = json.loads(row["options_json"] or "{}")
        return {
            "id": row["id"],
            "capture_id": row["capture_id"],
            "protocol": row["protocol"],
            "mode": row["mode"],
            "state": row["state"],
            "stage": row["stage"],
            "request_key": row["request_key"],
            "parent_run_id": opts.get("parent_run_id"),
            "scope": opts.get("scope"),
            "options": opts,
            "summary": json.loads(row["summary_json"] or "{}"),
            "error": row["error"],
            "message": row["message"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def upsert_capture(
        self,
        *,
        path: Path,
        label: Optional[str] = None,
        input_level: str = "raw_iq",
        fmt: Optional[str] = None,
        sample_rate_hz: Optional[float] = None,
        metadata_source: str = "operator",
        source_kind: str = "offline_file",
        source_id: Optional[str] = None,
        captured_at_utc: Optional[str] = None,
        rf_meta: Optional[Dict[str, Any]] = None,
        trigger_meta: Optional[Dict[str, Any]] = None,
        protocol_hint: Optional[str] = None,
        capture_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved = Path(path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Capture file does not exist: {resolved}")
        digest = sha256_file(resolved)
        size = resolved.stat().st_size
        cid = capture_id or f"cap-{digest[:16]}"
        now = utc_now()
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM captures WHERE id=?", (cid,)).fetchone()
            if existing:
                # Preserve original capture unless explicit missing metadata is filled in
                new_fs = sample_rate_hz if sample_rate_hz is not None else existing["sample_rate_hz"]
                new_fmt = fmt if fmt is not None else existing["format"]
                new_label = label or existing["label"]
                conn.execute(
                    "UPDATE captures SET label=?, format=?, sample_rate_hz=?, protocol_hint=COALESCE(?, protocol_hint) WHERE id=?",
                    (new_label, new_fmt, new_fs, protocol_hint, cid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO captures (
                        id, label, path, sha256, size, input_level, format, sample_rate_hz,
                        metadata_source, source_kind, source_id, captured_at_utc,
                        rf_meta_json, trigger_meta_json, protocol_hint, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        label or resolved.name,
                        str(resolved),
                        digest,
                        size,
                        input_level,
                        fmt,
                        sample_rate_hz,
                        metadata_source,
                        source_kind,
                        source_id,
                        captured_at_utc or now,
                        json.dumps(rf_meta or {}, ensure_ascii=False),
                        json.dumps(trigger_meta or {}, ensure_ascii=False),
                        protocol_hint,
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM captures WHERE id=?", (cid,)).fetchone()
            return self._row_to_capture(row)

    def list_captures(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM captures ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_capture(r) for r in rows]

    def get_capture(self, capture_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM captures WHERE id=?", (capture_id,)).fetchone()
            return self._row_to_capture(row) if row else None

    def create_run(
        self,
        *,
        capture_id: str,
        protocol: str,
        mode: str = "standard",
        options: Optional[Dict[str, Any]] = None,
        request_key: Optional[str] = None,
        parent_run_id: Optional[str] = None,
        scope: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        opts = dict(options or {})
        opts.setdefault("budget_seconds", 3600)
        if parent_run_id is not None:
            opts["parent_run_id"] = str(parent_run_id)
        if scope is not None:
            opts["scope"] = dict(scope)
        eff_parent = opts.get("parent_run_id")

        if eff_parent:
            parent_run = self.get_run(str(eff_parent))
            if not parent_run:
                raise ValueError(f"PARENT_RUN_NOT_FOUND: parent_run_id '{eff_parent}' does not exist")
            parent_cap = self.get_capture(parent_run["capture_id"])
            cur_cap = self.get_capture(capture_id)
            if (
                not parent_cap
                or not cur_cap
                or parent_run["capture_id"] != capture_id
                or parent_cap["sha256"] != cur_cap["sha256"]
            ):
                raise ValueError(
                    f"PARENT_INPUT_MISMATCH: parent_run_id '{eff_parent}' capture/input_sha256 does not match '{capture_id}'"
                )

        fingerprint_obj = {
            "capture_id": capture_id,
            "protocol": protocol,
            "mode": mode,
            "options": opts,
        }
        fp = hashlib.sha256(json.dumps(fingerprint_obj, sort_keys=True).encode("utf-8")).hexdigest()

        with self.connect() as conn:
            if request_key:
                prev = conn.execute("SELECT * FROM runs WHERE request_key=?", (request_key,)).fetchone()
                if prev:
                    if prev["request_fingerprint"] != fp:
                        raise IdempotencyConflict(
                            f"request_key '{request_key}' already bound to different run arguments"
                        )
                    return self._row_to_run(prev)

            rid = uuid.uuid4().hex[:16]
            now = utc_now()
            conn.execute(
                """
                INSERT INTO runs (
                    id, capture_id, protocol, mode, state, stage,
                    request_key, request_fingerprint, options_json, summary_json,
                    error, message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', 'queued', ?, ?, ?, '{}', NULL, NULL, ?, ?)
                """,
                (rid, capture_id, protocol, mode, request_key, fp, json.dumps(opts, ensure_ascii=False), now, now),
            )
            conn.execute(
                "INSERT INTO run_events (run_id, time, stage, message, extra_json) VALUES (?, ?, 'queued', '作业已入队', '{}')",
                (rid, now),
            )
            row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            return self._row_to_run(row)

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 50, protocol: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if protocol:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE protocol=? ORDER BY created_at DESC LIMIT ?",
                    (protocol, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def transition(
        self,
        run_id: str,
        *,
        state: Optional[str] = None,
        stage: Optional[str] = None,
        message: Optional[str] = None,
        error: Optional[str] = None,
        summary: Optional[Dict[str, Any]] = None,
        options: Optional[Dict[str, Any]] = None,
        record_event: bool = True,
    ) -> Dict[str, Any]:
        now = utc_now()
        with self.connect() as conn:
            cur = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not cur:
                raise KeyError(f"Unknown run_id: {run_id}")
            new_state = state or cur["state"]
            new_stage = stage or cur["stage"]
            new_msg = message if message is not None else cur["message"]
            new_err = error if error is not None else cur["error"]
            new_sum = json.dumps(summary, ensure_ascii=False) if summary is not None else cur["summary_json"]
            new_opts = json.dumps(options, ensure_ascii=False) if options is not None else cur["options_json"]
            conn.execute(
                """
                UPDATE runs
                SET state=?, stage=?, message=?, error=?, summary_json=?, options_json=?, updated_at=?
                WHERE id=?
                """,
                (new_state, new_stage, new_msg, new_err, new_sum, new_opts, now, run_id),
            )
            if record_event and (message or error):
                conn.execute(
                    "INSERT INTO run_events (run_id, time, stage, message, extra_json) VALUES (?, ?, ?, ?, '{}')",
                    (run_id, now, new_stage, error or message or new_stage),
                )
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            return self._row_to_run(row)

    def get_run_events(self, run_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT time, stage, message, extra_json FROM run_events WHERE run_id=? ORDER BY id DESC LIMIT ?",
                (run_id, limit),
            ).fetchall()
            out = []
            for r in reversed(rows):
                item = {"time": r["time"], "stage": r["stage"], "message": r["message"]}
                extra = json.loads(r["extra_json"] or "{}")
                if extra:
                    item.update(extra)
                out.append(item)
            return out
