"""Evidence-backed, revisioned annotations on completed public runs."""
import hashlib
import json
import os
from pathlib import Path

from .contracts import utc_now
from .routing import effective_input
from .storage import IdempotencyConflict


def ensure_exploration(run=None):
    if os.getenv("SIGNAL_BLIND_MODE") == "1":
        raise PermissionError("Exploration tools are unavailable to blind sessions")
    if run and (run["mode"] not in {"standard", "explore"} or run["options"].get("hide_mcs")):
        raise PermissionError("Exploration tools cannot access a sealed run")


def _text(data, name, limit=1200):
    value = data.get(name)
    if not isinstance(value, str) or not (1 <= len(value.strip()) <= limit):
        raise ValueError(f"Invalid {name}")
    return value.strip()


class Investigation:
    """A hypothesis is a claim by the operator/agent. Only measured data are observations."""

    def __init__(self, service):
        self.service = service
        with service.store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS investigation_events(
                run_id TEXT NOT NULL REFERENCES runs(id), revision INTEGER NOT NULL,
                request_key TEXT NOT NULL, request TEXT NOT NULL, event TEXT NOT NULL,
                PRIMARY KEY(run_id,revision), UNIQUE(run_id,request_key))""")

    def _detail(self, rid):
        detail = self.service.run_detail(rid)
        ensure_exploration(detail["run"])
        if detail["run"]["state"] not in ("completed", "partial"):
            raise ValueError("An experiment requires a finished run with observations")
        return detail

    def _evidence(self, detail, data):
        rid = data.get("evidence_run_id") or detail["run"]["id"]
        source = self._detail(rid)
        if (detail["capture"]["sha256"] != source["capture"]["sha256"]
                or effective_input(detail) != effective_input(source)):
            raise ValueError("Evidence must refer to the same capture interpretation")
        metric, artifact = data.get("metric"), data.get("artifact_id")
        if bool(metric) == bool(artifact):
            raise ValueError("Supply either a metric or an artifact_id")
        evidence = {"run_id": rid, "protocol": source["run"]["protocol"]}
        if metric:
            metrics = source["summary"]["metrics"]
            value = metrics.get(_text(data, "metric", 120))
            if value is None or not isinstance(value, (int, float, str)):
                raise ValueError("Missing or non-scalar metric")
            return dict(evidence, metric=metric, value=value)
        entry = next((a for a in source["artifacts"] if a["id"] == artifact), None)
        if not entry:
            raise ValueError("Unknown public artifact")
        path = self.service._safe_artifact_path(rid, entry["path"])
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return dict(evidence, artifact_id=artifact, sha256=digest)

    def read(self, rid):
        detail = self._detail(rid)
        with self.service.store.connect() as db:
            rows = db.execute(
                "SELECT event FROM investigation_events WHERE run_id=? ORDER BY revision", (rid,)
            ).fetchall()
        events = [json.loads(row["event"]) for row in rows]
        hypotheses, questions, experiments = {}, {}, []
        for event in events:
            kind = event["action"]
            if kind == "propose":
                hypotheses[event["id"]] = dict(event, status="unverified")
            elif kind == "question":
                questions[event["id"]] = event
            elif kind == "resolve":
                questions.pop(event["target_id"], None)
            else:
                experiments.append(event)
                if kind in {"support", "refute"}:
                    claim = hypotheses[event["target_id"]]
                    claim["status"] = "supported" if kind == "support" else "refuted"
                    claim["latest_evidence"] = event["evidence"]
        return {
            "run_id": rid, "revision": len(events), "input_sha256": detail["capture"]["sha256"],
            "input": effective_input(detail), "observations": detail["summary"].get("metrics", {}),
            "hypotheses": list(hypotheses.values()), "open_questions": list(questions.values()),
            "experiments": experiments, "history": events,
        }

    def append(self, rid, data):
        detail = self._detail(rid)
        key = _text(data, "request_key", 150)
        action = _text(data, "action", 30)
        expected = data.get("expected_revision")
        if type(expected) is not int or expected < 0:
            raise ValueError("Invalid expected_revision")
        if action not in {"propose", "question", "experiment", "support", "refute", "resolve"}:
            raise ValueError("Unknown research action")
        event = {"id": f"e{expected+1}", "action": action,
                 "statement": _text(data, "statement"), "time": utc_now()}
        if action in {"experiment", "support", "refute", "resolve"}:
            event["evidence"] = self._evidence(detail, data)
        if action in {"support", "refute", "resolve"}:
            event["target_id"] = _text(data, "target_id", 32)
        request = json.dumps(data, sort_keys=True, allow_nan=False)
        with self.service.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prev = db.execute(
                "SELECT request,event FROM investigation_events WHERE run_id=? AND request_key=?",
                (rid, key)
            ).fetchone()
            if prev:
                if prev["request"] != request:
                    raise IdempotencyConflict("request_key reused with a different annotation")
                return json.loads(prev["event"])
            latest = db.execute(
                "SELECT COALESCE(MAX(revision),0) FROM investigation_events WHERE run_id=?", (rid,)
            ).fetchone()[0]
            if latest != expected:
                raise IdempotencyConflict("Stale revision. Read the investigation again.")
            if "target_id" in event:
                required = "question" if action == "resolve" else "propose"
                target = db.execute(
                    """SELECT 1 FROM investigation_events WHERE run_id=?
                       AND json_extract(event,'$.id')=? AND json_extract(event,'$.action')=?""",
                    (rid, event["target_id"], required),
                ).fetchone()
                if not target:
                    raise ValueError("Unknown target or wrong target kind")
            db.execute(
                "INSERT INTO investigation_events(run_id,revision,request_key,request,event) VALUES(?,?,?,?,?)",
                (rid, expected+1, key, request, json.dumps(event, ensure_ascii=False)),
            )
        return event
