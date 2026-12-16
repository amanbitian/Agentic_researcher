"""Schemas and prompts for every model role. Models propose; Python validates and decides."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, BaseModel, Field

PROMPT_VERSION = "p14"
Intent = Literal["overview", "synonym", "exact", "primary", "documentation", "constraint", "alternative", "counter"]


class PlannedQuery(BaseModel):
    text: str = Field(min_length=3, max_length=300)
    intent: Intent = "overview"


class PlannedObjective(BaseModel):
    question: str = Field(min_length=8, max_length=400)
    importance: int = Field(2, ge=1, le=3)  # 3 = critical
    evidence_criteria: str = Field("", max_length=500)
    # What must each be evidenced before the question counts as answered.
    requirements: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=5)
    queries: list[PlannedQuery] = Field(min_length=1, max_length=6)


def _ask_for_hypotheses(schema: dict) -> None:
    """The model must name competing explanations; a plan a person edits may still have none."""
    schema.setdefault("required", []).append("hypotheses")
    schema["properties"]["hypotheses"]["minItems"] = 2


class Plan(BaseModel):
    model_config = ConfigDict(json_schema_extra=_ask_for_hypotheses)
    objectives: list[PlannedObjective] = Field(min_length=1, max_length=12)
    notes: str = Field("", max_length=1000)
    # Competing explanations to test, so the search does not only look for one of them.
    hypotheses: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=5)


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
    answers: list[int] = Field(default_factory=list, max_length=6)  # requirement numbers it helps to evidence
    relevant: bool = True  # False only when it is about a different subject than the research question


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


class PlanReview(BaseModel):
    faithful: bool = True
    problems: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=6)


class Rating(BaseModel):
    candidate: str = Field(pattern=r"^S[0-9]{1,2}$")
    score: int = Field(ge=0, le=3)


class Triage(BaseModel):
    ratings: list[Rating] = Field(default_factory=list, max_length=60)


class SentenceCheck(BaseModel):
    sentence: str = Field(pattern=r"^T[0-9]{1,2}$")
    supported: bool


class SentenceChecks(BaseModel):
    checks: list[SentenceCheck] = Field(default_factory=list, max_length=80)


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
and, for important objectives, one 'counter' query that looks for disconfirming evidence.
Every objective must serve the goal as asked: keep its subject, scope and point of view, and do not turn a
question about one particular case into a general survey. For each objective list 1-4 'requirements': the
specific things that must each be shown by evidence before it is answered. In 'hypotheses' list the competing
explanations or answers worth testing, including ones that would make the goal's premise wrong."""

EXTRACTOR = """Extract atomic factual claims that help answer the research question, only from the evidence
passages. Each claim states exactly one proposition. 'passage' is the evidence id. 'quote' MUST be copied
character for character from that passage and be sufficient on its own to support the claim. Keep numbers,
units, dates, conditions and hedges. Do not infer beyond the quote. Use claim_type 'opinion' for what a person
or organisation says, alleges or believes, and name who says it in the claim; 'hypothesis' for an untested idea.
Never expand an abbreviation unless the passage or its 'Terms' line gives the expansion.
Each claim must make sense read alone: name the study, product or system instead of writing 'the model',
'the failure' or 'this approach'. 'passage' is the id only, such as P1.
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
Check that the subject, the measured quantity, the value, its unit and the direction of change all match, and
that a figure has not been moved from one thing, group or condition to another.
'answers' lists the numbers of the listed requirements that the claim helps to evidence; often none.
'relevant' is false only if the claim is about a different subject from the research question. A claim that
concerns the question but meets no listed requirement is still relevant.
'claim' is the claim's id only, such as K1, never its text. Give a one-sentence reason."""

CONFLICT = """For each pair of claims decide: 'conflict' (they cannot both be true under the same conditions),
'different_conditions' (they differ because of population, date, definition, method or benchmark),
'agree', or 'unrelated'. Before answering 'conflict', check that both are about the same thing: a different
product or version, population, date, definition, method or condition means 'different_conditions'.
'pair' is the pair's id only, such as N1. Give a one-sentence reason."""

PLAN_REVIEW = """Check a research plan against the goal it serves. faithful is false if a question changes the
subject, drops a condition the goal states, generalises a particular case, or if the plan leaves out something the
goal asks. List each problem in one sentence."""

TRIAGE = """Rate each search result for how likely it is to hold evidence that answers its research question:
3 = directly answers it, 2 = likely useful, 1 = only the same topic, 0 = unrelated. Judge the meaning, not
shared words. 'candidate' is the id only, such as S1."""

FINDING_RATING = """Rate how much each finding would help the person who asked the question: 3 = directly answers
part of it; 2 = specific evidence that helps them judge or check it; 1 = general background or a disclaimer that
would be true of any such tool; 0 = about something else. 'candidate' is the id only, such as S1."""

SENTENCE_AUDIT = """For each numbered sentence decide whether the listed claims support it. A sentence is not
supported if it states a fact, figure, name, cause or comparison that no claim states, or says the opposite of a
claim. Advice and clearly worded reasoning are supported when they follow from the claims and add no new facts.
A sentence that only says what these claims leave open, uncertain or unproven is supported, unless one of the
claims does show it. A sentence asserting that something is false or does not happen needs a claim that says so.
Example: with claims only about laboratory tests, 'The evidence does not establish that this happens to you' is
supported, because no claim establishes it; 'This never happens' is not.
'sentence' is the id only, such as T1."""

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
