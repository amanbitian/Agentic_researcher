"""The bounded state machine: when a run has no open task, enqueue the next stage.
plan -> search -> fetch -> extract -> verify -> assess -> (search ...) -> synthesize -> publish"""
from __future__ import annotations

import json
from collections import Counter

from app.db.database import dumps, new_id, now
from app.observability.events import emit
from app.orchestration.intent import question_query
from app.orchestration import queue
from app.orchestration.budgets import Budget, limits_for
from app.orchestration.runs import RunRequest, current_plan, set_status
from app.orchestration.stages import assemble, eligible_adapters
from app.retrieval.service import terms

RESEARCH_KINDS = ("search", "fetch", "extract", "verify", "assess")


def run_limits(run: dict) -> dict:
    return limits_for(run["mode"], json.loads(run["request"]).get("budgets"))


def is_duplicate_query(text: str, existing: list, intent: str = "") -> bool:
    """Same words is a duplicate. Nearly the same words is one only for the same intent: "X criticism" asked to
    disconfirm is not the query "X"."""
    new = set(terms(text))
    if not new:
        return True
    for item in existing:
        old_text, old_intent = item if isinstance(item, tuple) else (item, intent)
        old = set(terms(old_text))
        if new == old or (old_intent == intent and len(new & old) / len(new | old) >= 0.8):
            return True
    return False


def add_queries(svc, run: dict, queries: list[dict], round_: int, cap: int) -> int:
    existing = [(r["text"], r["intent"]) for r in svc.db.all("SELECT text,intent FROM queries WHERE run_id=? AND status!='failed'", (run["id"],))]
    added = 0
    for query in queries:
        if added >= cap:
            break
        if is_duplicate_query(query["text"], existing, query["intent"]):
            continue
        query_id = new_id("q")
        svc.db.insert("queries", {"id": query_id, "run_id": run["id"], "objective_id": query.get("objective_id"),
                                  "round": round_, "text": query["text"][:300], "intent": query["intent"],
                                  "norm": " ".join(terms(query["text"])), "status": "pending", "created_at": now()})
        queue.enqueue(svc.db, run["id"], "search", [query_id], {"query_id": query_id}, round_=round_,
                      objective_id=query.get("objective_id"))
        existing.append((query["text"], query["intent"]))
        added += 1
    return added


def _objectives(svc, run_id: str) -> list[dict]:
    return svc.db.all("SELECT * FROM objectives WHERE run_id=? ORDER BY importance DESC, ord", (run_id,))


def _start_search(svc, run: dict, limits: dict) -> int:
    saved = current_plan(svc, run["id"])["plan"]
    objectives = svc.db.all("SELECT * FROM objectives WHERE run_id=? ORDER BY ord", (run["id"],))
    lists = [[{**q, "objective_id": o["id"]} for q in saved["objectives"][i]["queries"]] for i, o in enumerate(objectives)]
    # Round-robin so a tight query budget still reaches every objective.
    queries = [items[depth] for depth in range(6) for items in lists if depth < len(items)]
    # Each competing explanation gets its own search, so the plan does not only look for one of them.
    for n, hypothesis in enumerate(saved.get("hypotheses", [])[:3]):
        if objectives:
            queries.insert(len(lists) + n, {"text": hypothesis[:300], "intent": "alternative",
                                           "objective_id": objectives[n % len(objectives)]["id"]})
    asked = question_query(RunRequest.model_validate_json(run["request"]).goal)
    if objectives and len(asked) >= 3:  # first, and never crowded out by the plan's own wording
        queries.insert(0, {"text": asked, "intent": "question",
                           "objective_id": max(objectives, key=lambda o: o["importance"])["id"]})
    budget = Budget(svc.db, run["id"], limits)
    share = 1.0 if limits["rounds"] <= 1 else 0.65
    cap = max(min(len(lists), int(budget.remaining("queries"))), int(budget.remaining("queries") * share))
    return add_queries(svc, run, queries, run["round"], cap)


def _words(text: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in terms(text)}


def subject_terms(queries: list[str]) -> set[str]:
    """Words most of the run's queries share: what the investigation is about."""
    if len(queries) < 2:
        return set()
    counts = Counter(word for query in queries for word in _words(query))
    return {word for word, n in counts.items() if n >= 0.6 * len(queries)}


def relevance(subject: set[str], title: str, body: str) -> float:
    """0 = shares no subject word, so not worth a download; matches in the title count double."""
    if not subject:
        return 1.0
    heading = _words(title)
    return (len(subject & (heading | _words(body))) + len(subject & heading)) / len(subject)


REFERENCE_PRIORITY = 50
ASKED_READS = 3


def _start_fetch(svc, run: dict, limits: dict, *, references_only: bool = False) -> int:
    rows = svc.db.all(
        "SELECT r.candidate_key,q.objective_id,SUM(1.0/(60+r.rank)) AS score,MAX(q.intent='primary') AS prim,"
        "COUNT(DISTINCT r.provider) AS providers,MAX(r.relevance) AS rated,MAX(q.intent='question') AS asked "
        "FROM search_results r JOIN queries q ON q.id=r.query_id "
        "WHERE r.run_id=? AND r.fetch_status IN ('discovered','retry') AND (?=0 OR r.provider='reference') "
        "GROUP BY r.candidate_key,q.objective_id", (run["id"], int(references_only)))
    tried = Counter(json.loads(r["payload"]).get("candidate_key") for r in
                    svc.db.all("SELECT payload FROM tasks WHERE run_id=? AND kind='fetch'", (run["id"],)))
    again = {r["candidate_key"] for r in svc.db.all(
        "SELECT DISTINCT candidate_key FROM search_results WHERE run_id=? AND fetch_status='retry'", (run["id"],))}
    done = {key for key, times in tried.items() if times >= (2 if key in again else 1)}
    subject = subject_terms([q["text"] for q in svc.db.all("SELECT text FROM queries WHERE run_id=?", (run["id"],))])
    fit: dict[str, float] = {}
    for found in svc.db.all("SELECT candidate_key,title,snippet,record FROM search_results WHERE run_id=?", (run["id"],)):
        body = f"{found['snippet'] or ''} {json.loads(found['record']).get('abstract', '')}"
        key = found["candidate_key"]
        fit[key] = max(fit.get(key, 0.0), relevance(subject, found["title"] or "", body))
    rated = {r["candidate_key"]: r["rated"] for r in rows}
    # Skipped only when both signals agree: no word in common and not rated useful, or rated unrelated and
    # barely overlapping. A rating of 2 or 3 is read even with no word in common.
    off_topic = {key for key, score in rated.items()
                 if (not fit[key] and (score is None or score < 2)) or (score == 0 and fit[key] < 0.5)} - done
    if off_topic:
        emit(svc.db, run["id"], "off_topic_results_skipped", count=len(off_topic), subject=sorted(subject))
    by_objective: dict[str, list] = {}
    for row in sorted(rows, key=lambda r: (-(1.5 if r["rated"] is None else r["rated"]), -fit[r["candidate_key"]], -(r["score"] * (1 + 0.15 * r["prim"] + 0.1 * (r["providers"] - 1))), r["candidate_key"])):
        if row["candidate_key"] not in done | off_topic:
            by_objective.setdefault(row["objective_id"], []).append(row["candidate_key"])
    remaining = int(Budget(svc.db, run["id"], limits).remaining("sources"))
    rounds_left = max(1, int(limits["rounds"]) - run["round"])
    cap = remaining if rounds_left == 1 else max(1, int(remaining * (0.6 if run["round"] == 0 else 0.5)))
    if references_only:
        cap = min(3, remaining // 3)  # leave the budget to later searches
    chosen: list[tuple[str, str]] = []
    seen: set[str] = set()
    # What the literal question turns up is read first: the best few, however the other searches score.
    for row in sorted((r for r in rows if r["asked"] and r["candidate_key"] not in done | off_topic
                       and (r["rated"] is None or r["rated"] >= 2)),
                      key=lambda r: (-(r["rated"] or 2), -r["score"], r["candidate_key"])):
        if len(chosen) < min(cap, ASKED_READS) and row["candidate_key"] not in seen:
            seen.add(row["candidate_key"])
            chosen.append((row["candidate_key"], row["objective_id"]))
    depth = 0
    while len(chosen) < cap and any(depth < len(v) for v in by_objective.values()):
        for objective, keys in by_objective.items():
            if depth < len(keys) and keys[depth] not in seen and len(chosen) < cap:
                seen.add(keys[depth])
                chosen.append((keys[depth], objective))
        depth += 1
    for order, (key, objective) in enumerate(chosen):
        retry = tried[key] > 0
        queue.enqueue(svc.db, run["id"], "fetch", [key, "retry"] if retry else [key],
                      {"candidate_key": key, "retry": retry}, round_=run["round"],
                      objective_id=objective, priority=(REFERENCE_PRIORITY if references_only else 40) + min(order, 9))
    return len(chosen)


def _per_objective(svc, run: dict, kind: str) -> int:
    count = 0
    for objective in _objectives(svc, run["id"]):
        if kind == "verify" and not svc.db.one("SELECT 1 FROM claims WHERE objective_id=? AND status='unverified'", (objective["id"],)):
            continue
        count += queue.enqueue(svc.db, run["id"], kind, [run["round"], objective["id"]], {}, round_=run["round"],
                               objective_id=objective["id"])
    return count


def _set_stage(svc, run: dict, stage: str) -> None:
    run["stage"] = stage
    svc.db.run("UPDATE runs SET stage=?,updated_at=? WHERE id=?", (stage, now(), run["id"]))
    emit(svc.db, run["id"], "stage", stage=stage, round=run["round"] + 1)


def stop_research(svc, run_id: str, reason: str) -> None:
    """A hard budget stop: drop remaining research work so synthesis can report honestly."""
    with svc.db.tx():
        marks = ",".join("?" for _ in RESEARCH_KINDS)
        svc.db.run(f"UPDATE tasks SET status='cancelled',updated_at=? WHERE run_id=? AND status='pending' AND kind IN ({marks})",
                   (now(), run_id, *RESEARCH_KINDS))
        svc.db.run("UPDATE runs SET stop_reason=COALESCE(stop_reason,?) WHERE id=?", (reason, run_id))
    emit(svc.db, run_id, "budget_stop", reason=reason)


def advance(svc, run_id: str) -> None:
    """Idempotent. Runs inside one write transaction with no I/O outside SQLite."""
    with svc.db.tx():
        run = svc.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not run or run["status"] not in queue.ACTIVE_RUN or queue.open_tasks(svc.db, run_id):
            return
        limits = run_limits(run)
        request = RunRequest.model_validate(json.loads(run["request"]))
        if run["stage"] == "plan":
            if not current_plan(svc, run_id):
                failed = svc.db.one("SELECT error FROM tasks WHERE run_id=? AND kind='plan' AND status!='done'", (run_id,))
                set_status(svc, run_id, "failed", reason="planning_failed", error=(failed or {}).get("error") or "no plan produced")
                return
            if request.review_plan and not svc.db.one("SELECT 1 FROM events WHERE run_id=? AND type='plan_review'", (run_id,)):
                emit(svc.db, run_id, "plan_review")
                set_status(svc, run_id, "paused", reason="plan_review")
                return
        for _ in range(12):  # skip stages that have nothing to do
            stage = run["stage"]
            stopped = bool(run["stop_reason"])
            if stage in ("plan", "assess") and not stopped:
                if stage == "assess":
                    result = svc.db.one("SELECT result FROM tasks WHERE run_id=? AND kind='assess' AND round=? AND status='done'",
                                        (run_id, run["round"]))
                    outcome = json.loads(result["result"]) if result else {"stop": "assessment_failed", "queries": []}
                    if outcome["stop"]:
                        svc.db.run("UPDATE runs SET stop_reason=? WHERE id=?", (outcome["stop"], run_id))
                        run["stop_reason"] = outcome["stop"]
                        continue
                    run["round"] += 1
                    svc.db.run("UPDATE runs SET round=? WHERE id=?", (run["round"], run_id))
                    cap = max(1, int(Budget(svc.db, run_id, limits).remaining("queries") / max(1, limits["rounds"] - run["round"])))
                    _set_stage(svc, run, "search")
                    if add_queries(svc, run, outcome["queries"], run["round"], cap):
                        return
                    svc.db.run("UPDATE runs SET stop_reason='no_new_queries' WHERE id=?", (run_id,))
                    run["stop_reason"] = "no_new_queries"
                    continue
                if request.scope != "local":
                    if not any(eligible_adapters(svc, i) for i in ("overview", "primary")):
                        set_status(svc, run_id, "paused", reason="no_search_available",
                                   error="No search provider is enabled and available. Check Settings, then resume.")
                        return
                    _set_stage(svc, run, "search")
                    if _start_search(svc, run, limits):
                        return
                    continue
                _set_stage(svc, run, "fetch")
                continue
            if stage == "search" and not stopped:
                _set_stage(svc, run, "fetch")
                if _start_fetch(svc, run, limits):
                    return
                continue
            if stage == "fetch" and not stopped:
                followed = svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE run_id=? AND kind='fetch' AND round=? "
                                         "AND priority>=?", (run_id, run["round"], REFERENCE_PRIORITY))
                if not followed and _start_fetch(svc, run, limits, references_only=True):
                    return
                _set_stage(svc, run, "extract")
                if _per_objective(svc, run, "extract"):
                    return
                continue
            if stage == "extract" and not stopped:
                _set_stage(svc, run, "verify")
                if _per_objective(svc, run, "verify"):
                    return
                continue
            if stage == "verify" and not stopped:
                _set_stage(svc, run, "assess")
                if queue.enqueue(svc.db, run_id, "assess", [run["round"]], {}, round_=run["round"]):
                    return
                continue
            if stage not in ("synthesize", "publish", "done"):
                # Claims gathered before a hard stop must still be judged as they stand.
                svc.ledger.coverage(run_id, run["mode"])
                _set_stage(svc, run, "synthesize")
                if _per_objective(svc, run, "synthesize"):
                    return
                continue
            if stage == "synthesize":
                _set_stage(svc, run, "publish")
                if queue.enqueue(svc.db, run_id, "publish", [run["round"]], {}, round_=run["round"]):
                    return
                continue
            break
        report_row = svc.db.one("SELECT v.status FROM report_versions v JOIN reports r ON r.id=v.report_id "
                                "WHERE r.run_id=? ORDER BY v.version DESC LIMIT 1", (run_id,))
        if report_row is None:
            set_status(svc, run_id, "failed", reason=run["stop_reason"] or "no_report", error="no report could be published")
            return
        _set_stage(svc, run, "done")
        set_status(svc, run_id, "completed" if report_row["status"] == "complete_under_rubric" else "partial",
                   reason=run["stop_reason"] or "coverage_met")


def finalize_cancel(svc, run_id: str) -> None:
    """Once nothing is in flight, keep whatever was verified as a clearly labelled report."""
    with svc.db.tx():
        run = svc.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not run or run["status"] != "cancelling":
            return
        if svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE run_id=? AND status='leased'", (run_id,)):
            return
        queue.cancel_pending(svc.db, run_id)
        if svc.db.scalar("SELECT COUNT(*) FROM claims WHERE run_id=? AND status IN ('supported','partially_supported','disputed')", (run_id,)):
            from app.synthesis import writer

            sections = []
            for objective in svc.db.all("SELECT * FROM objectives WHERE run_id=? ORDER BY ord", (run_id,)):
                body = writer.write_section(svc, run_id, objective, run_limits(run), cancelled=lambda: False, use_model=False)
                sections.append({"section_id": objective["id"], "objective_id": objective["id"],
                                 "title": objective["question"], **body})
            assemble(svc, run, sections, "cancelled_by_user", cancelled_run=True)
        set_status(svc, run_id, "cancelled", reason="cancelled_by_user")
