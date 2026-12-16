"""Stored schedules. They fire only while this workstation runs; missed occurrences are deduplicated."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db.database import new_id, now
from app.observability.events import log


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def create(svc, *, name: str, goal: str, mode: str, interval_hours: int, catch_up: str = "once") -> dict:
    row = {"id": new_id("wl"), "name": name, "goal": goal, "mode": mode, "interval_hours": interval_hours,
           "catch_up": catch_up, "enabled": 0, "next_run_at": None, "created_at": now(), "updated_at": now()}
    svc.db.insert("watchlists", row)
    return row


def set_enabled(svc, watchlist_id: str, enabled: bool) -> dict:
    row = svc.db.one("SELECT * FROM watchlists WHERE id=?", (watchlist_id,))
    if row is None:
        raise KeyError(watchlist_id)
    next_at = _iso(datetime.now(timezone.utc) + timedelta(hours=row["interval_hours"])) if enabled else None
    svc.db.run("UPDATE watchlists SET enabled=?,next_run_at=?,updated_at=? WHERE id=?",
               (int(enabled), next_at, now(), watchlist_id))
    return svc.db.one("SELECT * FROM watchlists WHERE id=?", (watchlist_id,))


def start_occurrence(svc, row: dict, occurrence: str, missed: int) -> str | None:
    """One schedule_runs row per occurrence makes a repeated tick harmless."""
    from app.orchestration.runs import RunRequest, create_run

    with svc.db.tx():
        if not svc.db.insert("schedule_runs", {"watchlist_id": row["id"], "occurrence": occurrence, "outcome": "started",
                                               "missed": missed, "created_at": now()}, ignore=True):
            return None
        last = svc.db.one("SELECT status FROM runs WHERE id=?", (row["last_run_id"],)) if row["last_run_id"] else None
        if last and last["status"] not in ("completed", "partial", "failed", "cancelled"):
            svc.db.run("UPDATE schedule_runs SET outcome='skipped_previous_still_open' WHERE watchlist_id=? AND occurrence=?",
                       (row["id"], occurrence))
            return None
        run = create_run(svc, RunRequest(goal=row["goal"], mode=row["mode"], template="update"),
                         idempotency_key=f"watch:{row['id']}:{occurrence}", parent_run_id=row["last_run_id"],
                         watchlist_id=row["id"])
        svc.db.run("UPDATE schedule_runs SET run_id=? WHERE watchlist_id=? AND occurrence=?", (run["id"], row["id"], occurrence))
        svc.db.run("UPDATE watchlists SET last_run_id=? WHERE id=?", (run["id"], row["id"]))
    return run["id"]


def run_due(svc, at: datetime | None = None) -> list[str]:
    at = at or datetime.now(timezone.utc)
    started = []
    for row in svc.db.all("SELECT * FROM watchlists WHERE enabled=1 AND next_run_at IS NOT NULL"):
        due = _parse(row["next_run_at"])
        if due > at:
            continue
        step = timedelta(hours=row["interval_hours"])
        missed = int((at - due) / step)
        upcoming = due + step * (missed + 1)
        svc.db.run("UPDATE watchlists SET next_run_at=? WHERE id=?", (_iso(upcoming), row["id"]))
        if missed and row["catch_up"] == "skip":
            svc.db.insert("schedule_runs", {"watchlist_id": row["id"], "occurrence": _iso(due), "outcome": "missed_skipped",
                                            "missed": missed + 1, "created_at": now()}, ignore=True)
            continue
        try:
            run_id = start_occurrence(svc, row, _iso(due), missed)
        except Exception as exc:  # a schedule problem must not stop the worker
            log.warning("watchlist %s could not start: %s", row["id"], type(exc).__name__)
            continue
        if run_id:
            started.append(run_id)
    return started


def delta(svc, watchlist_id: str) -> dict:
    """Supported claims in the latest run that earlier runs of this watchlist did not have."""
    runs = svc.db.all("SELECT id,created_at,status FROM runs WHERE watchlist_id=? ORDER BY created_at DESC", (watchlist_id,))
    if not runs:
        return {"run_id": None, "new_claims": []}
    latest = runs[0]["id"]
    previous = {r["norm"] for r in svc.db.all(
        "SELECT c.norm FROM claims c JOIN runs r ON r.id=c.run_id WHERE r.watchlist_id=? AND r.id!=?", (watchlist_id, latest))}
    claims = svc.db.all("SELECT id,proposition,norm,status FROM claims WHERE run_id=? AND status IN ('supported','disputed')", (latest,))
    return {"run_id": latest, "new_claims": [c for c in claims if c["norm"] not in previous]}
