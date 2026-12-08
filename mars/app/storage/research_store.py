from __future__ import annotations

import json
import hashlib
import hmac
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    evidence_type TEXT NOT NULL,
    integrity_hash TEXT,
    payload_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_query ON evidence(query_id);
CREATE INDEX IF NOT EXISTS idx_evidence_claim ON evidence(claim_id);
CREATE TABLE IF NOT EXISTS observations (
    observation_key TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    repetition INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    integrity_hash TEXT,
    updated_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_observation_status ON observations(status);
CREATE TABLE IF NOT EXISTS failure_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_key TEXT NOT NULL,
    case_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    repetition INTEGER NOT NULL,
    phase TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    integrity_hash TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_failure_observation
    ON failure_events(observation_key, event_id);
CREATE INDEX IF NOT EXISTS idx_failure_phase
    ON failure_events(phase, event_id);
CREATE TABLE IF NOT EXISTS progress (
    phase TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS explanation_assessments (
    observation_key TEXT PRIMARY KEY,
    evaluator TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    integrity_hash TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


class ResearchStore:
    """Transactional source of truth for evidence, observations, and progress."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(observations)").fetchall()}
            if "integrity_hash" not in columns:
                conn.execute("ALTER TABLE observations ADD COLUMN integrity_hash TEXT")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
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
    def observation_key(case_id: str, mode: str, repetition: int, suite: str | None = None) -> str:
        return (f"{suite}|" if suite else "") + f"{case_id}|{mode}|{int(repetition)}"

    @staticmethod
    def observation_integrity(key: str, status: str, payload: dict[str, Any]) -> str:
        clean = {name: value for name, value in payload.items() if name != "integrity_verified"}
        encoded = json.dumps({"key": key, "status": status, "payload": clean}, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def put_evidence(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO evidence(
                    evidence_id, query_id, claim_id, evidence_type,
                    integrity_hash, payload_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_id) DO NOTHING
                """,
                (
                    str(payload["evidence_id"]),
                    str(payload["query_id"]),
                    str(payload["claim_id"]),
                    str(payload.get("evidence_type") or "transfer"),
                    payload.get("integrity_hash"),
                    json.dumps(payload, sort_keys=True, default=str),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT payload_json FROM evidence WHERE evidence_id = ?",
                (str(payload["evidence_id"]),),
            ).fetchone()
        return json.loads(str(row["payload_json"])) if row else payload

    def evidence_for_query(self, query_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM evidence WHERE query_id = ? ORDER BY evidence_id",
                (query_id,),
            ).fetchall()
        return [json.loads(str(row["payload_json"])) for row in rows]

    def put_observation(
        self,
        *,
        case_id: str,
        mode: str,
        repetition: int,
        status: str,
        payload: dict[str, Any],
    ) -> str:
        key = self.observation_key(case_id, mode, repetition, payload.get("suite"))
        now = datetime.now(timezone.utc).isoformat()
        integrity_hash = self.observation_integrity(key, status, payload)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO observations(
                    observation_key, case_id, mode, repetition, status,
                    payload_json, updated_at_utc
                    , integrity_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(observation_key) DO UPDATE SET
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    updated_at_utc=excluded.updated_at_utc
                    , integrity_hash=excluded.integrity_hash
                """,
                (
                    key,
                    case_id,
                    mode,
                    int(repetition),
                    status,
                    json.dumps(payload, sort_keys=True, default=str),
                    now,
                    integrity_hash,
                ),
            )
        return key

    def completed_keys(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT observation_key, status, payload_json, integrity_hash "
                "FROM observations WHERE status = 'completed'"
            ).fetchall()
        completed: set[str] = set()
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            actual = self.observation_integrity(
                str(row["observation_key"]), str(row["status"]), payload
            )
            expected = str(row["integrity_hash"] or "")
            if expected and hmac.compare_digest(expected, actual):
                completed.add(str(row["observation_key"]))
        return completed

    def record_failure(
        self,
        *,
        case_id: str,
        mode: str,
        repetition: int,
        phase: str,
        payload: dict[str, Any],
    ) -> int:
        """Append an immutable failure event that a successful retry cannot replace."""

        key = self.observation_key(case_id, mode, repetition, payload.get("suite"))
        now = datetime.now(timezone.utc).isoformat()
        record = {
            **payload,
            "observation_key": key,
            "case_id": case_id,
            "mode": mode,
            "repetition": int(repetition),
            "phase": phase,
            "created_at_utc": now,
        }
        encoded = json.dumps(
            record, sort_keys=True, default=str, separators=(",", ":")
        )
        integrity_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO failure_events(
                    observation_key, case_id, mode, repetition, phase,
                    payload_json, integrity_hash, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    case_id,
                    mode,
                    int(repetition),
                    phase,
                    encoded,
                    integrity_hash,
                    now,
                ),
            )
            event_id = int(cursor.lastrowid)
        return event_id

    def failure_events(self, phase: str | None = None) -> list[dict[str, Any]]:
        """Return integrity-checked append-only failure history."""

        with self._connect() as conn:
            if phase is None:
                rows = conn.execute(
                    "SELECT event_id, payload_json, integrity_hash "
                    "FROM failure_events ORDER BY event_id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT event_id, payload_json, integrity_hash "
                    "FROM failure_events WHERE phase = ? ORDER BY event_id",
                    (phase,),
                ).fetchall()
        output: list[dict[str, Any]] = []
        for row in rows:
            encoded = str(row["payload_json"])
            actual = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            payload = json.loads(encoded)
            payload["failure_event_id"] = int(row["event_id"])
            payload["integrity_verified"] = hmac.compare_digest(
                str(row["integrity_hash"]), actual
            )
            output.append(payload)
        return output

    def observations(self, statuses: Iterable[str] | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if statuses:
                values = list(statuses)
                placeholders = ",".join("?" for _ in values)
                rows = conn.execute(
                    f"SELECT observation_key, status, payload_json, integrity_hash FROM observations WHERE status IN ({placeholders}) "
                    "ORDER BY case_id, mode, repetition",
                    values,
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT observation_key, status, payload_json, integrity_hash FROM observations ORDER BY case_id, mode, repetition"
                ).fetchall()
        output: list[dict[str, Any]] = []
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            expected = str(row["integrity_hash"] or "")
            actual = self.observation_integrity(str(row["observation_key"]), str(row["status"]), payload)
            payload["integrity_verified"] = bool(expected and hmac.compare_digest(expected, actual))
            output.append(payload)
        return output

    def set_progress(self, phase: str, payload: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        record = {**payload, "phase": phase, "updated_at_utc": now}
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO progress(phase, payload_json, updated_at_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(phase) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (phase, json.dumps(record, sort_keys=True, default=str), now),
            )

    def put_explanation_assessment(
        self,
        observation_key: str,
        payload: dict[str, Any],
        *,
        evaluator: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
        integrity_hash = hashlib.sha256(
            f"{observation_key}|{evaluator}|{encoded}".encode("utf-8")
        ).hexdigest()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO explanation_assessments(
                    observation_key, evaluator, payload_json,
                    integrity_hash, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(observation_key) DO UPDATE SET
                    evaluator=excluded.evaluator,
                    payload_json=excluded.payload_json,
                    integrity_hash=excluded.integrity_hash,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (observation_key, evaluator, encoded, integrity_hash, now),
            )

    def explanation_assessments(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT observation_key, evaluator, payload_json, integrity_hash "
                "FROM explanation_assessments"
            ).fetchall()
        output: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = str(row["observation_key"])
            evaluator = str(row["evaluator"])
            encoded = str(row["payload_json"])
            actual = hashlib.sha256(
                f"{key}|{evaluator}|{encoded}".encode("utf-8")
            ).hexdigest()
            if hmac.compare_digest(str(row["integrity_hash"]), actual):
                output[key] = json.loads(encoded)
        return output

    def progress(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM progress ORDER BY updated_at_utc"
            ).fetchall()
        return [json.loads(str(row["payload_json"])) for row in rows]

    def checkpoint_database(self) -> None:
        with self._lock, self._connect() as conn:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity.lower() != "ok":
                raise RuntimeError(f"SQLite integrity check failed: {integrity}")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
