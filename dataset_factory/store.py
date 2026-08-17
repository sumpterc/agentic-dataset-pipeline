from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .hashing import object_sha256, write_json_atomic
from .models import DatasetSpec, ResearchEvidence, slugify


STAGE_ORDER = (
    "research",
    "approved",
    "acquire",
    "normalize",
    "sanitize",
    "index",
    "audit",
    "corpus",
    "sft",
    "rights",
    "publish",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_home() -> Path:
    return Path(os.environ.get("DATASET_FACTORY_HOME", "data/dataset_factory"))


class RunStore:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.db_path = run_dir / "run.sqlite"
        if not self.db_path.is_file():
            raise FileNotFoundError(f"run does not exist: {run_dir}")
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Apply additive migrations so pre-dashboard runs remain readable."""
        connection = sqlite3.connect(self.db_path)
        try:
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(agent_requests)").fetchall()
            }
            additions = {
                "lease_owner": "TEXT",
                "lease_expires_at": "TEXT",
                "attempts": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, declaration in additions.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE agent_requests ADD COLUMN {name} {declaration}"
                    )
            defaults = {
                "brief": self._raw_meta(connection, "question", ""),
                "run_state": "research",
                "control_state": "running",
                "control_reason": None,
            }
            for key, value in defaults.items():
                connection.execute(
                    "INSERT OR IGNORE INTO metadata VALUES (?, ?)",
                    [key, json.dumps(value, sort_keys=True)],
                )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _raw_meta(connection: sqlite3.Connection, key: str, default: Any) -> Any:
        row = connection.execute(
            "SELECT value_json FROM metadata WHERE key = ?", [key]
        ).fetchone()
        return json.loads(row[0]) if row else default

    @classmethod
    def create(
        cls,
        question: str,
        *,
        intended_uses: list[str] | None = None,
        home: Path | None = None,
    ) -> "RunStore":
        home = home or default_home()
        home.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{stamp}-{slugify(question)[:32]}-{object_sha256(question)[:8]}"
        run_dir = home / "runs" / run_id
        counter = 1
        while run_dir.exists():
            run_dir = home / "runs" / f"{run_id}-{counter}"
            counter += 1
        run_dir.mkdir(parents=True)
        connection = sqlite3.connect(run_dir / "run.sqlite")
        connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
            CREATE TABLE evidence (
                evidence_id TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE stages (
                stage TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                value_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE agent_requests (
                request_id TEXT PRIMARY KEY,
                request_type TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                response_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        metadata = {
            "run_id": run_dir.name,
            "question": question,
            "brief": question,
            "intended_uses": intended_uses or ["language-model training"],
            "created_at": utc_now(),
            "approved_spec_sha256": None,
            "run_state": "research",
            "control_state": "running",
            "control_reason": None,
        }
        connection.executemany(
            "INSERT INTO metadata VALUES (?, ?)",
            [(key, json.dumps(value, sort_keys=True)) for key, value in metadata.items()],
        )
        now = utc_now()
        connection.executemany(
            "INSERT INTO stages VALUES (?, ?, ?, ?)",
            [
                (stage, "pending", "{}", now)
                for stage in STAGE_ORDER
            ],
        )
        connection.execute(
            "UPDATE stages SET status = 'awaiting_agent' WHERE stage = 'research'"
        )
        connection.commit()
        connection.close()
        store = cls(run_dir)
        store.append_event("run_created", metadata)
        return store

    @classmethod
    def open(cls, run: str | Path, *, home: Path | None = None) -> "RunStore":
        path = Path(run)
        if not path.is_absolute() and path.parent == Path("."):
            path = (home or default_home()) / "runs" / path
        return cls(path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM metadata WHERE key = ?", [key]
            ).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?, ?)",
                [key, json.dumps(value, sort_keys=True)],
            )

    def append_event(self, event_type: str, value: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO events(event_type, value_json, created_at) VALUES (?, ?, ?)",
                [event_type, json.dumps(value, sort_keys=True), utc_now()],
            )

    def add_evidence(self, evidence: ResearchEvidence) -> str:
        value = evidence.to_dict()
        evidence_id = f"ev-{object_sha256(value)[:20]}"
        with self.connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO evidence VALUES (?, ?, ?)",
                [evidence_id, json.dumps(value, sort_keys=True), utc_now()],
            )
        self.append_event("evidence_recorded", {"evidence_id": evidence_id})
        return evidence_id

    def iter_evidence(self) -> Iterator[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT evidence_id, value_json FROM evidence ORDER BY evidence_id"
            ).fetchall()
        for row in rows:
            yield {"evidence_id": row[0], **json.loads(row[1])}

    @property
    def proposal_path(self) -> Path:
        return self.run_dir / "spec.proposed.json"

    @property
    def approved_path(self) -> Path:
        return self.run_dir / "spec.approved.json"

    def propose_spec(self, value: dict[str, Any]) -> DatasetSpec:
        spec = DatasetSpec.from_dict(value)
        write_json_atomic(self.proposal_path, spec.to_dict())
        self.set_stage("research", "complete", {"proposed_spec_sha256": spec.sha256})
        self.set_stage("approved", "awaiting_human", {"proposed_spec_sha256": spec.sha256})
        self.set_meta("run_state", "awaiting_human")
        self.append_event("spec_proposed", {"sha256": spec.sha256})
        return spec

    def proposed_spec(self) -> DatasetSpec:
        if not self.proposal_path.is_file():
            raise FileNotFoundError("no proposed specification")
        return DatasetSpec.from_dict(json.loads(self.proposal_path.read_text()))

    def approved_spec(self) -> DatasetSpec:
        if not self.approved_path.is_file():
            raise PermissionError("run has no approved specification")
        spec = DatasetSpec.from_dict(json.loads(self.approved_path.read_text()))
        if spec.sha256 != self.get_meta("approved_spec_sha256"):
            raise RuntimeError("approved specification hash mismatch")
        return spec

    def approve(self) -> DatasetSpec:
        spec = self.proposed_spec()
        write_json_atomic(self.approved_path, spec.to_dict())
        self.set_meta("approved_spec_sha256", spec.sha256)
        self.set_stage("approved", "complete", {"spec_sha256": spec.sha256})
        self.set_meta("run_state", "queued")
        self.set_meta("control_state", "running")
        self.append_event("spec_approved", {"sha256": spec.sha256})
        return spec

    def set_stage(self, stage: str, status: str, detail: dict[str, Any] | None = None) -> None:
        if stage not in STAGE_ORDER:
            raise ValueError(f"unknown stage: {stage}")
        with self.connect() as connection:
            connection.execute(
                "UPDATE stages SET status = ?, detail_json = ?, updated_at = ? WHERE stage = ?",
                [status, json.dumps(detail or {}, sort_keys=True), utc_now(), stage],
            )

    def stage_status(self, stage: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT status, detail_json, updated_at FROM stages WHERE stage = ?", [stage]
            ).fetchone()
        if row is None:
            raise ValueError(f"unknown stage: {stage}")
        return {"stage": stage, "status": row[0], "detail": json.loads(row[1]), "updated_at": row[2]}

    def request_agent(self, request_type: str, payload: dict[str, Any]) -> str:
        request_id = f"agent-{object_sha256([request_type, payload])[:20]}"
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO agent_requests
                (request_id, request_type, status, payload_json, response_json,
                 created_at, updated_at, lease_owner, lease_expires_at, attempts)
                VALUES (?, ?, 'pending', ?, NULL, ?, ?, NULL, NULL, 0)
                """,
                [request_id, request_type, json.dumps(payload, sort_keys=True), now, now],
            )
        return request_id

    def claim_agent_request(
        self, owner: str, *, lease_seconds: int = 600
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=max(30, lease_seconds))).isoformat()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT request_id FROM agent_requests
                WHERE status = 'pending'
                   OR (status = 'claimed' AND lease_expires_at < ?)
                ORDER BY created_at, request_id LIMIT 1
                """,
                [now.isoformat()],
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE agent_requests
                SET status = 'claimed', lease_owner = ?, lease_expires_at = ?,
                    attempts = attempts + 1, updated_at = ?
                WHERE request_id = ?
                """,
                [owner, expires, now.isoformat(), row[0]],
            )
            claimed = connection.execute(
                "SELECT * FROM agent_requests WHERE request_id = ?", [row[0]]
            ).fetchone()
        self.set_meta("run_state", "awaiting_agent")
        return self._agent_row(claimed)

    def current_agent_request(self, owner: str) -> dict[str, Any] | None:
        now = utc_now()
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM agent_requests
                WHERE status = 'claimed' AND lease_owner = ? AND lease_expires_at >= ?
                ORDER BY created_at, request_id LIMIT 1
                """,
                [owner, now],
            ).fetchone()
        return self._agent_row(row) if row is not None else None

    def renew_agent_request(
        self, request_id: str, owner: str, *, lease_seconds: int = 600
    ) -> None:
        expires = (
            datetime.now(timezone.utc) + timedelta(seconds=max(30, lease_seconds))
        ).isoformat()
        with self.connect() as connection:
            updated = connection.execute(
                """
                UPDATE agent_requests SET lease_expires_at = ?, updated_at = ?
                WHERE request_id = ? AND status = 'claimed' AND lease_owner = ?
                """,
                [expires, utc_now(), request_id, owner],
            ).rowcount
        if not updated:
            raise ValueError("agent request lease is not owned by this agent")

    @staticmethod
    def _agent_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "request_id": row["request_id"],
            "request_type": row["request_type"],
            "status": row["status"],
            "payload": json.loads(row["payload_json"]),
            "response": json.loads(row["response_json"])
            if row["response_json"]
            else None,
            "lease_owner": row["lease_owner"],
            "lease_expires_at": row["lease_expires_at"],
            "attempts": row["attempts"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def agent_requests(self, *, status: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM agent_requests"
        params: list[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY created_at, request_id"
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._agent_row(row) for row in rows]

    def complete_agent_request(self, request_id: str, response: dict[str, Any]) -> None:
        with self.connect() as connection:
            updated = connection.execute(
                """
                UPDATE agent_requests
                SET status = 'complete', response_json = ?, updated_at = ?
                WHERE request_id = ? AND status IN ('pending', 'claimed')
                """,
                [json.dumps(response, sort_keys=True), utc_now(), request_id],
            ).rowcount
        if not updated:
            raise ValueError(f"pending agent request not found: {request_id}")
        self.append_event("agent_request_completed", {"request_id": request_id})

    def request_control(self, action: str, reason: str | None = None) -> None:
        if action not in {"pause", "resume", "cancel"}:
            raise ValueError("control action must be pause, resume, or cancel")
        current = self.get_meta("control_state", "running")
        if current == "cancelled":
            raise ValueError("cancelled runs cannot be resumed")
        target = {
            "pause": "pause_requested",
            "resume": "running",
            "cancel": "cancel_requested",
        }[action]
        self.set_meta("control_state", target)
        self.set_meta("control_reason", reason)
        if action == "resume":
            self.set_meta("run_state", "queued")
        self.append_event("control_requested", {"action": action, "reason": reason})

    def acknowledge_control(self, state: str) -> None:
        if state not in {"running", "paused", "cancelled"}:
            raise ValueError("invalid acknowledged control state")
        self.set_meta("control_state", state)
        if state in {"paused", "cancelled"}:
            self.set_meta("run_state", state)
        self.append_event("control_acknowledged", {"state": state})

    def status(self) -> dict[str, Any]:
        with self.connect() as connection:
            stages = [
                {
                    "stage": row[0],
                    "status": row[1],
                    "detail": json.loads(row[2]),
                    "updated_at": row[3],
                }
                for row in connection.execute(
                    "SELECT stage, status, detail_json, updated_at FROM stages"
                ).fetchall()
            ]
            pending_agent = connection.execute(
                "SELECT count(*) FROM agent_requests WHERE status IN ('pending', 'claimed')"
            ).fetchone()[0]
            evidence_count = connection.execute("SELECT count(*) FROM evidence").fetchone()[0]
        stages.sort(key=lambda row: STAGE_ORDER.index(row["stage"]))
        complete_count = sum(row["status"] == "complete" for row in stages)
        incomplete = [row for row in stages if row["status"] != "complete"]
        status = {
            "run_id": self.get_meta("run_id"),
            "brief": self.get_meta("brief", self.get_meta("question")),
            "question": self.get_meta("question"),
            "run_state": self.get_meta("run_state", "research"),
            "control_state": self.get_meta("control_state", "running"),
            "control_reason": self.get_meta("control_reason"),
            "approved_spec_sha256": self.get_meta("approved_spec_sha256"),
            "evidence_count": evidence_count,
            "pending_agent_requests": pending_agent,
            "progress": {
                "completed_stages": complete_count,
                "total_stages": len(stages),
                "remaining_stages": len(stages) - complete_count,
                "next_stage": incomplete[0]["stage"] if incomplete else None,
            },
            "stages": stages,
        }
        write_json_atomic(self.run_dir / "status.json", status)
        return status
