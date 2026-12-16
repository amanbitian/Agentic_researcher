import json
import time

import httpx
import pytest
from conftest import GOAL, run_row

from app.ingest import library
from app.memory import watchlists
from app.observability.events import read_events
from app.orchestration import coordinator, queue, runs
from app.orchestration.worker import Worker
from app.synthesis import exports, report, writer


def latest_report(svc, run_id):
    row = svc.db.one("SELECT id FROM reports WHERE run_id=?", (run_id,))
    return report.load(svc, row["id"]) if row else None


def test_end_to_end_run_produces_grounded_report(svc, start, drive):
    run = start()
    drive()
    row = run_row(svc, run["id"])
    assert row["status"] == "completed", (row["status"], row["error"])
    data = latest_report(svc, run["id"])
    assert data["status"] == "complete_under_rubric" and data["audit"]["fixture_data"]
    assert data["references"]
    # every citation resolves to a stored quote at its recorded offsets
    for reference in data["references"]:
        for quote in reference["quotes"]:
            evidence = svc.db.one("SELECT e.*,v.text_hash FROM evidence e JOIN source_versions v ON v.id=e.source_version_id WHERE e.id=?",
                                  (quote["evidence_id"],))
            assert svc.artifacts.text(evidence["text_hash"])[evidence["start"]:evidence["end"]] == evidence["quote"]
    for section in data["sections"]:
        for paragraph in section["paragraphs"]:
            assert paragraph["citations"], paragraph["text"]
    text = exports.to_markdown(data)
    assert "no accuracy cost" not in text and "system prompt" not in text  # injected page changed nothing
    assert svc.db.scalar("SELECT COUNT(*) FROM llm_calls WHERE status='ok'") > 3
    for fmt in exports.FORMATS:
        row = exports.export(svc, data["id"], fmt)
        assert row["size"] > 50 and (svc.settings.data_path / "exports" / row["path"]).is_file()


def test_events_replay_in_order(svc, start, drive):
    run = start()
    drive()
    events = read_events(svc.db, run["id"], 0, 1000)
    assert [e["id"] for e in events] == list(range(1, len(events) + 1))
    assert read_events(svc.db, run["id"], events[3]["id"], 1000) == events[4:]
    assert {"run_created", "plan_ready", "claims_extracted", "report_ready"} <= {e["type"] for e in events}


def test_idempotency_key(svc):
    request = runs.RunRequest(goal=GOAL, mode="quick")
    a = runs.create_run(svc, request, idempotency_key="k1")
    b = runs.create_run(svc, request, idempotency_key="k1")
    assert a["id"] == b["id"] and svc.db.scalar("SELECT COUNT(*) FROM runs") == 1


def test_pause_stops_admission_and_resume_completes(svc, start, drive):
    run = start()
    runs.pause(svc, run["id"])
    assert queue.claim(svc.db, "w", "llm") is None
    drive()
    assert run_row(svc, run["id"])["status"] == "paused"
    assert svc.db.scalar("SELECT COUNT(*) FROM llm_calls") == 0
    runs.resume(svc, run["id"])
    drive()
    assert run_row(svc, run["id"])["status"] == "completed"


def test_cancel_is_terminal_and_blocks_new_work(svc, start, drive):
    run = start()
    runs.cancel(svc, run["id"])
    drive()
    assert run_row(svc, run["id"])["status"] == "cancelled"
    assert svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE status IN ('pending','leased')") == 0
    with pytest.raises(runs.StateError):
        runs.resume(svc, run["id"])


def test_cancel_after_evidence_keeps_a_labelled_partial_report(svc, start):
    run = start()
    worker = Worker(svc)
    end = time.time() + 60
    while time.time() < end and not svc.db.scalar("SELECT COUNT(*) FROM claims WHERE status='supported'"):
        worker.tick()
        time.sleep(0.02)
    if run_row(svc, run["id"])["status"] in queue.TERMINAL_RUN:
        pytest.skip("fixture run finished before it could be cancelled")
    runs.cancel(svc, run["id"])
    worker.run_until_idle(60)
    assert run_row(svc, run["id"])["status"] == "cancelled"
    assert latest_report(svc, run["id"])["status"] == "cancelled_with_results"


def test_source_budget_exhaustion_yields_partial(svc, start, drive):
    run = start(mode="standard", budgets={"sources": 1})
    drive()
    row = run_row(svc, run["id"])
    assert row["status"] == "partial" and row["stop_reason"] == "budget_sources"
    assert svc.db.scalar("SELECT COUNT(*) FROM run_sources") <= 1
    data = latest_report(svc, run["id"])
    assert data["status"] in ("partial", "needs_review") and data["limitations"]


def test_model_unavailable_pauses_without_consuming_attempts(svc, start, hooks):
    hooks.intercept = lambda r: httpx.Response(503, json={"error": "busy"}) if r.url.path.endswith("/chat/completions") else None
    run = start()
    worker = Worker(svc)
    end = time.time() + 40
    while time.time() < end and run_row(svc, run["id"])["status"] != "paused":
        worker.tick()
        time.sleep(0.05)
    row = run_row(svc, run["id"])
    assert row["status"] == "paused" and row["stop_reason"] == "model_unavailable"
    assert svc.db.one("SELECT attempts,status FROM tasks WHERE kind='plan'") == {"attempts": 0, "status": "pending"}
    hooks.intercept = None
    runs.resume(svc, run["id"])
    worker.run_until_idle(60)
    assert run_row(svc, run["id"])["status"] == "completed"


def test_crashed_worker_lease_is_reclaimed_without_duplicates(svc, start, drive):
    run = start()
    task = queue.claim(svc.db, "dead-worker", "llm")
    assert task["kind"] == "plan"
    svc.db.run("UPDATE tasks SET lease_expires=? WHERE id=?", (time.time() - 1, task["id"]))
    drive()
    assert run_row(svc, run["id"])["status"] == "completed"
    assert not queue.finish(svc.db, task, "dead-worker", "done")  # stale owner is ignored
    assert svc.db.scalar("SELECT COUNT(*) FROM reports") == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM report_versions") == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM task_attempts WHERE outcome='lease_expired'") == 1


def test_crash_between_artifact_and_commit_is_retried(svc, start, drive, monkeypatch):
    from app.orchestration import stages

    real = stages.save_document
    calls = {"n": 0}

    def flaky(db, artifacts, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            artifacts.put(kwargs["parsed"].text.encode(), "text/plain")  # file written, rows never committed
            raise OSError("simulated crash")
        return real(db, artifacts, **kwargs)

    monkeypatch.setattr(stages, "save_document", flaky)
    run = start()
    drive()
    assert run_row(svc, run["id"])["status"] == "completed"
    assert svc.db.scalar("SELECT COUNT(*) FROM sources") == svc.db.scalar("SELECT COUNT(DISTINCT canonical_key) FROM sources")


def test_restart_persists_state(svc, start, drive, tmp_path):
    from app.services import Services

    run = start()
    drive()
    again = Services(svc._explicit, transport=svc._transport, resolver=svc._resolver)
    assert run_row(again, run["id"])["status"] == "completed"
    assert latest_report(again, run["id"])["references"]
    assert not again.artifacts.verify_all()


def test_plan_review_and_edit(svc, start, drive):
    run = start(review_plan=True)
    drive()
    assert run_row(svc, run["id"])["stop_reason"] == "plan_review"
    plan = runs.current_plan(svc, run["id"])["plan"]
    plan["objectives"] = plan["objectives"][:1]
    runs.edit_plan(svc, run["id"], runs.Plan.model_validate(plan))
    runs.resume(svc, run["id"])
    drive()
    assert run_row(svc, run["id"])["status"] in ("completed", "partial")
    assert svc.db.scalar("SELECT COUNT(*) FROM objectives WHERE run_id=?", (run["id"],)) == 1
    with pytest.raises(runs.StateError):
        runs.edit_plan(svc, run["id"], runs.Plan.model_validate(plan))


def test_section_revision_creates_a_new_version(svc, start, drive):
    run = start()
    drive()
    data = latest_report(svc, run["id"])
    section = next(s for s in data["sections"] if s["objective_id"])
    queue.enqueue(svc.db, run["id"], "revise", ["t"], {"report_id": data["id"], "section_id": section["section_id"],
                                                      "instruction": "be brief"})
    drive()
    newer = latest_report(svc, run["id"])
    assert newer["version"] == data["version"] + 1 and len(newer["versions"]) == 2
    assert report.load(svc, data["id"], data["version"])["sections"] == data["sections"]  # old version unchanged


def test_private_library_never_reaches_search_providers(svc, start, drive, hooks, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "notes.md").write_text("# Private notes\n\nThe internal codename ZEPHYRQUARTZ uses Q4 quantization and "
                                     "reduced memory use by 62 percent on the private workstation.\n", encoding="utf-8")
    svc.settings.import_roots = [str(folder)]
    collection = library.create_collection(svc, "private")
    assert library.import_path(svc, collection["id"], str(folder))["imported"]
    run = start(scope="mixed", collections=[collection["id"]])
    drive()
    assert run_row(svc, run["id"])["status"] in ("completed", "partial")
    outbound = [r for r in hooks.requests if r.url.port != 8765 and "chat/completions" not in r.url.path]
    assert outbound and all("zephyrquartz" not in (str(r.url) + r.content.decode("utf-8", "ignore")).lower() for r in outbound)
    assert svc.db.scalar("SELECT COUNT(*) FROM claims WHERE proposition LIKE '%ZEPHYRQUARTZ%'")


def test_local_scope_makes_no_outbound_research_request(svc, start, drive, hooks, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("Q4 quantization reduced model memory use by 62 percent in our measurement of accuracy.\n" * 3, encoding="utf-8")
    svc.settings.import_roots = [str(folder)]
    svc.settings.local_only = True
    collection = library.create_collection(svc, "local")
    library.import_path(svc, collection["id"], str(folder))
    with pytest.raises(runs.StateError):
        start()
    run = start(scope="local", collections=[collection["id"]])
    drive()
    assert run_row(svc, run["id"])["status"] in ("completed", "partial")
    assert all(r.url.host in ("127.0.0.1", "localhost") and r.url.port == 8090 for r in hooks.requests)


def test_watchlist_runs_once_per_occurrence(svc, drive):
    from datetime import datetime, timedelta, timezone

    item = watchlists.create(svc, name="w", goal=GOAL, mode="quick", interval_hours=1)
    watchlists.set_enabled(svc, item["id"], True)
    later = datetime.now(timezone.utc) + timedelta(hours=5, minutes=1)
    assert len(watchlists.run_due(svc, later)) == 1  # five missed occurrences collapse into one
    assert watchlists.run_due(svc, later) == []
    assert svc.db.one("SELECT missed FROM schedule_runs")["missed"] == 4
    drive()
    assert watchlists.delta(svc, item["id"])["new_claims"]


def test_retry_after_failed_stage(svc, start, drive, hooks):
    hooks.intercept = lambda r: httpx.Response(500, text="boom") if r.url.path.endswith("/chat/completions") else None
    run = start()
    worker = Worker(svc)
    end = time.time() + 90
    while time.time() < end and run_row(svc, run["id"])["status"] not in ("failed", "paused"):
        worker.tick()
        svc.db.run("UPDATE tasks SET available_at=0 WHERE status='pending'")
        time.sleep(0.02)
    assert run_row(svc, run["id"])["status"] == "failed"
    hooks.intercept = None
    runs.retry(svc, run["id"])
    drive()
    assert run_row(svc, run["id"])["status"] == "completed"


def test_a_question_with_no_claims_of_its_own_is_answered_from_related_ones(svc, start, drive, hooks):
    run = start()
    drive()
    target = svc.db.one("SELECT * FROM claims WHERE run_id=? AND status='supported' LIMIT 1", (run["id"],))
    svc.db.run("UPDATE claims SET proposition=proposition || ' zyzzyva' WHERE id=?", (target["id"],))
    empty = svc.db.one("SELECT * FROM objectives WHERE run_id=? LIMIT 1", (run["id"],))
    question = {**empty, "id": "obj_without_claims", "question": "What is known about the zyzzyva result?"}

    section = writer.write_section(svc, run["id"], question, coordinator.run_limits(run_row(svc, run["id"])),
                                   cancelled=lambda: False)

    assert any(target["id"] in p["claim_ids"] for p in section["paragraphs"])
    assert any(b"Filed under other questions" in r.content for r in hooks.requests)
