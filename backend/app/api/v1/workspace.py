"""Reports, library, watchlists, experiments, analysis, feedback."""
from __future__ import annotations

import difflib

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.v1.deps import page, services
from app.db.database import new_id, now
from app.evidence import checks
from app.experiments import service as experiments
from app.ingest import library
from app.ingest.parsers import ParseError
from app.ingest.store import delete_source
from app.memory import cleanup
from app.memory import graph, watchlists
from app.orchestration import queue
from app.synthesis import exports, report

router = APIRouter()


# ---- reports -------------------------------------------------------------
def _report(svc, report_id: str, version: int | None = None) -> dict:
    data = report.load(svc, report_id, version)
    if data is None:
        raise HTTPException(404, "report version not found")
    return data


@router.get("/reports")
def reports(paging=Depends(page), svc=Depends(services)):
    rows = svc.db.all(
        "SELECT r.id,r.run_id,r.title,r.template,r.created_at,v.version,v.status,u.fixture FROM reports r JOIN runs u ON u.id=r.run_id "
        "JOIN report_versions v ON v.report_id=r.id AND v.version=(SELECT MAX(version) FROM report_versions WHERE report_id=r.id) "
        "ORDER BY v.created_at DESC LIMIT ? OFFSET ?", (paging["limit"], paging["offset"]))
    return {"items": rows, "total": svc.db.scalar("SELECT COUNT(*) FROM reports"), **paging}


@router.get("/reports/{report_id}")
def latest_report(report_id: str, svc=Depends(services)):
    return _report(svc, report_id)


@router.get("/reports/{report_id}/versions/{version}")
def report_version(report_id: str, version: int, svc=Depends(services)):
    return _report(svc, report_id, version)


@router.get("/reports/{report_id}/sections")
def report_sections(report_id: str, version: int | None = None, svc=Depends(services)):
    return {"items": _report(svc, report_id, version)["sections"]}


@router.get("/reports/{report_id}/diff")
def report_diff(report_id: str, a: int, b: int, svc=Depends(services)):
    left, right = exports.to_markdown(_report(svc, report_id, a)), exports.to_markdown(_report(svc, report_id, b))
    return {"diff": list(difflib.unified_diff(left.splitlines(), right.splitlines(), f"v{a}", f"v{b}", lineterm="", n=2))}


class Revision(BaseModel):
    instruction: str = Field("", max_length=600)


@router.post("/reports/{report_id}/sections/{section_id}/revise", status_code=202)
def revise(report_id: str, section_id: str, body: Revision, svc=Depends(services)):
    data = _report(svc, report_id)
    section = next((s for s in data["sections"] if s["section_id"] == section_id), None)
    if section is None:
        raise HTTPException(404, "section not found")
    if not section.get("objective_id"):
        raise HTTPException(409, "this section is assembled from the others and cannot be regenerated directly")
    if svc.db.one("SELECT 1 FROM tasks WHERE run_id=? AND kind='revise' AND status IN ('pending','leased')", (data["run_id"],)):
        raise HTTPException(409, "a revision is already in progress")
    queue.enqueue(svc.db, data["run_id"], "revise", [section_id, data["version"], new_id("rv")],
                  {"report_id": report_id, "section_id": section_id, "instruction": body.instruction}, max_attempts=2)
    return {"queued": True, "from_version": data["version"]}


class ExportRequest(BaseModel):
    format: str
    version: int | None = None


@router.post("/reports/{report_id}/export")
def create_export(report_id: str, body: ExportRequest, svc=Depends(services)):
    try:
        return exports.export(svc, report_id, body.format, body.version)
    except KeyError as exc:
        raise HTTPException(404, "report not found") from exc


@router.get("/exports/{export_id}")
def download(export_id: str, svc=Depends(services)):
    row = svc.db.one("SELECT * FROM exports WHERE id=?", (export_id,))
    if row is None:
        raise HTTPException(404, "export not found")
    path = svc.settings.data_path / "exports" / f"{row['id']}.{row['format']}"
    if not path.is_file():
        raise HTTPException(410, "export file is gone; create it again")
    return FileResponse(path, media_type=exports.FORMATS[row["format"]], filename=f"report-v{row['version']}.{row['format']}",
                        headers={"X-Content-SHA256": row["sha256"], "X-Content-Type-Options": "nosniff"})


# ---- library -------------------------------------------------------------
class NewCollection(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class ImportPath(BaseModel):
    path: str = Field(min_length=1, max_length=1000)


@router.get("/collections")
def collections(svc=Depends(services)):
    return {"items": svc.db.all("SELECT c.*,COUNT(m.source_id) AS sources FROM collections c LEFT JOIN collection_members m "
                                "ON m.collection_id=c.id GROUP BY c.id ORDER BY c.name")}


@router.post("/collections", status_code=201)
def new_collection(body: NewCollection, svc=Depends(services)):
    return library.create_collection(svc, body.name)


@router.get("/collections/{collection_id}/sources")
def collection_sources(collection_id: str, paging=Depends(page), svc=Depends(services)):
    rows = svc.db.all(
        "SELECT s.id,s.title,s.family_id,m.path,m.added_at,MAX(v.version) AS version,COUNT(v.id) AS versions FROM collection_members m "
        "JOIN sources s ON s.id=m.source_id JOIN source_versions v ON v.source_id=s.id WHERE m.collection_id=? GROUP BY s.id "
        "ORDER BY m.added_at DESC LIMIT ? OFFSET ?", (collection_id, paging["limit"], paging["offset"]))
    return {"items": rows, **paging}


@router.post("/collections/{collection_id}/imports")
def import_path(collection_id: str, body: ImportPath, svc=Depends(services)):
    try:
        return library.import_path(svc, collection_id, body.path)
    except KeyError as exc:
        raise HTTPException(404, "collection not found") from exc


@router.post("/collections/{collection_id}/upload")
def upload(collection_id: str, file: UploadFile = File(...), svc=Depends(services)):
    name = (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1][:200]
    data = file.file.read(svc.settings.fetch.max_bytes + 1)
    try:
        result = library.ingest_bytes(svc, collection_id, name, data, f"upload:{name}")
    except KeyError as exc:
        raise HTTPException(404, "collection not found") from exc
    except ParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    svc.retriever.process_outbox(1000)
    return result


@router.delete("/collections/{collection_id}", status_code=204)
def remove_collection(collection_id: str, svc=Depends(services)):
    try:
        cleanup.delete_collection(svc, collection_id)
    except KeyError as exc:
        raise HTTPException(404, "collection not found") from exc


@router.delete("/sources/{source_id}", status_code=204)
def remove_source(source_id: str, svc=Depends(services)):
    row = svc.db.one("SELECT namespace FROM sources WHERE id=?", (source_id,))
    if row is None:
        raise HTTPException(404, "source not found")
    if not row["namespace"].startswith("col:"):
        raise HTTPException(409, "only library documents can be deleted here")
    delete_source(svc.db, svc.artifacts, source_id)


@router.get("/library/search")
def library_search(q: str = Query(..., min_length=2, max_length=500), collection_id: list[str] = Query([]), svc=Depends(services)):
    ids = collection_id or [r["id"] for r in svc.db.all("SELECT id FROM collections")]
    if not ids:
        return {"results": [], "mode": "lexical-only", "status": svc.retriever.status()}
    found = svc.retriever.search(q, namespaces=[f"col:{c}" for c in ids], limit=20)
    return {**found, "status": svc.retriever.status()}


@router.get("/library/graph")
def library_graph(start: str, depth: int = 2, limit: int = 200, svc=Depends(services)):
    return graph.neighbourhood(svc, start, depth, limit)


# ---- watchlists ------------------------------------------------------------
class NewWatchlist(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    goal: str = Field(min_length=8, max_length=4000)
    mode: str = Field("quick", pattern="^(quick|standard|deep|exhaustive)$")
    interval_hours: int = Field(24, ge=1, le=24 * 90)
    catch_up: str = Field("once", pattern="^(once|skip)$")


class Enabled(BaseModel):
    enabled: bool


@router.get("/watchlists")
def list_watchlists(svc=Depends(services)):
    return {"items": svc.db.all("SELECT * FROM watchlists ORDER BY created_at DESC"), "timezone": svc.settings.timezone}


@router.post("/watchlists", status_code=201)
def new_watchlist(body: NewWatchlist, svc=Depends(services)):
    return watchlists.create(svc, **body.model_dump())


@router.patch("/watchlists/{watchlist_id}")
def patch_watchlist(watchlist_id: str, body: Enabled, svc=Depends(services)):
    try:
        return watchlists.set_enabled(svc, watchlist_id, body.enabled)
    except KeyError as exc:
        raise HTTPException(404, "watchlist not found") from exc


@router.post("/watchlists/{watchlist_id}/run", status_code=202)
def run_watchlist(watchlist_id: str, svc=Depends(services)):
    row = svc.db.one("SELECT * FROM watchlists WHERE id=?", (watchlist_id,))
    if row is None:
        raise HTTPException(404, "watchlist not found")
    run_id = watchlists.start_occurrence(svc, row, f"manual:{now()[:19]}", 0)
    if run_id is None:
        raise HTTPException(409, "the previous run of this watchlist is still open")
    return {"run_id": run_id}


@router.get("/watchlists/{watchlist_id}/history")
def watchlist_history(watchlist_id: str, svc=Depends(services)):
    return {"items": svc.db.all("SELECT * FROM schedule_runs WHERE watchlist_id=? ORDER BY id DESC LIMIT 100", (watchlist_id,)),
            "delta": watchlists.delta(svc, watchlist_id)}


# ---- experiments and analysis ---------------------------------------------
class Approval(BaseModel):
    digest: str = Field(min_length=64, max_length=64)
    operator: str = Field(min_length=1, max_length=80)


def _experiment(call):
    try:
        return call()
    except KeyError as exc:
        raise HTTPException(404, "experiment not found") from exc
    except experiments.ExperimentError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/experiments")
def list_experiments(svc=Depends(services)):
    return {"availability": experiments.availability(svc),
            "items": svc.db.all("SELECT id,run_id,digest,status,created_at,updated_at,json_extract(plan,'$.hypothesis') AS hypothesis FROM experiment_plans ORDER BY created_at DESC LIMIT 100")}


@router.post("/experiments/plan", status_code=201)
def plan_experiment(body: experiments.ExperimentPlan, svc=Depends(services)):
    return experiments.create(svc, body)


@router.get("/experiments/{experiment_id}")
def get_experiment(experiment_id: str, svc=Depends(services)):
    return _experiment(lambda: experiments.get(svc, experiment_id))


@router.post("/experiments/{experiment_id}/approve")
def approve_experiment(experiment_id: str, body: Approval, svc=Depends(services)):
    return _experiment(lambda: experiments.approve(svc, experiment_id, body.digest, body.operator))


@router.post("/experiments/{experiment_id}/run")
def run_experiment(experiment_id: str, svc=Depends(services)):
    return _experiment(lambda: experiments.start(svc, experiment_id))


@router.post("/experiments/{experiment_id}/cancel")
def cancel_experiment(experiment_id: str, svc=Depends(services)):
    return _experiment(lambda: experiments.cancel(svc, experiment_id))


class Calculation(BaseModel):
    expression: str = Field(min_length=1, max_length=500)


@router.post("/analysis/calculate")
def calculate(body: Calculation):
    try:
        return {"expression": body.expression, "result": checks.calculate(body.expression)}
    except (ValueError, SyntaxError, ArithmeticError, TypeError, RecursionError) as exc:
        raise HTTPException(422, f"cannot calculate: {exc}") from exc


# ---- feedback ----------------------------------------------------------------
class Feedback(BaseModel):
    target_type: str = Field(pattern="^(run|report|section|claim|source)$")
    target_id: str = Field(min_length=3, max_length=80)
    version: int | None = None
    label: str = Field(min_length=1, max_length=60)
    rating: int | None = Field(None, ge=1, le=5)
    reason: str = Field("", max_length=2000)


@router.post("/feedback", status_code=201)
def add_feedback(body: Feedback, svc=Depends(services)):
    table = {"run": ("runs", "id"), "report": ("reports", "id"), "section": ("report_sections", "section_id"),
             "claim": ("claims", "id"), "source": ("sources", "id")}[body.target_type]
    if not svc.db.one(f"SELECT 1 FROM {table[0]} WHERE {table[1]}=?", (body.target_id,)):
        raise HTTPException(404, "feedback target not found")
    row_id = svc.db.insert("feedback", {**body.model_dump(), "created_at": now()})
    return {"id": row_id}


@router.get("/feedback")
def list_feedback(target_id: str = "", svc=Depends(services)):
    if target_id:
        return {"items": svc.db.all("SELECT * FROM feedback WHERE target_id=? ORDER BY id DESC LIMIT 100", (target_id,))}
    return {"items": svc.db.all("SELECT * FROM feedback ORDER BY id DESC LIMIT 100")}
