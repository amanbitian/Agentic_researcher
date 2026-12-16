"""Bounded worker: per-pool thread limits, lease heartbeats, cancellation, retry and backpressure.
Run with `python -m app.worker`."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid

from app.db.database import now
from app.ingest.fetcher import Cancelled
from app.inference.gateway import CallCancelled, InferenceError, InferenceUnavailable
from app.memory import watchlists
from app.observability.events import emit, log
from app.orchestration import coordinator, queue
from app.orchestration.budgets import Budget, BudgetExhausted
from app.orchestration.runs import RunRequest, set_status
from app.orchestration.stages import HANDLERS, Context
from app.providers.base import ProviderError

POOL_SIZES = {"llm": 2, "search": 3, "fetch": 4}


class Worker:
    def __init__(self, svc, *, pools: dict[str, int] | None = None):
        self.svc = svc
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.pools = pools or POOL_SIZES
        self.stop = threading.Event()
        self.active: dict[str, threading.Thread] = {}
        self.task_pool: dict[str, str] = {}
        self._last_tick = time.monotonic()
        self._last_watch = 0.0

    def _cancel_check(self, run_id: str, kind: str):
        last = [0.0, False]

        def cancelled() -> bool:
            if self.stop.is_set():
                return True
            if time.monotonic() - last[0] > 0.3:
                status = self.svc.db.scalar("SELECT status FROM runs WHERE id=?", (run_id,))
                last[0], last[1] = time.monotonic(), kind != "revise" and status in (None, "cancelling", "cancelled")
            return last[1]

        return cancelled

    def execute(self, task: dict) -> None:
        svc, db = self.svc, self.svc.db
        started = time.monotonic()
        run = db.one("SELECT * FROM runs WHERE id=?", (task["run_id"],))
        try:
            if run["status"] in ("queued",) or (run["status"] == "planning" and task["kind"] != "plan"):
                set_status(svc, run["id"], "planning" if task["kind"] == "plan" else "running")
            ctx = Context(svc, run, RunRequest.model_validate(json.loads(run["request"])), coordinator.run_limits(run),
                          task, self._cancel_check(run["id"], task["kind"]))
            result = HANDLERS[task["kind"]](ctx)
            queue.finish(db, task, self.owner, "done", result=result, duration_ms=(time.monotonic() - started) * 1000)
        except (Cancelled, CallCancelled):
            if self.stop.is_set():
                queue.release_for_retry(db, task, self.owner, "worker shutting down", 0, count_attempt=False)
            else:
                queue.finish(db, task, self.owner, "cancelled", error="cancelled")
        except BudgetExhausted as exc:
            queue.finish(db, task, self.owner, "cancelled", error=str(exc))
            if task["kind"] in coordinator.RESEARCH_KINDS or task["kind"] == "plan":
                coordinator.stop_research(svc, run["id"], f"budget_{exc.resource}")
        except InferenceUnavailable as exc:
            # Keep the work; the operator loads or configures a model and resumes.
            queue.release_for_retry(db, task, self.owner, str(exc), 5, count_attempt=False)
            if db.scalar("SELECT status FROM runs WHERE id=?", (run["id"],)) in queue.ACTIVE_RUN:
                set_status(svc, run["id"], "paused", reason="model_unavailable", error=str(exc)[:300])
        except (InferenceError, ProviderError) as exc:
            self._fail(task, str(exc), getattr(exc, "retryable", False), getattr(exc, "retry_after", 0))
        except Exception as exc:  # a bug or bad input: record it, retry a bounded number of times
            log.exception("task failed", extra={"fields": {"task": task["id"], "kind": task["kind"]}})
            self._fail(task, f"{type(exc).__name__}: {str(exc)[:200]}", True, 0)
        finally:
            coordinator.advance(svc, task["run_id"])
            coordinator.finalize_cancel(svc, task["run_id"])

    def _fail(self, task: dict, error: str, retryable: bool, retry_after: float) -> None:
        if retryable and task["attempts"] < task["max_attempts"]:
            queue.release_for_retry(self.svc.db, task, self.owner, error, retry_after or 2 ** task["attempts"])
        elif queue.finish(self.svc.db, task, self.owner, "failed", error=error):
            emit(self.svc.db, task["run_id"], "task_failed", kind=task["kind"], error=error[:300])

    def tick(self) -> int:
        """One scheduling pass; returns how many tasks were started."""
        svc, db = self.svc, self.svc.db
        svc.refresh()
        queue.reclaim_expired(db)
        for task_id, thread in list(self.active.items()):
            if not thread.is_alive():
                del self.active[task_id]
                self.task_pool.pop(task_id, None)
        queue.heartbeat(db, list(self.active), self.owner)
        elapsed = time.monotonic() - self._last_tick
        if elapsed >= 1:
            self._last_tick = time.monotonic()
            db.run("UPDATE runs SET active_seconds=active_seconds+? WHERE status IN ('planning','running')", (min(elapsed, 10),))
            for run in db.all("SELECT * FROM runs WHERE status IN ('planning','running') AND stop_reason IS NULL"):
                if run["active_seconds"] > coordinator.run_limits(run)["wall_seconds"]:
                    coordinator.stop_research(svc, run["id"], "budget_wall_seconds")
        # Recover runs interrupted between finishing a task and advancing, and drain cancellations.
        for run in db.all("SELECT id,status FROM runs WHERE status IN ('queued','planning','running','cancelling')"):
            if run["status"] == "cancelling":
                coordinator.finalize_cancel(svc, run["id"])
            else:
                coordinator.advance(svc, run["id"])
        if time.monotonic() - self._last_watch > 30:
            self._last_watch = time.monotonic()
            watchlists.run_due(svc)
        started = 0
        for pool, size in self.pools.items():
            while sum(1 for p in self.task_pool.values() if p == pool) < size:
                task = queue.claim(db, self.owner, pool)
                if task is None:
                    break
                thread = threading.Thread(target=self.execute, args=(task,), daemon=True)
                self.active[task["id"]], self.task_pool[task["id"]] = thread, pool
                thread.start()
                started += 1
        if not self.active and not db.one("SELECT 1 FROM runs WHERE status IN ('queued','planning','running','cancelling')"):
            released = svc.gateway.release_loaded()
            if released:
                log.info("released models", extra={"fields": {"models": released}})
        return started

    def run_until_idle(self, timeout: float = 120) -> None:
        """For tests and one-shot use."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            started = self.tick()
            if not started and not self.active and not self.svc.db.one(
                    "SELECT 1 FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.status='pending' "
                    "AND (r.status IN ('queued','planning','running') OR t.kind='revise')"):
                return
            time.sleep(0.02)
        raise TimeoutError("worker did not become idle")

    def serve(self) -> None:
        log.info("worker started", extra={"fields": {"owner": self.owner, "at": now()}})
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("scheduler tick failed")
                time.sleep(2)
            self.stop.wait(0.25)
        for thread in self.active.values():
            thread.join(10)
