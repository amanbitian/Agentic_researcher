"""Run lifecycle operations. All transitions are explicit and idempotent."""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.database import dumps, new_id, now
from app.inference.contracts import Plan
from app.observability.events import emit
from app.orchestration import queue
from app.orchestration.budgets import PRESETS


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=8, max_length=4000)
    mode: Literal["quick", "standard", "deep", "exhaustive"] = "standard"
    scope: Literal["web", "local", "mixed"] = "web"
    collections: list[str] = Field(default_factory=list, max_length=20)
    date_from: str = Field("", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    language: str = Field("en", max_length=12)
    source_types: list[Literal["web", "paper", "repository", "model_card"]] = Field(default_factory=list)
    review_plan: bool = False
    template: Literal["research", "literature_review", "comparison", "decision_support", "fact_check",
                      "experiment", "update"] = "research"
    budgets: dict[str, float] = Field(default_factory=dict)
    role_aliases: dict[Literal["fast", "reasoning"], str] = Field(default_factory=dict)

    @field_validator("goal")
    @classmethod
    def trimmed(cls, value: str) -> str:
        if len(value.strip()) < 8:
            raise ValueError("goal is too short")
        return value.strip()


class StateError(Exception):
    pass


def create_run(svc, request: RunRequest, *, idempotency_key: str | None = None, parent_run_id: str | None = None,
               watchlist_id: str | None = None) -> dict[str, Any]:
    db = svc.db
    if request.scope != "web" and not request.collections:
        raise StateError("local or mixed scope needs at least one library collection")
    if svc.settings.local_only and request.scope != "local":
        raise StateError("local-only mode is on: choose local scope or turn it off in Settings")
    for collection in request.collections:
        if not db.one("SELECT 1 FROM collections WHERE id=?", (collection,)):
            raise StateError(f"unknown collection {collection}")
    with db.tx():
        if idempotency_key:
            existing = db.one("SELECT * FROM runs WHERE idempotency_key=?", (idempotency_key,))
            if existing:
                return existing
        run_id = new_id("run")
        db.insert("runs", {"id": run_id, "goal": request.goal, "mode": request.mode, "status": "queued",
                           "created_at": now(), "updated_at": now(), "settings_version": svc.settings_version,
                           "fixture": int(svc.settings.fixture_mode), "request": dumps(request.model_dump()),
                           "idempotency_key": idempotency_key, "parent_run_id": parent_run_id,
                           "watchlist_id": watchlist_id})
        db.insert("run_versions", {"run_id": run_id, "version": 1, "request": dumps(request.model_dump()),
                                   "created_at": now()})
        queue.enqueue(db, run_id, "plan", [1], {})
        emit(db, run_id, "run_created", mode=request.mode, scope=request.scope)
    return db.one("SELECT * FROM runs WHERE id=?", (run_id,))


def get_run(svc, run_id: str) -> dict[str, Any]:
    run = svc.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if run is None:
        raise KeyError(run_id)
    return run


def set_status(svc, run_id: str, status: str, *, reason: str | None = None, error: str | None = None) -> None:
    finished = now() if status in queue.TERMINAL_RUN else None
    svc.db.run("UPDATE runs SET status=?,stop_reason=COALESCE(?,stop_reason),error=?,updated_at=?,finished_at=?,"
               "started_at=COALESCE(started_at,CASE WHEN ? IN ('planning','running') THEN ? END) WHERE id=?",
               (status, reason, error, now(), finished, status, now(), run_id))
    emit(svc.db, run_id, "status", status=status, reason=reason, error=error)


def pause(svc, run_id: str) -> dict:
    with svc.db.tx():
        run = get_run(svc, run_id)
        if run["status"] == "paused":
            return run
        if run["status"] not in queue.ACTIVE_RUN:
            raise StateError(f"cannot pause a {run['status']} run")
        set_status(svc, run_id, "paused", reason="paused_by_user")
    return get_run(svc, run_id)


def resume(svc, run_id: str) -> dict:
    with svc.db.tx():
        run = get_run(svc, run_id)
        if run["status"] in ("running", "queued", "planning"):
            return run
        if run["status"] != "paused":
            raise StateError(f"cannot resume a {run['status']} run")
        svc.db.run("UPDATE tasks SET available_at=0 WHERE run_id=? AND status='pending'", (run_id,))
        svc.db.run("UPDATE runs SET stop_reason=NULL,error=NULL WHERE id=?", (run_id,))
        set_status(svc, run_id, "running" if run["stage"] != "plan" else "queued")
    return get_run(svc, run_id)


def cancel(svc, run_id: str) -> dict:
    with svc.db.tx():
        run = get_run(svc, run_id)
        if run["status"] in ("cancelling", "cancelled"):
            return run
        if run["status"] in queue.TERMINAL_RUN:
            raise StateError(f"run already {run['status']}")
        queue.cancel_pending(svc.db, run_id)
        in_flight = svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE run_id=? AND status='leased'", (run_id,))
        set_status(svc, run_id, "cancelling", reason="cancelled_by_user")
        emit(svc.db, run_id, "cancel_requested", in_flight=in_flight)
    return get_run(svc, run_id)


def retry(svc, run_id: str) -> dict:
    """Re-queue failed work of a failed/partial run; completed tasks are kept."""
    with svc.db.tx():
        run = get_run(svc, run_id)
        if run["status"] not in ("failed", "partial", "cancelled"):
            if run["status"] in queue.ACTIVE_RUN:
                return run
            raise StateError(f"cannot retry a {run['status']} run")
        count = svc.db.run("UPDATE tasks SET status='pending',attempts=0,available_at=0,error=NULL WHERE run_id=? "
                           "AND status IN ('failed','cancelled') AND kind NOT IN ('revise')", (run_id,))
        if not count:
            raise StateError("nothing failed or cancelled to retry; use rerun for a fresh investigation")
        # Rewind to the earliest retried stage and let later stages of that round be rebuilt.
        order = ["plan", "search", "fetch", "extract", "verify", "assess", "synthesize", "publish"]
        pending = svc.db.all("SELECT kind,round FROM tasks WHERE run_id=? AND status='pending'", (run_id,))
        first = min(pending, key=lambda t: (t["round"], order.index(t["kind"])))
        later = order[order.index(first["kind"]) + 1:]
        if later:
            svc.db.run(f"DELETE FROM tasks WHERE run_id=? AND status!='pending' AND round>=? AND kind IN "
                       f"({','.join('?' * len(later))})", (run_id, first["round"], *later))
        svc.db.run("UPDATE runs SET stage=?,round=? WHERE id=?", (first["kind"], first["round"], run_id))
        svc.db.run("UPDATE runs SET stop_reason=NULL,error=NULL,finished_at=NULL WHERE id=?", (run_id,))
        set_status(svc, run_id, "running")
        emit(svc.db, run_id, "retry", tasks=count)
    return get_run(svc, run_id)


def rerun(svc, run_id: str) -> dict:
    run = get_run(svc, run_id)
    return create_run(svc, RunRequest.model_validate(json.loads(run["request"])), parent_run_id=run_id)


def current_plan(svc, run_id: str) -> dict | None:
    row = svc.db.one("SELECT * FROM plans WHERE run_id=? ORDER BY version DESC LIMIT 1", (run_id,))
    return {**row, "plan": json.loads(row["plan"])} if row else None


def save_plan(svc, run_id: str, plan: Plan, author: str) -> int:
    with svc.db.tx():
        version = 1 + svc.db.scalar("SELECT COALESCE(MAX(version),0) FROM plans WHERE run_id=?", (run_id,))
        svc.db.insert("plans", {"run_id": run_id, "version": version, "plan": dumps(plan.model_dump()),
                                "created_at": now(), "author": author})
        svc.db.run("DELETE FROM objectives WHERE run_id=?", (run_id,))
        for index, objective in enumerate(plan.objectives):
            svc.db.insert("objectives", {"id": f"obj_{run_id[4:]}_{index}", "run_id": run_id, "ord": index,
                                         "question": objective.question, "importance": objective.importance,
                                         "criteria": objective.evidence_criteria,
                                         "requirements": dumps(objective.requirements)})
    return version


def edit_plan(svc, run_id: str, plan: Plan) -> int:
    with svc.db.tx():
        run = get_run(svc, run_id)
        searched = svc.db.scalar("SELECT COUNT(*) FROM queries WHERE run_id=?", (run_id,))
        if run["status"] not in ("paused", "queued") or searched:
            raise StateError("the plan is editable only while paused and before any search has run")
        limit = int(PRESETS[run["mode"]]["max_objectives"])
        if len(plan.objectives) > limit:
            raise StateError(f"{run['mode']} mode allows at most {limit} objectives")
        version = save_plan(svc, run_id, plan, "user")
        # Planning is done; the search stage is built from this version.
        svc.db.run("UPDATE tasks SET status='done',result='{\"source\":\"user\"}' WHERE run_id=? AND kind='plan' "
                   "AND status='pending'", (run_id,))
        emit(svc.db, run_id, "plan_edited", version=version)
    return version
