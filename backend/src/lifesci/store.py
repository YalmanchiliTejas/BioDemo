"""SQLite source blobs, immutable record revisions, and attributed audit entries."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ids import canonical_json, content_hash, iso, utc_now


class ConflictError(Exception):
    """A document changed since it was read."""


class NotFoundError(KeyError):
    """A document or page is unavailable in the requested scope."""


@dataclass(frozen=True)
class Record:
    tenant_id: str
    kind: str
    id: str
    revision: int
    state: dict[str, Any]
    content_hash: str

    def get(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)


SCHEMA = """
CREATE TABLE IF NOT EXISTS aggregate_revisions (
  tenant_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
  state TEXT NOT NULL, content_hash TEXT NOT NULL, recorded_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, kind, id, revision));
CREATE TABLE IF NOT EXISTS aggregates (
  tenant_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, kind, id),
  FOREIGN KEY (tenant_id, kind, id, revision) REFERENCES aggregate_revisions (tenant_id, kind, id, revision));
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, actor_id TEXT NOT NULL,
  action TEXT NOT NULL, aggregate_kind TEXT NOT NULL, aggregate_id TEXT NOT NULL,
  revision INTEGER NOT NULL, before_hash TEXT, after_hash TEXT NOT NULL, reason TEXT,
  occurred_at TEXT NOT NULL, details TEXT NOT NULL, prev_hash TEXT);
CREATE INDEX IF NOT EXISTS audit_aggregate ON audit (tenant_id, aggregate_kind, aggregate_id);
CREATE TABLE IF NOT EXISTS blobs (
  tenant_id TEXT NOT NULL, digest TEXT NOT NULL, content BLOB NOT NULL, media_type TEXT,
  stored_at TEXT NOT NULL, PRIMARY KEY (tenant_id, digest));
""" + "".join(
    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table} "
    f"BEGIN SELECT RAISE(ABORT, 'append-only table {table}'); END;\n"
    for table in ("audit", "aggregate_revisions", "blobs") for action in ("UPDATE", "DELETE")
)

CURRENT = (
    "SELECT a.id, a.revision, r.state, r.content_hash FROM aggregates a JOIN aggregate_revisions r "
    "USING (tenant_id, kind, id, revision) WHERE a.tenant_id=? AND a.kind=?"
)


class Transaction:
    def __init__(self, store: RecordStore, actor_id: str | None):
        self._store = store
        self._actor_id = actor_id

    def get(self, tenant_id: str, kind: str, id: str) -> Record | None:
        rows = self._store.query(f"{CURRENT} AND a.id=?", (tenant_id, kind, id))
        return Record(tenant_id, kind, id, rows[0][1], json.loads(rows[0][2]), rows[0][3]) if rows else None

    def require(self, tenant_id: str, kind: str, id: str) -> Record:
        record = self.get(tenant_id, kind, id)
        if record is None:
            raise NotFoundError(f"{kind}:{id}")
        return record

    def list(self, tenant_id: str, kind: str) -> list[Record]:
        rows = self._store.query(f"{CURRENT} ORDER BY r.recorded_at, a.id", (tenant_id, kind))
        return [Record(tenant_id, kind, id, revision, json.loads(state), digest) for id, revision, state, digest in rows]

    def put(self, tenant_id: str, kind: str, id: str, state: dict[str, Any], *,
            expected_revision: int | None, action: str, reason: str | None = None,
            details: dict[str, Any] | None = None) -> Record:
        connection = self._writable()
        current = self.get(tenant_id, kind, id)
        revision = current.revision if current else None
        if revision != expected_revision:
            raise ConflictError(f"Expected revision {expected_revision}, found {revision}. Refresh and try again.")
        next_revision = (revision or 0) + 1
        digest = content_hash(state)
        now = iso(utc_now())
        connection.execute(
            "INSERT INTO aggregate_revisions (tenant_id, kind, id, revision, state, content_hash, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (tenant_id, kind, id, next_revision, canonical_json(state), digest, now))
        connection.execute(
            "INSERT INTO aggregates (tenant_id, kind, id, revision) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, kind, id) DO UPDATE SET revision=excluded.revision",
            (tenant_id, kind, id, next_revision))
        connection.execute(
            "INSERT INTO audit (tenant_id, actor_id, action, aggregate_kind, aggregate_id, revision, "
            "before_hash, after_hash, reason, occurred_at, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tenant_id, self._actor_id, action, kind, id, next_revision, current.content_hash if current else None,
             digest, reason, now, canonical_json(details or {})))
        return Record(tenant_id, kind, id, next_revision, state, digest)

    def put_blob(self, tenant_id: str, content: bytes, media_type: str) -> str:
        digest = content_hash(content)
        self._writable().execute(
            "INSERT INTO blobs (tenant_id, digest, content, media_type, stored_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, digest) DO NOTHING", (tenant_id, digest, content, media_type, iso(utc_now())))
        return digest

    def get_blob(self, tenant_id: str, digest: str) -> bytes | None:
        rows = self._store.query("SELECT content FROM blobs WHERE tenant_id=? AND digest=?", (tenant_id, digest))
        return rows[0][0] if rows else None

    def audit(self, tenant_id: str, kind: str, id: str) -> list[dict]:
        return [dict(row) for row in self._store.query(
            "SELECT * FROM audit WHERE tenant_id=? AND aggregate_kind=? AND aggregate_id=? ORDER BY seq DESC",
            (tenant_id, kind, id))]

    def _writable(self) -> sqlite3.Connection:
        if self._actor_id is None or not self._store.connection.in_transaction:
            raise RuntimeError("Writes require an attributed transaction.")
        return self._store.connection


class RecordStore:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            db_path = Path(path).expanduser()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(db_path, os.O_CREAT | os.O_RDONLY, 0o600)
            os.close(descriptor)
            path = str(db_path)
        self.connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript(SCHEMA)
        self._lock = threading.RLock()

    def read(self) -> Transaction:
        return Transaction(self, None)

    def query(self, sql: str, args: tuple) -> list[sqlite3.Row]:
        with self._lock:
            return self.connection.execute(sql, args).fetchall()

    @contextmanager
    def transaction(self, actor_id: str):
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield Transaction(self, actor_id)
                self.connection.commit()
            except BaseException:
                self.connection.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self.connection.close()
