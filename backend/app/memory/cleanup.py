"""User-driven deletion. Only rows and files inside the managed data directory are touched."""
from __future__ import annotations

from app.db.database import dumps, now
from app.ingest.store import delete_source
from app.orchestration import queue
from app.orchestration.runs import StateError


def _audit(svc, action: str, detail: dict) -> None:
    svc.db.insert("audit_log", {"ts": now(), "actor": "operator", "action": action, "detail": dumps(detail)})


def delete_run(svc, run_id: str) -> None:
    """Remove a finished or paused investigation, its ledger, reports and exports, then orphaned web sources."""
    db = svc.db
    with db.tx():
        run = db.one("SELECT status FROM runs WHERE id=?", (run_id,))
        if run is None:
            raise KeyError(run_id)
        if run["status"] not in queue.TERMINAL_RUN and run["status"] != "paused":
            raise StateError("cancel or pause the investigation before deleting it")
        exports = db.all("SELECT x.path FROM exports x JOIN reports r ON r.id=x.report_id WHERE r.run_id=?", (run_id,))
        claims = [c["id"] for c in db.all("SELECT id FROM claims WHERE run_id=?", (run_id,))]
        for claim_id in claims:
            db.run("DELETE FROM relations WHERE src=? OR dst=?", (claim_id, claim_id))
        db.run("UPDATE runs SET parent_run_id=NULL WHERE parent_run_id=?", (run_id,))
        db.run("UPDATE watchlists SET last_run_id=NULL WHERE last_run_id=?", (run_id,))
        db.run("DELETE FROM runs WHERE id=?", (run_id,))
        db.run("DELETE FROM caches")  # rebuildable, and may quote the deleted material
        _audit(svc, "run_deleted", {"run_id": run_id, "claims": len(claims)})
    for row in exports:
        (svc.settings.data_path / "exports" / row["path"]).unlink(missing_ok=True)
    orphans = db.all(
        "SELECT s.id FROM sources s WHERE s.namespace='public' AND NOT EXISTS (SELECT 1 FROM source_versions v "
        "JOIN run_sources r ON r.source_version_id=v.id WHERE v.source_id=s.id) AND NOT EXISTS (SELECT 1 FROM "
        "source_versions v JOIN evidence e ON e.source_version_id=v.id WHERE v.source_id=s.id) AND NOT EXISTS "
        "(SELECT 1 FROM collection_members m WHERE m.source_id=s.id)")
    for row in orphans:
        delete_source(db, svc.artifacts, row["id"])
    svc.retriever.process_outbox(1000)


def delete_collection(svc, collection_id: str) -> None:
    """Remove a library collection and its stored copies. Original files on disk are never touched."""
    db = svc.db
    if not db.one("SELECT 1 FROM collections WHERE id=?", (collection_id,)):
        raise KeyError(collection_id)
    namespace = f"col:{collection_id}"
    cited = db.scalar("SELECT COUNT(*) FROM evidence e JOIN source_versions v ON v.id=e.source_version_id "
                      "JOIN sources s ON s.id=v.source_id WHERE s.namespace=?", (namespace,))
    if cited:
        raise StateError("investigations cite documents in this collection; delete those investigations first")
    rows = db.all("SELECT id FROM sources WHERE namespace=?", (namespace,))
    for row in rows:
        delete_source(db, svc.artifacts, row["id"])
    db.run("DELETE FROM collections WHERE id=?", (collection_id,))
    db.run("DELETE FROM caches")
    svc.retriever.process_outbox(1000)
    _audit(svc, "collection_deleted", {"collection_id": collection_id, "documents": len(rows)})
