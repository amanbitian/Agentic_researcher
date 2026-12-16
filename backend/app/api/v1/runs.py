"""Runs, events, ledger and source inspection."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.v1.deps import page, services
from app.inference.contracts import Plan
from app.memory import cleanup
from app.observability.events import read_events
from app.orchestration import coordinator, queue, runs
from app.orchestration.budgets import PRESETS, Budget

router = APIRouter()


def _run_view(svc, run: dict) -> dict:
    counts = {r["status"]: r["n"] for r in svc.db.all("SELECT status,COUNT(*) AS n FROM tasks WHERE run_id=? GROUP BY status", (run["id"],))}
    claims = {r["status"]: r["n"] for r in svc.db.all("SELECT status,COUNT(*) AS n FROM claims WHERE run_id=? GROUP BY status", (run["id"],))}
    report = svc.db.one("SELECT r.id,MAX(v.version) AS version FROM reports r JOIN report_versions v ON v.report_id=r.id "
                        "WHERE r.run_id=? GROUP BY r.id", (run["id"],))
    return {**run, "request": json.loads(run["request"]), "fixture": bool(run["fixture"]), "task_counts": counts,
            "claim_counts": claims, "report": report}


def _get(svc, run_id: str) -> dict:
    try:
        return runs.get_run(svc, run_id)
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc


@router.get("/presets")
def presets():
    return PRESETS


@router.post("/runs", status_code=202)
def create_run(body: runs.RunRequest, idempotency_key: str | None = Header(None, max_length=120), svc=Depends(services)):
    run = runs.create_run(svc, body, idempotency_key=idempotency_key)
    return {"id": run["id"], "status": run["status"]}


@router.get("/runs")
def list_runs(status: str = "", q: str = "", paging=Depends(page), svc=Depends(services)):
    where, params = "WHERE 1=1", []
    if status:
        where += " AND status=?"
        params.append(status)
    if q:
        where += " AND goal LIKE ?"
        params.append(f"%{q}%")
    rows = svc.db.all(f"SELECT * FROM runs {where} ORDER BY created_at DESC LIMIT ? OFFSET ?", (*params, paging["limit"], paging["offset"]))
    return {"items": [_run_view(svc, r) for r in rows], "total": svc.db.scalar(f"SELECT COUNT(*) FROM runs {where}", tuple(params)), **paging}


@router.get("/runs/{run_id}")
def get_run(run_id: str, svc=Depends(services)):
    return _run_view(svc, _get(svc, run_id))


@router.delete("/runs/{run_id}", status_code=204)
def delete_run(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    cleanup.delete_run(svc, run_id)


@router.get("/runs/{run_id}/plan")
def get_plan(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    plan = runs.current_plan(svc, run_id)
    if plan is None:
        raise HTTPException(404, "no plan yet")
    return plan


@router.patch("/runs/{run_id}/plan")
def patch_plan(run_id: str, body: Plan, svc=Depends(services)):
    _get(svc, run_id)
    return {"version": runs.edit_plan(svc, run_id, body)}


@router.post("/runs/{run_id}/pause")
def pause(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    return _run_view(svc, runs.pause(svc, run_id))


@router.post("/runs/{run_id}/resume")
def resume(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    return _run_view(svc, runs.resume(svc, run_id))


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    runs.cancel(svc, run_id)
    coordinator.finalize_cancel(svc, run_id)
    return _run_view(svc, runs.get_run(svc, run_id))


@router.post("/runs/{run_id}/retry")
def retry(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    return _run_view(svc, runs.retry(svc, run_id))


@router.post("/runs/{run_id}/rerun", status_code=202)
def rerun(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    run = runs.rerun(svc, run_id)
    return {"id": run["id"], "status": run["status"]}


@router.get("/runs/{run_id}/events")
def events(run_id: str, after: int = 0, limit: int = Query(200, ge=1, le=1000), svc=Depends(services)):
    _get(svc, run_id)
    items = read_events(svc.db, run_id, after, limit)
    return {"items": items, "next_cursor": items[-1]["id"] if items else after}


@router.get("/runs/{run_id}/stream")
async def stream(run_id: str, request: Request, after: int = 0, last_event_id: str | None = Header(None), svc=Depends(services)):
    _get(svc, run_id)
    cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else after

    async def generate():
        nonlocal cursor
        beat = time.monotonic()
        while not await request.is_disconnected():
            items = read_events(svc.db, run_id, cursor, 100)
            for item in items:
                cursor = item["id"]
                yield f"id: {item['id']}\nevent: run\ndata: {json.dumps(item)}\n\n"
            if not items:
                status = svc.db.scalar("SELECT status FROM runs WHERE id=?", (run_id,))
                revising = svc.db.one("SELECT 1 FROM tasks WHERE run_id=? AND kind='revise' AND status IN ('pending','leased')", (run_id,))
                if status is None or (status in queue.TERMINAL_RUN and not revising):
                    yield "event: end\ndata: {}\n\n"
                    return
                if time.monotonic() - beat > 15:
                    beat = time.monotonic()
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/runs/{run_id}/objectives")
def objectives(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    rows = svc.db.all("SELECT * FROM objectives WHERE run_id=? ORDER BY ord", (run_id,))
    return {"items": [{**r, "coverage": json.loads(r["coverage"] or "null")} for r in rows]}


@router.get("/runs/{run_id}/tasks")
def tasks(run_id: str, status: str = "", paging=Depends(page), svc=Depends(services)):
    _get(svc, run_id)
    where, params = "WHERE run_id=?", [run_id]
    if status:
        where += " AND status=?"
        params.append(status)
    rows = svc.db.all(f"SELECT id,kind,round,objective_id,status,attempts,max_attempts,error,created_at,updated_at FROM tasks {where} "
                      "ORDER BY created_at,id LIMIT ? OFFSET ?", (*params, paging["limit"], paging["offset"]))
    return {"items": rows, "total": svc.db.scalar(f"SELECT COUNT(*) FROM tasks {where}", tuple(params)), **paging}


@router.get("/runs/{run_id}/budget")
def budget(run_id: str, svc=Depends(services)):
    run = _get(svc, run_id)
    snapshot = Budget(svc.db, run_id, coordinator.run_limits(run)).snapshot()
    usage = svc.db.one("SELECT COUNT(*) AS calls,COALESCE(SUM(input_tokens),0) AS input_tokens,COALESCE(SUM(output_tokens),0) AS output_tokens,"
                       "COALESCE(SUM(estimated),0) AS calls_without_usage,AVG(latency_ms) AS avg_latency_ms,AVG(queue_ms) AS avg_queue_ms,"
                       "AVG(ttft_ms) AS avg_ttft_ms,SUM(status!='ok') AS failed FROM llm_calls WHERE run_id=?", (run_id,))
    return {"budgets": snapshot, "model_calls": usage, "paid_calls": 0}


@router.get("/runs/{run_id}/queries")
def queries(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    rows = svc.db.all("SELECT * FROM queries WHERE run_id=? ORDER BY created_at,id", (run_id,))
    return {"items": [{**r, "providers": json.loads(r["providers"] or "{}")} for r in rows]}


@router.get("/runs/{run_id}/sources")
def sources(run_id: str, status: str = "", q: str = "", paging=Depends(page), svc=Depends(services)):
    _get(svc, run_id)
    where, params = "WHERE r.run_id=?", [run_id]
    if status:
        where += " AND r.fetch_status=?"
        params.append(status)
    if q:
        where += " AND (r.title LIKE ? OR r.url LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]
    group = f"FROM search_results r {where} GROUP BY r.candidate_key"
    rows = svc.db.all(
        "SELECT r.candidate_key,MIN(r.rank) AS discovery_rank,GROUP_CONCAT(DISTINCT r.provider) AS providers,MAX(r.title) AS title,"
        "MAX(r.url) AS url,MAX(r.doi) AS doi,MAX(r.fetch_status) AS fetch_status,MAX(r.fetch_note) AS fetch_note,MAX(r.source_id) AS source_id "
        f"{group} ORDER BY source_id IS NULL, discovery_rank LIMIT ? OFFSET ?", (*params, paging["limit"], paging["offset"]))
    for row in rows:
        if row["source_id"]:
            row["version"] = svc.db.one(
                "SELECT v.version,v.access_level,v.retraction_status,s.family_id,s.source_type FROM source_versions v JOIN sources s ON s.id=v.source_id "
                "JOIN run_sources u ON u.source_version_id=v.id WHERE u.run_id=? AND s.id=? LIMIT 1", (run_id, row["source_id"]))
    return {"items": rows, "total": svc.db.scalar(f"SELECT COUNT(*) FROM (SELECT 1 {group})", tuple(params)), **paging}


@router.get("/runs/{run_id}/claims")
def claims(run_id: str, status: str = "", objective_id: str = "", q: str = "", sort: str = "objective",
           paging=Depends(page), svc=Depends(services)):
    _get(svc, run_id)
    where, params = "WHERE c.run_id=?", [run_id]
    for column, value in (("c.status", status), ("c.objective_id", objective_id)):
        if value:
            where += f" AND {column}=?"
            params.append(value)
    if q:
        where += " AND c.proposition LIKE ?"
        params.append(f"%{q}%")
    order = {"objective": "c.objective_id,c.importance DESC,c.created_at", "status": "c.status,c.created_at",
             "newest": "c.created_at DESC"}.get(sort, "c.objective_id,c.created_at")
    rows = svc.db.all(
        "SELECT c.*,(SELECT COUNT(*) FROM evidence e WHERE e.claim_id=c.id) AS evidence_count,"
        "(SELECT COUNT(DISTINCT s.family_id) FROM evidence e JOIN source_versions v ON v.id=e.source_version_id JOIN sources s ON s.id=v.source_id "
        "WHERE e.claim_id=c.id) AS families,(SELECT MAX(relevance_raw) FROM evidence e WHERE e.claim_id=c.id) AS relevance_raw "
        f"FROM claims c {where} ORDER BY {order} LIMIT ? OFFSET ?", (*params, paging["limit"], paging["offset"]))
    return {"items": rows, "total": svc.db.scalar(f"SELECT COUNT(*) FROM claims c {where}", tuple(params)), **paging}


@router.get("/runs/{run_id}/conflicts")
def conflicts(run_id: str, svc=Depends(services)):
    _get(svc, run_id)
    return {"items": svc.db.all(
        "SELECT x.*,a.proposition AS proposition_a,b.proposition AS proposition_b FROM conflicts x JOIN claims a ON a.id=x.claim_a "
        "JOIN claims b ON b.id=x.claim_b WHERE x.run_id=? ORDER BY x.created_at", (run_id,))}


@router.get("/claims/{claim_id}/evidence")
def claim_evidence(claim_id: str, svc=Depends(services)):
    detail = svc.ledger.claim_detail(claim_id)
    if detail is None:
        raise HTTPException(404, "claim not found")
    return detail


@router.get("/evidence/{evidence_id}/context")
def evidence_context(evidence_id: str, radius: int = Query(700, ge=0, le=5000), svc=Depends(services)):
    """The exact quote with its surroundings, reconstructed from the immutable text artifact."""
    row = svc.db.one("SELECT e.*,v.text_hash,v.version,v.access_level,v.fetched_at,v.published_at,v.final_url,v.warnings,"
                     "s.id AS source_id,s.title,s.url,s.doi,s.namespace FROM evidence e JOIN source_versions v ON v.id=e.source_version_id "
                     "JOIN sources s ON s.id=v.source_id WHERE e.id=?", (evidence_id,))
    if row is None:
        raise HTTPException(404, "evidence not found")
    text = svc.artifacts.text(row.pop("text_hash"))
    start, end = row["start"], row["end"]
    return {**row, "warnings": json.loads(row["warnings"] or "[]"), "before": text[max(0, start - radius):start],
            "match": text[start:end], "after": text[end:end + radius], "integrity": text[start:end] == row["quote"]}


class Review(BaseModel):
    decision: str = Field(pattern="^(human_reviewed|disputed|unsupported|hypothesis)$")
    reason: str = Field(min_length=3, max_length=1000)
    reviewer: str = Field("owner", min_length=1, max_length=80)


@router.post("/claims/{claim_id}/review")
def review(claim_id: str, body: Review, svc=Depends(services)):
    try:
        svc.ledger.review(claim_id, body.decision, body.reason, body.reviewer)
    except KeyError as exc:
        raise HTTPException(404, "claim not found") from exc
    return svc.ledger.claim_detail(claim_id)


@router.get("/sources/{source_id}/versions/{version}")
def source_version(source_id: str, version: int, svc=Depends(services)):
    row = svc.db.one("SELECT v.*,s.title,s.url,s.doi,s.arxiv_id,s.source_type,s.family_id,s.namespace,s.metadata FROM source_versions v "
                     "JOIN sources s ON s.id=v.source_id WHERE s.id=? AND v.version=?", (source_id, version))
    if row is None:
        raise HTTPException(404, "source version not found")
    text = svc.artifacts.text(row["text_hash"])
    return {**row, "warnings": json.loads(row["warnings"] or "[]"), "metadata": json.loads(row["metadata"] or "{}"),
            "text": text[:200_000], "text_truncated": len(text) > 200_000,
            "versions": svc.db.all("SELECT version,fetched_at,access_level FROM source_versions WHERE source_id=? ORDER BY version", (source_id,)),
            "same_family": svc.db.all("SELECT id,title,url FROM sources WHERE family_id=? AND id!=? AND namespace=?",
                                      (row["family_id"], source_id, row["namespace"]))}


@router.get("/passages/{passage_id}")
def passage(passage_id: str, svc=Depends(services)):
    row = svc.db.one("SELECT p.*,s.id AS source_id,s.title,s.url,v.version,v.access_level FROM passages p "
                     "JOIN source_versions v ON v.id=p.source_version_id JOIN sources s ON s.id=v.source_id WHERE p.id=?", (passage_id,))
    if row is None:
        raise HTTPException(404, "passage not found")
    return row
