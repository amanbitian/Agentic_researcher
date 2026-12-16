"""Schemas and prompts for every model role. Models propose; Python validates and decides."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

PROMPT_VERSION = "p9"
Intent = Literal["overview", "synonym", "exact", "primary", "documentation", "constraint", "alternative", "counter"]


class PlannedQuery(BaseModel):
    text: str = Field(min_length=3, max_length=300)
    intent: Intent = "overview"


class PlannedObjective(BaseModel):
    question: str = Field(min_length=8, max_length=400)
    importance: int = Field(2, ge=1, le=3)  # 3 = critical
    evidence_criteria: str = Field("", max_length=500)
    queries: list[PlannedQuery] = Field(min_length=1, max_length=6)


class Plan(BaseModel):
    objectives: list[PlannedObjective] = Field(min_length=1, max_length=12)
    notes: str = Field("", max_length=1000)


class ExtractedClaim(BaseModel):
    passage: str = Field(pattern=r"^P[0-9]{1,2}$")
    claim: str = Field(min_length=10, max_length=600)
    quote: str = Field(min_length=12, max_length=900)
    qualifiers: str = Field("", max_length=300)
    claim_type: Literal["fact", "measurement", "definition", "opinion", "hypothesis"] = "fact"


class Extraction(BaseModel):
    claims: list[ExtractedClaim] = Field(default_factory=list, max_length=12)


class Verdict(BaseModel):
    claim: str = Field(pattern=r"^K[0-9]{1,2}$")  # the id, never the claim text
    verdict: Literal["supports", "partial", "contradicts", "neutral"]
    reason: str = Field("", max_length=300)


class Verdicts(BaseModel):
    verdicts: list[Verdict]


class ConflictJudgement(BaseModel):
    pair: str = Field(pattern=r"^N[0-9]{1,2}$")
    relation: Literal["conflict", "different_conditions", "agree", "unrelated"]
    reason: str = Field("", max_length=300)


class ConflictJudgements(BaseModel):
    judgements: list[ConflictJudgement]


class FollowUp(BaseModel):
    queries: list[PlannedQuery] = Field(max_length=4)


class Paragraph(BaseModel):
    text: str = Field(min_length=10, max_length=1500)
    claim_ids: list[Annotated[str, Field(pattern=r"^C[0-9]{1,2}$")]] = Field(default_factory=list, max_length=12)
    kind: Literal["observation", "inference", "hypothesis", "recommendation"] = "observation"


class SectionDraft(BaseModel):
    paragraphs: list[Paragraph] = Field(max_length=8)
    limitations: list[str] = Field(default_factory=list, max_length=6)


PLANNER = """You plan an evidence-based investigation. Decompose the goal into bounded, non-overlapping
research questions (objectives). Mark critical ones importance 3. For each give 2-4 search queries with
different intents, including at least one 'primary' (original research or authoritative documentation)
and, for important objectives, one 'counter' query that looks for disconfirming evidence."""

EXTRACTOR = """Extract atomic factual claims that help answer the research question, only from the evidence
passages. Each claim states exactly one proposition. 'passage' is the evidence id. 'quote' MUST be copied
character for character from that passage and be sufficient on its own to support the claim. Keep numbers,
units, dates, conditions and hedges. Do not infer beyond the quote. 'passage' is the id only, such as P1.
A passage about a different product, field or problem is not relevant even if it shares words with the
question; many passages yield nothing. Return an empty list if nothing is relevant.
Each claim must make sense on its own: name the exact product, model or version it applies to, taking it only
from the passage or its source attribute, never from the research question. Never write only 'the board' or
'the device'. When the passage is about a different model or variant than the question asks, use its own name.
A seller's own terms (returns, refunds, replacement, shipping, payment, offers) and site furniture (cookie,
newsletter, sign-in text) are never claims, unless the research question asks about them."""

VERIFIER = """You are a strict fact checker. For each claim decide whether its quoted evidence (with context)
'supports' it fully, supports it only in part ('partial': overgeneralised, missing a condition or hedge),
'contradicts' it, or is 'neutral' (does not establish it). Judge only from the evidence given, not from your
own knowledge. The source attribute names the document, so a claim may take a product name from it.
A claim that names one model or variant when the source is about another is 'neutral', however well the
figures match: related models (a 'Wing', 'AIO', 'Pro' or 'V3' version) are different products.
'claim' is the claim's id only, such as K1, never its text. Give a one-sentence reason."""

CONFLICT = """For each pair of claims decide: 'conflict' (they cannot both be true under the same conditions),
'different_conditions' (they differ because of population, date, definition, method or benchmark),
'agree', or 'unrelated'. 'pair' is the pair's id only, such as N1. Give a one-sentence reason."""

FOLLOWUP = """Some research questions are not yet adequately evidenced. Propose new search queries that are
materially different from those already tried: other terminology, primary sources, or counter-evidence."""

WRITER = """Write one report section using ONLY the listed verified claims. Cite each paragraph with the ids
of the claims it rests on (claim_ids, ids only, such as C1). 'observation' paragraphs restate or combine cited claims without adding
facts, numbers or names. Mark your own reasoning 'inference', untested ideas 'hypothesis', advice
'recommendation'; those must also cite the claims they build on. Present disagreements openly. List what the
evidence does not establish under limitations. You see only part of the investigation, so no paragraph may
say that something does not exist, has not happened, or has not been documented, reported or studied: say what
the claims show and leave gaps to limitations. Never write URLs, reference numbers or bibliography entries.
Readers never see the claim list: keep ids out of the prose and limitations, and say 'the evidence', not 'the claims'."""
