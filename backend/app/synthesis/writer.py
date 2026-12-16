"""Section drafting from bounded evidence packets, followed by a deterministic audit."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from app.db.database import dumps, now
from app.evidence.checks import numeric_problems
from app.evidence.ledger import ADMISSIBLE
from app.inference.contracts import PROMPT_VERSION, WRITER, SectionDraft
from app.inference.gateway import Envelope, InferenceError, untrusted
from app.orchestration.budgets import Budget, BudgetExhausted
from app.retrieval.service import terms

MAX_PACKET_CLAIMS = 24
MAX_RELATED_CLAIMS = 8

# A writer sees only part of a run, so it cannot know that something does not exist anywhere in it.
EVIDENCE_BASE = r"(?:evidence|material|claims|sources)"
BLANKET_ABSENCE = (
    re.compile(rf"\b{EVIDENCE_BASE}(?: base| set)?(?: here| presented| available)? (?:does|do) not "
               r"(?:include|contain|present|show|document|provide|offer|report|mention|reveal|identify)\b", re.I),
    re.compile(rf"\bno\b[^.;]{{0,90}}\b(?:in|within|among) (?:the |this |these )?"
               rf"(?:available |provided |listed |cited |current )?{EVIDENCE_BASE}\b", re.I),
)
NOTHING_DOCUMENTED = re.compile(
    r"\bno (?:\w+ ){0,2}(?:documented|credible|verified|independent|systematic|peer-reviewed) (?:\w+ )?"
    r"(?:cases?|reports?|instances?|stud(?:y|ies)|audits?|analys[ei]s|evidence)\b", re.I)


def _admissible(svc, run_id: str) -> list[dict]:
    return svc.db.all(
        f"SELECT * FROM claims WHERE run_id=? AND status IN ({','.join('?' * len(ADMISSIBLE))}) "
        "ORDER BY (status='disputed') DESC, importance DESC, created_at, id", (run_id, *ADMISSIBLE))


def _with_evidence(svc, claims: list[dict]) -> list[dict[str, Any]]:
    packet = []
    for claim in claims:
        evidence = [e for e in svc.ledger.evidence_for(claim["id"])
                    if e["relation"] in ("supports", "partial", "contradicts")]
        if evidence:
            packet.append({**claim, "evidence": evidence})
    return packet


def section_packet(svc, run_id: str, objective: dict) -> list[dict[str, Any]]:
    """Admissible claims for one objective with their strongest quote; disputed ones are kept."""
    own = [c for c in _admissible(svc, run_id) if c["objective_id"] == objective["id"]]
    return _with_evidence(svc, own[:MAX_PACKET_CLAIMS])


def related_claims(question: str, objective_id: str, claims: list[dict], limit: int = MAX_RELATED_CLAIMS) -> list[dict]:
    """Claims filed under other questions that share this question's less common words.

    Extraction files a claim under whichever question led to its source, so the answer to one question
    often sits under another.
    """
    stems = [{t[:5] for t in terms(c["proposition"])} for c in claims]
    frequency = Counter(stem for found in stems for stem in found)
    wanted = {t[:5] for t in terms(question) if frequency[t[:5]] <= max(1, len(claims) // 3)}
    own = {c["proposition"].casefold() for c in claims if c["objective_id"] == objective_id}
    scored = [(sum(1 / frequency[s] for s in wanted & found), -i, claim)
              for i, (claim, found) in enumerate(zip(claims, stems))
              if claim["objective_id"] != objective_id and claim["proposition"].casefold() not in own
              and wanted & found]
    return [claim for _, _, claim in sorted(scored, key=lambda s: s[:2], reverse=True)[:limit]]


def states_absence(text: str, support: str) -> bool:
    if any(pattern.search(text) for pattern in BLANKET_ABSENCE):
        return True
    # "No documented cases" may be what a source itself says; then the cited quote says it too.
    return bool(NOTHING_DOCUMENTED.search(text)) and not NOTHING_DOCUMENTED.search(support)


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
    if states_absence(paragraph["text"], support):
        problems.append("says something does not exist or was not found, which the cited claims cannot show")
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
    own = section_packet(svc, run_id, objective)
    related = _with_evidence(svc, related_claims(objective["question"], objective["id"], _admissible(svc, run_id)))
    packet = own + related
    if not packet:
        return {"paragraphs": [], "limitations": ["No admissible evidence was found for this question."],
                "audit": {"removed": [], "assembly": "empty"}, "input_hash": "empty"}
    input_hash = hashlib.sha256(dumps([
        objective["question"], PROMPT_VERSION, instruction, svc.gateway.aliases()["reasoning"]["alias"],
        [[c["id"], c["version"], [e["id"] for e in c["evidence"]]] for c in packet]]).encode()).hexdigest()
    cached = svc.db.one("SELECT content FROM section_drafts WHERE run_id=? AND section_id=? AND input_hash=?",
                        (run_id, objective["id"], input_hash))
    if cached and use_model:
        return {**json.loads(cached["content"]), "input_hash": input_hash}
    if not use_model:
        return {**deterministic_section(own or related, "Assembled without a language model."), "input_hash": input_hash}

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
    listed = blocks[:len(own)]
    if len(blocks) > len(own):
        listed += ["Filed under other questions of this investigation; use any that bear on this one:", *blocks[len(own):]]
    user = f"Section question: {objective['question']}\n\n" + "\n\n".join(listed)
    if instruction:
        user += f"\n\nReviewer's revision request (style and focus only; evidence rules still apply): {instruction}"
    by_id = {c["id"]: c for c in included.values()}
    own_included = list(included.values())[:len(own)]
    fallback = own_included or list(included.values())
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
        section = deterministic_section(fallback, f"Model drafting unavailable: {exc}")
        return {**section, "input_hash": input_hash}
    if not kept:
        section = deterministic_section(fallback,
                                        "The drafted text failed the citation audit; verified claims are listed instead.")
        section["audit"]["removed"] = [r["problems"] for r in removed]
        return {**section, "input_hash": input_hash}
    # Disagreement must stay visible even if the writer skipped it.
    mentioned = {c for p in kept for c in p["claim_ids"]}
    for claim in own_included:
        if claim["status"] == "disputed" and claim["id"] not in mentioned:
            kept.append({"text": "Disputed: " + claim["proposition"], "claim_ids": [claim["id"]], "kind": "observation"})
    section = {"paragraphs": kept, "limitations": limitations,
               "audit": {"removed": [r["problems"] for r in removed], "assembly": "model"}}
    svc.db.run("INSERT OR REPLACE INTO section_drafts (run_id,section_id,input_hash,content,created_at) "
               "VALUES (?,?,?,?,?)", (run_id, objective["id"], input_hash, dumps(section), now()))
    return {**section, "input_hash": input_hash}
