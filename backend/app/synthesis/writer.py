"""Section drafting from bounded evidence packets, followed by a deterministic audit."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from app.db.database import dumps, now
from app.evidence.checks import numeric_problems
from app.evidence.ledger import ADMISSIBLE
from app.inference.contracts import PROMPT_VERSION, WRITER, SectionDraft
from app.inference.gateway import Envelope, InferenceError, untrusted
from app.orchestration.budgets import Budget, BudgetExhausted
from app.retrieval.service import terms

MAX_PACKET_CLAIMS = 24


def section_packet(svc, run_id: str, objective: dict) -> list[dict[str, Any]]:
    """Admissible claims for one objective with their strongest quote; disputed ones are kept."""
    claims = svc.db.all(
        f"SELECT * FROM claims WHERE run_id=? AND objective_id=? AND status IN ({','.join('?' * len(ADMISSIBLE))}) "
        "ORDER BY (status='disputed') DESC, importance DESC, created_at, id", (run_id, objective["id"], *ADMISSIBLE))
    packet = []
    for claim in claims[:MAX_PACKET_CLAIMS]:
        evidence = [e for e in svc.ledger.evidence_for(claim["id"])
                    if e["relation"] in ("supports", "partial", "contradicts")]
        if evidence:
            packet.append({**claim, "evidence": evidence})
    return packet


def audit_paragraph(paragraph: dict, by_id: dict[str, dict]) -> list[str]:
    cited = [by_id[c] for c in paragraph["claim_ids"] if c in by_id]
    if not cited:
        return ["cites no admissible claim"]
    problems = []
    if "http://" in paragraph["text"] or "https://" in paragraph["text"]:
        problems.append("writes a URL itself")
    support = " ".join(f"{c['proposition']} {c['qualifiers'] or ''} "
                       + " ".join(e["quote"] for e in c["evidence"]) for c in cited)
    problems += numeric_problems(paragraph["text"], support)
    if paragraph["kind"] == "observation":
        words = set(terms(paragraph["text"]))
        if words and len(words & set(terms(support))) / len(words) < 0.35:
            problems.append("wording is not backed by the cited claims")
    return problems


def strip_labels(text: str, labels: set[str]) -> str:
    """Models sometimes write the internal claim ids into the prose; citations are added by the renderer."""
    ids = "|".join(sorted(labels, key=len, reverse=True))
    if not ids:
        return text
    return re.sub(rf"\s*[\[(]\s*(?:{ids})(?:\s*(?:[,;&]|and)\s*(?:{ids}))*\s*[\])]", "", text).strip()


def deterministic_section(packet: list[dict], note: str) -> dict[str, Any]:
    """Model-free assembly: each verified claim verbatim with its citation."""
    paragraphs = []
    for claim in packet:
        prefix = {"disputed": "Disputed: ", "partially_supported": "Partially supported: "}.get(claim["status"], "")
        paragraphs.append({"text": prefix + claim["proposition"], "claim_ids": [claim["id"]], "kind": "observation"})
    return {"paragraphs": paragraphs, "limitations": [note], "audit": {"removed": [], "assembly": "deterministic"}}


def write_section(svc, run_id: str, objective: dict, budget_limits: dict, *, cancelled, task_id: str = "",
                  instruction: str = "", use_model: bool = True) -> dict[str, Any]:
    packet = section_packet(svc, run_id, objective)
    if not packet:
        return {"paragraphs": [], "limitations": ["No admissible evidence was found for this question."],
                "audit": {"removed": [], "assembly": "empty"}, "input_hash": "empty"}
    input_hash = hashlib.sha256(dumps([
        objective["question"], PROMPT_VERSION, instruction, svc.gateway.aliases()["reasoning"]["alias"],
        [[c["id"], c["version"], [e["id"] for e in c["evidence"]]] for c in packet]]).encode()).hexdigest()
    cached = svc.db.one("SELECT content FROM section_drafts WHERE run_id=? AND section_id=? AND input_hash=?",
                        (run_id, objective["id"], input_hash))
    if cached and use_model:
        return {**__import__("json").loads(cached["content"]), "input_hash": input_hash}
    if not use_model:
        return {**deterministic_section(packet, "Assembled without a language model."), "input_hash": input_hash}

    labels = {f"C{i + 1}": claim for i, claim in enumerate(packet)}
    blocks = []
    for label, claim in labels.items():
        quotes = "\n".join(
            f"- [{e['relation']}; {e['source_type']}; {e['published_at'] or 'undated'}; {e['access_level']}] {e['quote']}"
            for e in claim["evidence"][:3])
        blocks.append(f"{label} (status: {claim['status']}; qualifiers: {claim['qualifiers'] or 'none'})\n"
                      + untrusted(label, f"claim: {claim['proposition']}\n{quotes}"))
    # Drop lowest-ranked claims until the packet fits the writer's context.
    capacity = svc.gateway.capacity("reasoning", 2500) - 800
    while len(blocks) > 1 and sum(len(b) for b in blocks) / 3.6 > capacity:
        blocks.pop()
    included = {label: labels[label] for label in list(labels)[:len(blocks)]}
    user = f"Section question: {objective['question']}\n\n" + "\n\n".join(blocks)
    if instruction:
        user += f"\n\nReviewer's revision request (style and focus only; evidence rules still apply): {instruction}"
    by_id = {c["id"]: c for c in included.values()}
    budget = Budget(svc.db, run_id, budget_limits, synthesis=True)

    def draft(extra: str) -> tuple[list[dict], list[str], list[dict]]:
        result, _ = svc.gateway.complete(Envelope(
            role="synthesize", tier="reasoning", run_id=run_id, task_id=task_id, max_output_tokens=2500,
            prompt_version=PROMPT_VERSION, cancelled=cancelled, budget=budget), WRITER, user + extra, SectionDraft)
        kept, removed = [], []
        for paragraph in result.paragraphs:
            item = paragraph.model_dump()
            item["text"] = strip_labels(item["text"], set(included))
            item["claim_ids"] = [included[c]["id"] for c in item["claim_ids"] if c in included]
            problems = audit_paragraph(item, by_id)
            (removed if problems else kept).append({**item, "problems": problems} if problems else item)
        limitations = [strip_labels(line, set(included)) for line in result.limitations]
        # A limitation that still talks about an internal id means nothing to a reader.
        limitations = [line for line in limitations if not set(re.findall(r"\bC\d{1,2}\b", line)) & set(included)]
        return kept, limitations, removed

    try:
        kept, limitations, removed = draft("")
        if removed:
            feedback = "; ".join(sorted({p for r in removed for p in r["problems"]}))[:600]
            second = draft(f"\n\nThe audit rejected paragraphs because: {feedback}. Rewrite the whole section so every "
                           "paragraph cites claim labels and uses only their numbers and facts.")
            if len(second[2]) < len(removed):
                kept, limitations, removed = second
    except (InferenceError, BudgetExhausted) as exc:
        if getattr(exc, "kind", "") == "cancelled":
            raise
        section = deterministic_section(list(included.values()), f"Model drafting unavailable: {exc}")
        return {**section, "input_hash": input_hash}
    if not kept:
        section = deterministic_section(list(included.values()),
                                        "The drafted text failed the citation audit; verified claims are listed instead.")
        section["audit"]["removed"] = [r["problems"] for r in removed]
        return {**section, "input_hash": input_hash}
    # Disagreement must stay visible even if the writer skipped it.
    mentioned = {c for p in kept for c in p["claim_ids"]}
    for claim in included.values():
        if claim["status"] == "disputed" and claim["id"] not in mentioned:
            kept.append({"text": "Disputed: " + claim["proposition"], "claim_ids": [claim["id"]], "kind": "observation"})
    section = {"paragraphs": kept, "limitations": limitations,
               "audit": {"removed": [r["problems"] for r in removed], "assembly": "model"}}
    svc.db.run("INSERT OR REPLACE INTO section_drafts (run_id,section_id,input_hash,content,created_at) "
               "VALUES (?,?,?,?,?)", (run_id, objective["id"], input_hash, dumps(section), now()))
    return {**section, "input_hash": input_hash}
