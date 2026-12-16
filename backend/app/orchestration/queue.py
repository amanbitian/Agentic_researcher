"""Durable task queue on SQLite: deterministic keys, leases, attempts, bounded retry.
Execution is at-least-once; handlers are written to have idempotent effects."""
from __future__ import annotations

import hashlib
import json
import random
import time
from typing import Any

from app.db.database import Database, dumps, new_id, now

ACTIVE_RUN = ("queued", "planning", "running")
TERMINAL_RUN = ("completed", "partial", "failed", "cancelled")
LEASE_SECONDS = 60
# Fail-fast work goes first; later stages outrank earlier ones so finished evidence moves on.
PRIORITY = {"plan": 10, "search": 50, "fetch": 40, "extract": 30, "verify": 25, "assess": 20, "synthesize": 15,
            "publish": 10, "revise": 10}
POOLS = {"plan": "llm", "search": "search", "fetch": "fetch", "extract": "llm", "verify": "llm", "assess": "llm",
         "synthesize": "llm", "publish": "llm", "revise": "llm"}


def task_key(*parts: Any) -> str:
    return hashlib.sha256(dumps(parts).encode()).hexdigest()


def enqueue(db: Database, run_id: str, kind: str, identity: list, payload: dict, *, round_: int = 0,
            objective_id: str | None = None, priority: int | None = None, max_attempts: int = 3) -> bool:
    return bool(db.insert("tasks", {
        "id": new_id("tsk"), "run_id": run_id, "kind": kind, "key": task_key(run_id, kind, *identity),
        "round": round_, "objective_id": objective_id, "payload": dumps(payload),
        "priority": PRIORITY[kind] if priority is None else priority, "max_attempts": max_attempts,
        "created_at": now(), "updated_at": now()}, ignore=True))


def reclaim_expired(db: Database) -> int:
    """A crashed worker's lease expires; the task goes back to pending, or fails when out of attempts."""
    with db.tx():
        rows = db.all("SELECT id,attempts,max_attempts FROM tasks WHERE status='leased' AND lease_expires<?",
                      (time.time(),))
        for row in rows:
            status = "failed" if row["attempts"] >= row["max_attempts"] else "pending"
            db.run("UPDATE tasks SET status=?,lease_owner=NULL,lease_expires=NULL,error='lease expired',updated_at=? "
                   "WHERE id=?", (status, now(), row["id"]))
            db.run("UPDATE task_attempts SET finished_at=?,outcome='lease_expired' WHERE task_id=? AND outcome IS NULL",
                   (now(), row["id"]))
    return len(rows)


def claim(db: Database, owner: str, pool: str) -> dict[str, Any] | None:
    kinds = [k for k, p in POOLS.items() if p == pool]
    marks = ",".join("?" for _ in kinds)
    with db.tx():
        row = db.one(
            f"SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.status='pending' AND t.kind IN ({marks}) "
            "AND t.available_at<=? AND (r.status IN ('queued','planning','running') OR t.kind='revise') "
            "ORDER BY t.priority,t.created_at,t.id LIMIT 1", (*kinds, time.time()))
        if row is None:
            return None
        db.run("UPDATE tasks SET status='leased',lease_owner=?,lease_expires=?,attempts=attempts+1,updated_at=? "
               "WHERE id=?", (owner, time.time() + LEASE_SECONDS, now(), row["id"]))
        db.insert("task_attempts", {"task_id": row["id"], "attempt": row["attempts"] + 1, "owner": owner,
                                    "started_at": now()})
    row["attempts"] += 1
    row["payload"] = json.loads(row["payload"])
    return row


def heartbeat(db: Database, task_ids: list[str], owner: str) -> None:
    for task_id in task_ids:
        db.run("UPDATE tasks SET lease_expires=? WHERE id=? AND lease_owner=? AND status='leased'",
               (time.time() + LEASE_SECONDS, task_id, owner))


def owns(db: Database, task: dict, owner: str) -> bool:
    return bool(db.one("SELECT 1 FROM tasks WHERE id=? AND lease_owner=? AND status='leased'", (task["id"], owner)))


def finish(db: Database, task: dict, owner: str, status: str, *, result: Any = None, error: str = "",
           duration_ms: float = 0) -> bool:
    """Returns False when the lease was lost, in which case the caller's outcome is discarded."""
    with db.tx():
        if not owns(db, task, owner):
            return False
        db.run("UPDATE tasks SET status=?,result=?,error=?,lease_owner=NULL,lease_expires=NULL,updated_at=? WHERE id=?",
               (status, dumps(result) if result is not None else None, error[:500] or None, now(), task["id"]))
        db.run("UPDATE task_attempts SET finished_at=?,outcome=?,error=?,duration_ms=? WHERE task_id=? AND attempt=?",
               (now(), status, error[:500] or None, duration_ms, task["id"], task["attempts"]))
    return True


def release_for_retry(db: Database, task: dict, owner: str, error: str, delay: float, *,
                      count_attempt: bool = True) -> None:
    jittered = min(delay, 300) * (1 + random.random() * 0.25)
    with db.tx():
        if not owns(db, task, owner):
            return
        db.run("UPDATE tasks SET status='pending',lease_owner=NULL,lease_expires=NULL,available_at=?,error=?,"
               "attempts=attempts-?,updated_at=? WHERE id=?",
               (time.time() + jittered, error[:500], 0 if count_attempt else 1, now(), task["id"]))
        db.run("UPDATE task_attempts SET finished_at=?,outcome='retry',error=? WHERE task_id=? AND outcome IS NULL",
               (now(), error[:500], task["id"]))


def open_tasks(db: Database, run_id: str) -> int:
    return db.scalar("SELECT COUNT(*) FROM tasks WHERE run_id=? AND status IN ('pending','leased') AND kind!='revise'",
                     (run_id,))


def cancel_pending(db: Database, run_id: str) -> int:
    return db.run("UPDATE tasks SET status='cancelled',updated_at=? WHERE run_id=? AND status='pending'",
                  (now(), run_id))
