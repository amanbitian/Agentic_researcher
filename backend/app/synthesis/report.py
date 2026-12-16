"""Assemble versioned reports. The renderer, never a model, assigns citation numbers and references."""
from __future__ import annotations

import json
from typing import Any

from app.evidence.meaning import apparently_disagree
from app.db.database import dumps, new_id, now
from app.evidence.ledger import ADMISSIBLE


def short_title(goal: str, limit: int = 200) -> str:
    goal = " ".join(goal.split())
    return goal if len(goal) <= limit else goal[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def publish(svc, run_id: str, sections: list[dict], *, status: str, limitations: list[str], audit: dict,
            note: str = "") -> dict[str, Any]:
    """sections: [{section_id, title, objective_id, paragraphs, limitations, input_hash}]"""
    db = svc.db
    run = db.one("SELECT goal,request FROM runs WHERE id=?", (run_id,))
    with db.tx():
        report = db.one("SELECT * FROM reports WHERE run_id=?", (run_id,))
        if report is None:
            report = {"id": new_id("rep"), "run_id": run_id, "title": short_title(run["goal"]),
                      "template": json.loads(run["request"]).get("template", "research"), "created_at": now()}
            db.insert("reports", report)
        version = 1 + (db.scalar("SELECT COALESCE(MAX(version),0) FROM report_versions WHERE report_id=?",
                                 (report["id"],)))
        version_id = db.insert("report_versions", {
            "report_id": report["id"], "version": version, "status": status, "audit": dumps(audit),
            "limitations": dumps(limitations), "created_at": now(), "note": note})
        numbers: dict[str, int] = {}
        for order, section in enumerate(sections):
            for paragraph in section["paragraphs"]:
                paragraph["citations"] = []
                for claim_id in paragraph["claim_ids"]:
                    for item in svc.ledger.evidence_for(claim_id):
                        if item["relation"] not in ("supports", "partial", "contradicts"):
                            continue
                        number = numbers.setdefault(item["source_version_id"], len(numbers) + 1)
                        entry = {"number": number, "evidence_id": item["id"], "claim_id": claim_id,
                                 "relation": item["relation"]}
                        paragraph["citations"].append(entry)
                        db.insert("citations", {"report_version_id": version_id, "number": number,
                                                "source_version_id": item["source_version_id"],
                                                "evidence_id": item["id"], "claim_id": claim_id})
            db.insert("report_sections", {
                "report_version_id": version_id, "section_id": section["section_id"], "ord": order,
                "title": section["title"], "objective_id": section.get("objective_id"),
                "content": dumps({"paragraphs": section["paragraphs"], "limitations": section.get("limitations", [])}),
                "input_hash": section.get("input_hash", "")})
    return {"report_id": report["id"], "version": version, "status": status}


def key_findings(svc, run_id: str, ratings: dict[str, int] | None = None) -> dict[str, Any]:
    """The claims that most help the question, verbatim: varied by source and objective, none repeated."""
    from app.synthesis.writer import MAX_RATED_FINDINGS, ranked_findings, select_findings

    claims = ranked_findings(svc, run_id, MAX_RATED_FINDINGS)
    same: dict[str, list[str]] = {}  # the same finding can answer two objectives; state it once, cite both
    for claim in claims:
        same.setdefault(" ".join(claim["proposition"].casefold().split()), []).append(claim["id"])
    chosen = select_findings(svc, claims, ratings, limit=10, per_source=2, per_objective=3)
    # Where there is specific evidence, general background and disclaimers do not pad the list.
    strong = [c for c in chosen if (ratings or {}).get(c["id"], 0) >= 2]
    if len(strong) >= 4:
        chosen = strong
    paragraphs = [{"text": c["proposition"], "claim_ids": same[" ".join(c["proposition"].casefold().split())],
                   "kind": "observation"} for c in chosen]
    return {"section_id": "key_findings", "title": "Key findings", "paragraphs": paragraphs,
            "limitations": [] if paragraphs else ["No claim reached the supported threshold."], "input_hash": "auto"}


def disputes_section(svc, run_id: str) -> dict[str, Any] | None:
    rows = svc.db.all(
        "SELECT x.*,a.proposition AS pa,b.proposition AS pb,a.status AS sa,b.status AS sb FROM conflicts x "
        "JOIN claims a ON a.id=x.claim_a JOIN claims b ON b.id=x.claim_b WHERE x.run_id=? ORDER BY x.created_at",
        (run_id,))
    paragraphs = []
    for row in rows:
        if row["sa"] not in ADMISSIBLE or row["sb"] not in ADMISSIBLE:
            continue
        # Two claims about different things are not a disagreement, whatever the model called them.
        if row["kind"] != "conflict" and not apparently_disagree(row["pa"], row["pb"]):
            continue
        label = "Unresolved conflict" if row["kind"] == "conflict" else "Differs by conditions"
        paragraphs.append({"text": f"{label}: “{row['pa']}” versus “{row['pb']}”. {row['reason'] or ''}",
                           "claim_ids": [row["claim_a"], row["claim_b"]], "kind": "inference"})
    if not paragraphs:
        return None
    return {"section_id": "disputes", "title": "Disagreements in the evidence", "paragraphs": paragraphs,
            "limitations": [], "input_hash": "auto"}


def load(svc, report_id: str, version: int | None = None) -> dict[str, Any] | None:
    db = svc.db
    report = db.one("SELECT * FROM reports WHERE id=?", (report_id,))
    if report is None:
        return None
    row = db.one("SELECT * FROM report_versions WHERE report_id=? AND version=COALESCE(?,(SELECT MAX(version) "
                 "FROM report_versions WHERE report_id=?))", (report_id, version, report_id))
    if row is None:
        return None
    sections = []
    for section in db.all("SELECT * FROM report_sections WHERE report_version_id=? ORDER BY ord", (row["id"],)):
        content = json.loads(section["content"])
        sections.append({"section_id": section["section_id"], "title": section["title"],
                         "objective_id": section["objective_id"], "input_hash": section["input_hash"], **content})
    references = db.all(
        "SELECT DISTINCT c.number,v.id AS source_version_id,v.version,v.fetched_at,v.published_at,v.access_level,"
        "v.final_url,v.retraction_status,v.license,s.id AS source_id,s.title,s.url,s.doi,s.arxiv_id,s.source_type,"
        "s.namespace,s.metadata FROM citations c JOIN source_versions v ON v.id=c.source_version_id "
        "JOIN sources s ON s.id=v.source_id WHERE c.report_version_id=? ORDER BY c.number", (row["id"],))
    quotes = db.all(
        "SELECT c.number,c.claim_id,e.id AS evidence_id,e.quote,e.page,e.section,e.start,e.end,e.relation "
        "FROM citations c JOIN evidence e ON e.id=c.evidence_id WHERE c.report_version_id=? "
        "GROUP BY c.evidence_id,c.claim_id ORDER BY c.number", (row["id"],))
    claims = {}
    for quote in quotes:
        claim = db.one("SELECT id,proposition,status,qualifiers,claim_type,uncertainty FROM claims WHERE id=?",
                       (quote["claim_id"],))
        claims[claim["id"]] = claim
    for reference in references:
        reference["metadata"] = json.loads(reference["metadata"] or "{}")
        reference["quotes"] = [q for q in quotes if q["number"] == reference["number"]]
    return {**report, "version": row["version"], "status": row["status"], "created_at": row["created_at"],
            "note": row["note"], "audit": json.loads(row["audit"]), "limitations": json.loads(row["limitations"]),
            "sections": sections, "references": references, "claims": claims,
            "versions": db.all("SELECT version,status,created_at,note FROM report_versions WHERE report_id=? "
                               "ORDER BY version", (report_id,))}
