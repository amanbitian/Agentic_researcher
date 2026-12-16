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
from app.evidence.quality import quality
from app.observability.events import cache_get, cache_put
from app.evidence.meaning import association_problems, direction_problems, unit_problems, version_problems
from app.inference.contracts import (
    FINDING_RATING, PROMPT_VERSION, SENTENCE_AUDIT, WRITER, SectionDraft, SentenceChecks, Triage)
from app.inference.gateway import Envelope, InferenceError, untrusted
from app.orchestration.budgets import Budget, BudgetExhausted
from app.retrieval.service import terms

MAX_PACKET_CLAIMS = 24
MAX_RELATED_CLAIMS = 8
MAX_ANSWER_CLAIMS = 14
MAX_RATED_FINDINGS = 45
ANSWER_INSTRUCTION = ("This is the report's direct answer. In one or two short paragraphs, answer the question "
                      "first and plainly, then say what remains disputed or uncertain.")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(\u201c]?[A-Z0-9])")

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
    return svc.db.all(  # answers='[]' marks a claim the verifier judged to be about something else
        f"SELECT * FROM claims WHERE run_id=? AND COALESCE(answers,'')!='[]' "
        f"AND status IN ({','.join('?' * len(ADMISSIBLE))}) "
        "ORDER BY (status='disputed') DESC, importance DESC, created_at, id", (run_id, *ADMISSIBLE))


def _with_evidence(svc, claims: list[dict]) -> list[dict[str, Any]]:
    packet = []
    for claim in claims:
        evidence = [e for e in svc.ledger.evidence_for(claim["id"])
                    if e["relation"] in ("supports", "partial", "contradicts")]
        if evidence:
            packet.append({**claim, "evidence": evidence})
    return packet


def ranked_findings(svc, run_id: str, limit: int) -> list[dict]:
    """Supported claims, most useful first: what the question needs, how much independent and reliable
    evidence stands behind it."""
    importance = {o["id"]: o["importance"] for o in svc.db.all("SELECT id,importance FROM objectives WHERE run_id=?", (run_id,))}
    scored = []
    for claim in _admissible(svc, run_id):
        if claim["status"] not in ("supported", "human_reviewed"):
            continue
        evidence = [e for e in svc.ledger.evidence_for(claim["id"]) if e["relation"] in ("supports", "partial")]
        if not evidence:
            continue
        trust = max(quality(e["source_type"], e["url"] or "", access_level=e["access_level"])[0] for e in evidence)
        answered = len([n for n in json.loads(claim["answers"] or "[]") if n])
        score = (importance.get(claim["objective_id"], 1) + 1.5 * min(answered, 2)
                 + len(svc.ledger.independent_families([claim["id"]])) + 2 * trust)
        scored.append((-score, claim["id"], claim, answered))
    # A finding is something the question asked for; merely related statements are used only if nothing else is.
    if any(answered for *_, answered in scored):
        scored = [item for item in scored if item[3]]
    return [claim for _, _, claim, _ in sorted(scored, key=lambda item: item[:2])[:limit]]


def rate_findings(svc, run_id: str, goal: str, budget_limits: dict, *, cancelled, task_id: str = "",
                  role_aliases: dict | None = None) -> dict[str, int]:
    """How much each candidate finding helps whoever asked. Partial or empty when the model cannot say."""
    claims = ranked_findings(svc, run_id, MAX_RATED_FINDINGS)
    key = "findings:" + hashlib.sha256(dumps([goal, PROMPT_VERSION, [c["id"] for c in claims]]).encode()).hexdigest()
    if (cached := cache_get(svc.db, key, "findings")) is not None:
        return cached
    budget = Budget(svc.db, run_id, budget_limits, synthesis=True)
    ratings: dict[str, int] = {}
    for start in range(0, len(claims), 15):
        batch = claims[start:start + 15]
        user = f"Question: {goal}\n\n" + "\n".join(untrusted(f"S{i + 1}", c["proposition"]) for i, c in enumerate(batch))
        try:
            result, _ = svc.gateway.complete(Envelope(
                role="triage", tier="reasoning", run_id=run_id, task_id=task_id, max_output_tokens=900,
                prompt_version=PROMPT_VERSION, cancelled=cancelled, budget=budget, aliases=role_aliases or {}),
                FINDING_RATING, user, Triage)
        except (InferenceError, BudgetExhausted) as exc:
            if getattr(exc, "kind", "") == "cancelled":
                raise
            return ratings
        for rating in result.ratings:
            if 0 < (number := int(rating.candidate[1:])) <= len(batch):
                ratings[batch[number - 1]["id"]] = rating.score
    cache_put(svc.db, key, "findings", "private", ratings, None)
    return ratings


def _repeats(a: str, b: str) -> bool:
    """One statement says nearly everything the other does, with no figure or negation between them."""
    left, right = {t[:5] for t in terms(a)}, {t[:5] for t in terms(b)}
    short, long = sorted((a, b), key=len)
    negations = {"not", "no", "never"}
    return (len(left & right) >= 0.75 * max(1, min(len(left), len(right)))
            and not numeric_problems(short, long)
            and bool(negations & set(a.lower().split())) == bool(negations & set(b.lower().split())))


def select_findings(svc, claims: list[dict], ratings: dict[str, int] | None, *, limit: int, per_source: int,
                    per_objective: int = 0) -> list[dict]:
    """Most helpful first, no near-repeats, and no single page speaking for the whole report."""
    ratings = ratings or {}
    ordered = [c for _, c in sorted(enumerate(claims), key=lambda p: (-ratings.get(p[1]["id"], 1.5), p[0]))]
    useful = [c for c in ordered if ratings.get(c["id"]) != 0] or ordered
    chosen: list[dict] = []
    sources: Counter = Counter()
    objectives: Counter = Counter()
    for claim in useful:
        if len(chosen) >= limit:
            break
        if any(_repeats(claim["proposition"], other["proposition"]) for other in chosen):
            continue
        source = next((e["url"] or e["source_version_id"] for e in svc.ledger.evidence_for(claim["id"])
                       if e["relation"] in ("supports", "partial")), claim["id"])
        if sources[source] >= per_source or (per_objective and objectives[claim["objective_id"]] >= per_objective):
            continue
        sources[source] += 1
        objectives[claim["objective_id"]] += 1
        chosen.append(claim)
    return chosen


LEADING_LINK = re.compile(r"^(?:However|Additionally|Furthermore|Moreover|Similarly|Also|Thus|Therefore|"
                          r"Consequently|As a result|In contrast|Conversely|Nevertheless),\s+")
POINTS_BACK = re.compile(r"^(?:This|That|These|Those|Such|They|It|He|She|Their|Its)\b|"
                         r"\b(?:these|those|such(?!\s+as\b))\s+\w+|\bthe (?:former|latter)\b", re.I)


def stands_alone(sentence: str, claims: list[dict]) -> str:
    """A sentence whose predecessor was just removed: keep it if it reads by itself, say the claim it came from
    if it points back at what is gone, and drop it if neither works."""
    sentence = LEADING_LINK.sub("", sentence)
    sentence = sentence[:1].upper() + sentence[1:]
    if not POINTS_BACK.search(sentence):
        return sentence
    words = set(terms(sentence))
    scored = [(len(words & set(terms(c["proposition"]))) / max(1, len(set(terms(c["proposition"])))), c["proposition"])
              for c in claims if not POINTS_BACK.search(c["proposition"])]
    share, proposition = max(scored, default=(0.0, ""))
    return proposition.rstrip(". ") + "." if share >= 0.6 else ""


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


def sentence_problems(sentence: str, support: str, context: str) -> list[str]:
    """Rules applied to every sentence of every kind: a recommendation may not smuggle in a new figure."""
    return (numeric_problems(sentence, support) + unit_problems(sentence, support)
            + association_problems(sentence, support) + direction_problems(sentence, support)
            + version_problems(sentence, f"{support} {context}"))


def _support(claims: list[dict]) -> str:
    return ". ".join(part.rstrip(". ") for c in claims for part in (
        c["proposition"], c["qualifiers"] or "", *[e["quote"] for e in c["evidence"]],
        *[f"{e.get('title', '')} {e.get('url', '')}" for e in c["evidence"]]) if part.strip())


def check_sentences(svc, envelope: Envelope, paragraphs: list[dict], by_id: dict[str, dict],
                    context: str) -> tuple[list[dict], list[str], bool]:
    """Drop every sentence its cited claims do not support. Returns (paragraphs, reasons, model_checked)."""
    split = [[s for s in SENTENCE_END.split(p["text"].strip()) if s] for p in paragraphs]
    reasons: list[str] = []
    bad: set[tuple[int, int]] = set()
    numbered: dict[str, tuple[int, int]] = {}
    for i, (paragraph, sentences) in enumerate(zip(paragraphs, split)):
        support = _support([by_id[c] for c in paragraph["claim_ids"] if c in by_id])
        for j, sentence in enumerate(sentences):
            if found := sentence_problems(sentence, support, context):
                bad.add((i, j))
                reasons += found
            else:
                numbered[f"T{len(numbered) + 1}"] = (i, j)
    checked = not numbered
    if numbered:
        labels = {claim_id: f"C{n + 1}" for n, claim_id in enumerate(by_id)}
        evidence = "\n".join(untrusted(labels[c], f"claim: {claim['proposition']}\nquote: {claim['evidence'][0]['quote']}")
                             for c, claim in by_id.items())
        listed = "\n".join(f"{key}: {split[i][j]} [cites {', '.join(labels[c] for c in paragraphs[i]['claim_ids'] if c in labels)}]"
                           for key, (i, j) in numbered.items())
        try:
            result, _ = svc.gateway.complete(envelope, SENTENCE_AUDIT, f"Claims:\n{evidence}\n\nSentences:\n{listed}",
                                             SentenceChecks)
            verdicts = {c.sentence: c.supported for c in result.checks}
            checked = all(key in verdicts for key in numbered)
            for key, position in numbered.items():
                if verdicts.get(key) is False:
                    bad.add(position)
                    reasons.append("a sentence is not supported by the claims it cites")
        except (InferenceError, BudgetExhausted) as exc:
            if getattr(exc, "kind", "") == "cancelled":
                raise
    out = []
    for i, (paragraph, sentences) in enumerate(zip(paragraphs, split)):
        cited = [by_id[c] for c in paragraph["claim_ids"] if c in by_id]
        kept: list[str] = []
        for j, sentence in enumerate(sentences):
            if (i, j) in bad:
                continue
            if (i, j - 1) in bad:
                sentence = stands_alone(sentence, cited)
            if sentence and sentence not in kept:
                kept.append(sentence)
        if kept:
            out.append(paragraph if kept == sentences else {**paragraph, "text": " ".join(kept)})
    return out, reasons, checked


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


def write_answer(svc, run_id: str, goal: str, budget_limits: dict, *, cancelled, task_id: str = "",
                 role_aliases: dict | None = None, ratings: dict[str, int] | None = None) -> dict[str, Any]:
    """The report's direct answer, from the strongest verified claims only, checked like any section."""
    ranked = select_findings(svc, ranked_findings(svc, run_id, MAX_RATED_FINDINGS), ratings,
                             limit=MAX_ANSWER_CLAIMS, per_source=3)
    disputed = [c for c in _admissible(svc, run_id) if c["status"] == "disputed"][:4]
    packet = _with_evidence(svc, ranked + disputed)
    section = {"section_id": "answer", "objective_id": None, "title": "Answer"}
    if not ranked or not packet:
        return {**section, "paragraphs": [], "input_hash": "empty", "audit": {"removed": [], "assembly": "empty"},
                "limitations": ["The evidence gathered does not support a direct answer."]}
    body = write_section(svc, run_id, {"id": "answer", "question": goal}, budget_limits, cancelled=cancelled,
                         task_id=task_id, instruction=ANSWER_INSTRUCTION, own=packet, role_aliases=role_aliases)
    if body["audit"]["assembly"] != "model":  # a list of claims is not an answer; key findings already lists them
        return {**section, "paragraphs": [], "input_hash": body["input_hash"], "audit": body["audit"],
                "limitations": ["A direct answer could not be written and checked; see the key findings."]}
    return {**section, **body}


def write_section(svc, run_id: str, objective: dict, budget_limits: dict, *, cancelled, task_id: str = "",
                  instruction: str = "", use_model: bool = True, own: list[dict] | None = None,
                  role_aliases: dict | None = None) -> dict[str, Any]:
    related = []
    if own is None:
        own = section_packet(svc, run_id, objective)
        related = _with_evidence(svc, related_claims(objective["question"], objective["id"], _admissible(svc, run_id)))
    packet = own + related
    if not packet:
        return {"paragraphs": [], "limitations": ["No admissible evidence was found for this question."],
                "audit": {"removed": [], "assembly": "empty"}, "input_hash": "empty"}
    input_hash = hashlib.sha256(dumps([
        objective["question"], PROMPT_VERSION, instruction, svc.gateway.aliases(override=role_aliases)["reasoning"]["alias"],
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
        nature = {"opinion": "; someone's opinion or allegation, so say whose", "hypothesis": "; an untested idea, "
                  "so present it as one"}.get(claim.get("claim_type") or "", "")
        blocks.append(f"{label} (status: {claim['status']}; qualifiers: {claim['qualifiers'] or 'none'}{nature})\n"
                      + untrusted(label, f"claim: {claim['proposition']}\n{quotes}"))
    # Drop lowest-ranked claims until the packet fits the writer's context.
    capacity = svc.gateway.capacity("reasoning", 2500, override=role_aliases) - 800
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
            prompt_version=PROMPT_VERSION, cancelled=cancelled, budget=budget, aliases=role_aliases or {}),
            WRITER, user + extra, SectionDraft)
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
    drafted = len(kept)
    before = [s for p in kept for s in SENTENCE_END.split(p["text"].strip()) if s]
    kept, reasons, checked = check_sentences(svc, Envelope(
        role="audit", tier="fast", run_id=run_id, task_id=task_id, max_output_tokens=1200,
        prompt_version=PROMPT_VERSION, cancelled=cancelled, budget=budget, aliases=role_aliases or {}),
        kept, by_id, f"{objective['question']} {instruction}")
    if not checked:
        limitations = limitations + ["The sentence-by-sentence model check did not run for all of this section."]
    if not kept:
        section = deterministic_section(fallback,
                                        "No drafted sentence survived the check; verified claims are listed instead.")
        section["audit"]["removed"] = [r["problems"] for r in removed] + [reasons] * drafted
        return {**section, "input_hash": input_hash}
    removed += [{"problems": reasons}] * (drafted - len(kept))
    after = {s for p in kept for s in SENTENCE_END.split(p["text"].strip())}
    dropped = [s for s in before if s not in after]  # kept so a reader or developer can check the checker
    # Disagreement must stay visible even if the writer skipped it.
    mentioned = {c for p in kept for c in p["claim_ids"]}
    for claim in own_included:
        if claim["status"] == "disputed" and claim["id"] not in mentioned:
            kept.append({"text": "Disputed: " + claim["proposition"], "claim_ids": [claim["id"]], "kind": "observation"})
    section = {"paragraphs": kept, "limitations": limitations,
               "audit": {"removed": [r["problems"] for r in removed], "assembly": "model",
                         "sentences_removed": len(reasons), "removed_sentences": dropped}}
    svc.db.run("INSERT OR REPLACE INTO section_drafts (run_id,section_id,input_hash,content,created_at) "
               "VALUES (?,?,?,?,?)", (run_id, objective["id"], input_hash, dumps(section), now()))
    return {**section, "input_hash": input_hash}
