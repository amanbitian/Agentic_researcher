"""Structure-aware chunks that are exact slices of the normalized text (start/end offsets)."""
from __future__ import annotations

import re
from dataclasses import dataclass

CHUNKER_VERSION = "chunk-1"


def estimate_tokens(text: str) -> int:
    return max(1, int(len(text) / 3.6))


@dataclass
class Chunk:
    ord: int
    start: int
    end: int
    text: str
    page: int | None
    section: str | None


def _blocks(text: str, max_chars: int) -> list[tuple[int, int]]:
    """Paragraph spans; oversized ones split at sentence or line ends. Tables stay whole if they fit."""
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"[^\n](?:.|\n(?!\n))*", text):
        start, end = match.span()
        while end - start > max_chars:
            window = text[start:start + max_chars]
            cuts = [m.end() for m in re.finditer(r"(?<=[.!?])\s+|\n", window)]
            cut = next((c for c in reversed(cuts) if c > max_chars // 3), max_chars)
            spans.append((start, start + cut))
            start += cut
        if text[start:end].strip():
            spans.append((start, end))
    return spans


def chunk_text(text: str, pages: list[list[int]], sections: list[list], *, target_tokens: int = 500,
               overlap: float = 0.12) -> list[Chunk]:
    target = int(target_tokens * 3.6)
    spans = _blocks(text, target)
    heading_starts = {s[0] for s in sections}
    page_starts = {p[1] for p in pages}
    groups: list[tuple[int, int]] = []
    current: list[tuple[int, int]] = []
    for span in spans:
        boundary = span[0] in heading_starts or span[0] in page_starts
        if current and (span[1] - current[0][0] > target or (boundary and current[-1][1] - current[0][0] > target // 4)):
            groups.append((current[0][0], current[-1][1]))
            tail = current[-1]
            # Carry the last paragraph forward as overlap when it is small and on the same page/section.
            current = [tail] if not boundary and tail[1] - tail[0] <= target * overlap else []
        current.append(span)
    if current:
        groups.append((current[0][0], current[-1][1]))
    chunks = []
    for index, (start, end) in enumerate(groups):
        page = next((p[0] for p in pages if p[1] <= start < p[2] + 2), None)
        section = None
        for offset, heading in sections:
            if offset <= start:
                section = heading
        chunks.append(Chunk(index, start, end, text[start:end], page, section))
    return chunks
