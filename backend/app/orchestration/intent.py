"""Keeping a plan on the question that was asked, and noticing questions the web cannot answer."""
from __future__ import annotations

import re

from app.inference.contracts import Plan
from app.retrieval.service import terms

PERSONAL_RE = re.compile(
    r"\b(?:my|our)\s+(?:own\s+)?(?:[\w-]+\s){0,2}?(project|codebase|code|repo|repository|board|pc|computer|machine|"
    r"laptop|app|application|data|dataset|database|system|server|setup|network|account|results?|build|drone|website|"
    r"pipeline|model)\b", re.I)
NOT_A_NAME = set("what which who whom how why when where is are am does do did can could should would will the a an "
                 "compare find explain research summarise summarize list show tell give i my our".split())


def personal_subject(goal: str) -> str:
    """'project' for "Is Claude sabotaging my project?": the answer depends on something only the user has."""
    found = PERSONAL_RE.search(goal)
    return found.group(1).lower() if found else ""


def _names(goal: str) -> set[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]*", goal)
    return {w for w in words if (w[0].isupper() or any(c.isdigit() for c in w)) and w.lower() not in NOT_A_NAME}


def drift_problems(goal: str, plan: Plan) -> list[str]:
    """A named thing no question mentions, or a question that shares nothing with the goal."""
    texts = [" ".join([o.question, o.evidence_criteria, *o.requirements, *(q.text for q in o.queries)])
             for o in plan.objectives]
    whole = " ".join(texts).lower()
    problems = [f"no question covers '{name}', which the goal names" for name in sorted(_names(goal))
                if name.lower() not in whole]
    wanted = {t[:5] for t in terms(goal) if t not in NOT_A_NAME}
    for objective, text in zip(plan.objectives, texts):
        if wanted and not wanted & {t[:5] for t in terms(text)}:
            problems.append(f"the question '{objective.question[:120]}' shares nothing with the goal")
    return problems


ASKING = NOT_A_NAME | set("me we us mine please about whether if there any it its this that".split())


def question_query(goal: str) -> str:
    """The goal itself as a search. A plan's paraphrases can miss the people who asked, or alleged, the very
    same thing."""
    first = re.split(r"(?<=[.?!])\s+|\n", goal.strip())[0]
    words = [w.rstrip(".") for w in re.findall(r"[A-Za-z0-9][\w.\-]*", first)]
    return " ".join([w for w in words if w and w.lower() not in ASKING][:12])
