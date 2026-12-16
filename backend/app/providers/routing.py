"""Send each query to the providers likely to hold an answer, instead of every provider for every query."""
from __future__ import annotations

import re

SCHOLARLY = {"arxiv", "openalex", "crossref", "semantic_scholar", "europepmc"}
RESEARCHY = re.compile(r"\b(stud(y|ies)|paper|evaluation|benchmark|experiment\w*|measur\w*|accuracy|effect|efficacy|"
                       r"trial|survey|method|model|algorithm|quantiz\w*|training|inference|research|analysis|"
                       r"clinical|meta-analysis|hallucinat\w*|alignment|safety)\b", re.I)
MEDICAL = re.compile(r"\b(clinical|patient|disease|drug|therap\w*|medical|medicine|health|cancer|diet|sleep|"
                     r"symptom\w*|diagnos\w*|vaccin\w*|protein|gene|cell)\b", re.I)
CODE = re.compile(r"\b(github|repositor\w*|library|sdk|api|cli|firmware|driver|install\w*|source code|package|"
                  r"plugin|framework|open[- ]source)\b", re.I)
MODELS = re.compile(r"\b(hugging ?face|checkpoint|gguf|quantiz\w*|dataset|model card|llm|embedding|fine-?tun\w*)\b", re.I)


def route(adapters: list, query: str, intent: str) -> list:
    """Web search always; specialised indexes only for queries they can answer. Never empty when any are eligible."""
    def wanted(adapter) -> bool:
        name = adapter.name
        if name == "europepmc":
            return bool(MEDICAL.search(query))
        if name in SCHOLARLY:
            return bool(RESEARCHY.search(query)) or intent == "primary"
        if name == "github":
            return bool(CODE.search(query))
        if name == "huggingface":
            return bool(MODELS.search(query))
        return True

    return [a for a in adapters if wanted(a)] or adapters
