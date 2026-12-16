"""SQLite (WAL) access: per-thread connections, short write transactions, numbered migrations."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

MIGRATIONS = Path(__file__).parent / "migrations"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.migrate()

    def connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            for pragma in ("journal_mode=WAL", "foreign_keys=ON", "busy_timeout=30000", "synchronous=FULL"):
                conn.execute(f"PRAGMA {pragma}")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE write transaction. Re-entrant: nested use joins the outer one.
        Never perform network or model calls inside."""
        conn = self.connection()
        if conn.in_transaction:
            yield conn
            return
        for attempt in range(6):
            try:
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError:
                if attempt == 5:
                    raise
                time.sleep(0.05 * 2**attempt)
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def all(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection().execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        row = self.connection().execute(sql, params).fetchone()
        return dict(row) if row else None

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.connection().execute(sql, params).fetchone()
        return row[0] if row else None

    def run(self, sql: str, params: tuple | dict = ()) -> int:
        with self.tx() as conn:
            return conn.execute(sql, params).rowcount

    def insert(self, table: str, row: dict[str, Any], *, ignore: bool = False) -> int:
        """Table and column names come from code only, never from input."""
        columns = ",".join(row)
        marks = ",".join("?" for _ in row)
        verb = "INSERT OR IGNORE" if ignore else "INSERT"
        with self.tx() as conn:
            cursor = conn.execute(f"{verb} INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))
            return cursor.lastrowid if cursor.rowcount else 0

    def migrate(self) -> None:
        conn = self.connection()
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        for file in sorted(MIGRATIONS.glob("*.sql")):
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name=?", (file.name,)).fetchone():
                continue
            sql = file.read_text(encoding="utf-8")
            # One script, one transaction; a concurrent process that loses the race re-checks.
            conn.execute("BEGIN EXCLUSIVE")
            try:
                if not conn.execute("SELECT 1 FROM schema_migrations WHERE name=?", (file.name,)).fetchone():
                    buffer = ""
                    for line in sql.splitlines(keepends=True):
                        buffer += line
                        if sqlite3.complete_statement(buffer):
                            conn.execute(buffer)
                            buffer = ""
                    conn.execute("INSERT INTO schema_migrations VALUES (?,?)", (file.name, now()))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
