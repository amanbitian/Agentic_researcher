"""Claim/evidence ledger: exact-offset evidence, status decisions, independence, coverage, review."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.db.database import Database, dumps, new_id, now
from app.evidence.checks import locate_quote, numeric_problems
from app.evidence.meaning import same_statement
from app.evidence.quality import quality
from app.retrieval.service import terms
from app.security.urlguard import canonical_url

POLICY_VERSION = "verify-3"
WEAK_SOURCE = 0.3  # below this, one source alone does not settle a critical claim
ADMISSIBLE = ("supported", "partially_supported", "disputed", "human_reviewed")
# mode -> (admissible claims, independent source families) for an objective to count as covered
COVERAGE_RULES = {"quick": (2, 1), "standard": (3, 2), "deep": (4, 2), "exhaustive": (6, 3)}


def normalize_claim(text: str) -> str:
    return " ".join(re.findall(r"[\w.%]+", text.lower())).strip(". ")


def similarity(a: str, b: str) -> float:
    left, right = set(terms(a)), set(terms(b))
    return len(left & right) / len(left | right) if left and right else 0.0


class Ledger:
    def __init__(self, db: Database):
        self.db = db

    def add_claim(self, *, run_id: str, objective_id: str, proposition: str, qualifiers: str, claim_type: str,
                  importance: int, round_: int, passage: dict[str, Any], quote: str) -> str | None:
        """Admit a proposed claim only if its quote is found verbatim in the stored passage."""
        span = locate_quote(quote, passage["text"])
        if span is None:
            return None
        start, end = passage["start"] + span[0], passage["start"] + span[1]
        exact = passage["text"][span[0]:span[1]]
        norm = normalize_claim(proposition)
        with self.db.tx():
            claim = self.db.one("SELECT id FROM claims WHERE run_id=? AND objective_id=? AND norm=?",
                                (run_id, objective_id, norm))
            if claim is None:
                for other in self.db.all("SELECT id,proposition FROM claims WHERE run_id=? AND objective_id=?",
                                         (run_id, objective_id)):
                    if (similarity(other["proposition"], proposition) >= 0.85
                            and same_statement(other["proposition"], proposition)
                            and not numeric_problems(proposition, other["proposition"])
                            and not numeric_problems(other["proposition"], proposition)):
                        claim = other
                        break
            if claim is None:
                claim_id = new_id("clm")
                self.db.insert("claims", {"id": claim_id, "run_id": run_id, "objective_id": objective_id,
                                          "proposition": proposition.strip(), "norm": norm, "qualifiers": qualifiers,
                                          "claim_type": claim_type, "importance": importance, "status": "unverified",
                                          "round": round_, "created_at": now()})
                self.db.insert("claim_versions", {"claim_id": claim_id, "version": 1, "proposition": proposition.strip(),
                                                  "status": "unverified", "reason": "extracted", "actor": "system",
                                                  "created_at": now()})
            else:
                claim_id = claim["id"]
            added = self.db.insert("evidence", {
                "id": new_id("ev"), "claim_id": claim_id, "source_version_id": passage["source_version_id"],
                "passage_id": passage["id"], "quote": exact, "start": start, "end": end, "page": passage.get("page"),
                "section": passage.get("section"), "relation": "unverified",
                "relevance_raw": (passage.get("scores") or {}).get("rrf"), "created_at": now()}, ignore=True)
            if added and claim is not None:  # new evidence reopens the verdict
                self.db.run("UPDATE claims SET status='unverified' WHERE id=? AND status!='human_reviewed'", (claim_id,))
        return claim_id

    def evidence_for(self, claim_id: str) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT e.*,s.id AS source_id,s.title,s.url,s.doi,s.arxiv_id,s.source_type,s.family_id,s.namespace,"
            "v.access_level,v.published_at,v.fetched_at,v.version AS source_version,v.retraction_status,v.text_hash "
            "FROM evidence e JOIN source_versions v ON v.id=e.source_version_id JOIN sources s ON s.id=v.source_id "
            "WHERE e.claim_id=? ORDER BY e.created_at,e.id", (claim_id,))

    def input_hash(self, claim: dict[str, Any], evidence: list[dict[str, Any]], model: str) -> str:
        return hashlib.sha256(dumps([claim["norm"], claim.get("qualifiers"), sorted(
            (e["source_version_id"], e["start"], e["end"], e["retraction_status"]) for e in evidence),
            model, POLICY_VERSION]).encode()).hexdigest()

    def record_verification(self, claim_id: str, *, method: str, model: str, input_hash: str, result: str,
                            rationale: str, limitations: str = "") -> int:
        return self.db.insert("verifications", {
            "claim_id": claim_id, "method": method, "model": model, "input_hash": input_hash, "result": result,
            "rationale": rationale[:500], "limitations": limitations, "created_at": now()})

    def set_status(self, claim_id: str, status: str, reason: str, actor: str = "system") -> None:
        with self.db.tx():
            claim = self.db.one("SELECT proposition,status,version FROM claims WHERE id=?", (claim_id,))
            if claim is None or claim["status"] == status:
                return
            version = claim["version"] + 1
            self.db.run("UPDATE claims SET status=?,uncertainty=?,version=? WHERE id=?",
                        (status, reason[:500], version, claim_id))
            self.db.insert("claim_versions", {"claim_id": claim_id, "version": version,
                                              "proposition": claim["proposition"], "status": status,
                                              "reason": reason[:500], "actor": actor, "created_at": now()})

    @staticmethod
    def decide(relations: list[str], retracted: bool, *, weak_only: bool = False) -> tuple[str, str]:
        """Status from the per-evidence relations (deterministic policy, no single model score)."""
        supports, partial = relations.count("supports"), relations.count("partial")
        contradicts = relations.count("contradicts")
        if retracted:
            return "stale", "a supporting source is marked retracted"
        if contradicts and (supports or partial):
            return "disputed", "sources both support and contradict it"
        if supports and weak_only:
            return "partially_supported", "critical claim resting on one low-reliability source"
        if supports:
            return "supported", "quote verified and judged to support the claim"
        if partial:
            return "partially_supported", "evidence supports only part of the claim"
        if contradicts:
            return "unsupported", "the cited evidence contradicts the claim"
        if "unverified" in relations:
            return "unverified", "no semantic verifier result"
        return "unsupported", "cited evidence does not establish the claim"

    def independent_families(self, claim_ids: list[str]) -> set[str]:
        """Source families, merged further when two of them are visibly the same account: one quotes the
        same words as the other, or cites the other."""
        if not claim_ids:
            return set()
        marks = ",".join("?" for _ in claim_ids)
        rows = self.db.all(
            "SELECT s.family_id,s.url,s.doi,s.metadata,e.quote FROM evidence e "
            "JOIN source_versions v ON v.id=e.source_version_id JOIN sources s ON s.id=v.source_id "
            f"WHERE e.claim_id IN ({marks}) AND e.relation IN ('supports','partial')", tuple(claim_ids))
        parent: dict[str, str] = {r["family_id"]: r["family_id"] for r in rows}

        def root(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        links = [set(json.loads(r["metadata"] or "{}").get("links", [])) for r in rows]
        urls = [canonical_url(r["url"]) if r["url"] else "" for r in rows]
        words = [set(terms(r["quote"])) for r in rows]
        for i, a in enumerate(rows):
            for j, b in enumerate(rows):
                if i >= j or root(a["family_id"]) == root(b["family_id"]):
                    continue
                copied = len(words[i]) >= 8 and len(words[i] & words[j]) / len(words[i] | words[j]) >= 0.8
                cites = bool((urls[j] and urls[j] in links[i]) or (urls[i] and urls[i] in links[j]))
                if copied or cites:
                    parent[root(b["family_id"])] = root(a["family_id"])
        return {root(x) for x in parent}

    def weak_only(self, claim_id: str) -> bool:
        """One account only, and it is a forum post, social post or shop listing."""
        rows = [e for e in self.evidence_for(claim_id) if e["relation"] in ("supports", "partial")]
        return bool(rows) and len(self.independent_families([claim_id])) == 1 and all(
            quality(e["source_type"], e["url"] or "", access_level=e["access_level"])[0] < WEAK_SOURCE for e in rows)

    def coverage(self, run_id: str, mode: str) -> list[dict[str, Any]]:
        """An objective is covered only when every one of its requirements has a supported claim."""
        need_claims, need_families = COVERAGE_RULES[mode]
        out = []
        for objective in self.db.all("SELECT * FROM objectives WHERE run_id=? ORDER BY ord", (run_id,)):
            requirements = json.loads(objective.get("requirements") or "[]")
            claims = [c for c in self.db.all("SELECT id,status,answers FROM claims WHERE objective_id=?",
                                             (objective["id"],)) if c["answers"] != "[]"]  # [] = off the question
            strong = [c["id"] for c in claims if c["status"] in ("supported", "human_reviewed")]
            partial = [c["id"] for c in claims if c["status"] == "partially_supported"]
            disputed = [c["id"] for c in claims if c["status"] == "disputed"]
            families = self.independent_families(strong + partial + disputed)
            answered = {n for c in claims if c["status"] in ("supported", "human_reviewed")
                        for n in json.loads(c["answers"] or "[]")}
            assessed = any(c["answers"] for c in claims)
            unmet = ([text for n, text in enumerate(requirements, start=1) if n not in answered]
                     if requirements and assessed else [])
            if disputed:
                status = "contested"
            elif len(strong) >= need_claims and len(families) >= need_families and not unmet:
                status = "covered"
            elif strong:
                status = "partial"
            elif partial:
                status = "weak"
            else:
                status = "unanswered"
            gaps = [f"not yet evidenced: {text}" for text in unmet]
            if len(strong) < need_claims:
                gaps.append(f"{len(strong)}/{need_claims} supported claims")
            if len(families) < need_families:
                gaps.append(f"{len(families)}/{need_families} independent source families")
            if disputed:
                gaps.append(f"{len(disputed)} disputed claim(s)")
            coverage = {"supported": len(strong), "partial": len(partial), "disputed": len(disputed),
                        "independent_families": len(families), "gaps": gaps,
                        "requirements": len(requirements), "unmet": unmet}
            self.db.run("UPDATE objectives SET status=?,coverage=? WHERE id=?",
                        (status, dumps(coverage), objective["id"]))
            out.append({**objective, "status": status, "coverage": coverage})
        return out

    def rejected_by_reviewer(self, proposition: str) -> str:
        """Why a person rejected this statement before, or ''. Reviews carry over to later runs."""
        rows = self.db.all(
            "SELECT c.proposition,v.rationale FROM verifications v JOIN claims c ON c.id=v.claim_id "
            "WHERE v.method='human' AND v.result='unsupported' ORDER BY v.id DESC LIMIT 500")
        for row in rows:
            if similarity(row["proposition"], proposition) >= 0.85 and same_statement(row["proposition"], proposition):
                return row["rationale"] or "rejected on review"
        return ""

    def review(self, claim_id: str, decision: str, reason: str, reviewer: str) -> None:
        """A human decision is a new version with its rationale; sources are untouched."""
        if decision not in {"human_reviewed", "disputed", "unsupported", "hypothesis"}:
            raise ValueError("unsupported review decision")
        if not reason.strip():
            raise ValueError("a review needs a reason")
        claim = self.db.one("SELECT * FROM claims WHERE id=?", (claim_id,))
        if claim is None:
            raise KeyError(claim_id)
        self.record_verification(claim_id, method="human", model=reviewer, input_hash=self.input_hash(
            claim, self.evidence_for(claim_id), reviewer), result=decision, rationale=reason)
        self.set_status(claim_id, decision, reason, actor=reviewer)

    def claim_detail(self, claim_id: str) -> dict[str, Any] | None:
        claim = self.db.one("SELECT * FROM claims WHERE id=?", (claim_id,))
        if claim is None:
            return None
        evidence = self.evidence_for(claim_id)
        return {**claim, "evidence": evidence,
                "independent_families": len({e["family_id"] for e in evidence}),
                "verifications": self.db.all("SELECT * FROM verifications WHERE claim_id=? ORDER BY id", (claim_id,)),
                "history": self.db.all("SELECT * FROM claim_versions WHERE claim_id=? ORDER BY version", (claim_id,)),
                "conflicts": [json.loads(dumps(c)) for c in self.db.all(
                    "SELECT * FROM conflicts WHERE claim_a=? OR claim_b=?", (claim_id, claim_id))]}
