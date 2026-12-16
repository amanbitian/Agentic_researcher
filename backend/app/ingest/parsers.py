"""HTML / PDF / text parsing into one normalized text with page and section anchors.
Heavy parsing runs in a child process with a wall-clock limit (see parse_isolated)."""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

PARSER_VERSION = "parse-1 (trafilatura/pypdf, norm-1)"
MAX_TEXT_CHARS = 1_500_000


class ParseError(Exception):
    pass


@dataclass
class Parsed:
    title: str = ""
    text: str = ""
    published: str = ""
    pages: list[list[int]] = field(default_factory=list)  # [page_number, start, end]
    sections: list[list] = field(default_factory=list)  # [start, heading]
    warnings: list[str] = field(default_factory=list)
    license: str = ""
    links: list[list[str]] = field(default_factory=list)  # [href, anchor text], HTML only


def normalize(text: str) -> str:
    """Reproducible normalization; every stored offset refers to its output."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f​﻿]", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _sections(text: str) -> list[list]:
    return [[m.start(), m.group(2).strip()[:200]] for m in re.finditer(r"(?m)^(#{1,6}) +(.+)$", text)]


def parse_html(body: bytes) -> Parsed:
    import trafilatura

    raw = trafilatura.extract(body, output_format="markdown", include_tables=True, include_comments=False,
                              include_links=False, include_images=False, favor_recall=True)
    meta = trafilatura.extract_metadata(body)
    if not raw:
        raise ParseError("No readable text in the HTML (possibly script-rendered)")
    text = normalize(raw)
    from app.ingest.discovery import extract_links

    return Parsed(links=extract_links(body), title=(meta.title or "") if meta else "", text=text,
                  published=(meta.date or "") if meta else "",
                  sections=_sections(text), license=(getattr(meta, "license", "") or "") if meta else "")


def _broken_table(text: str) -> bool:
    return sum(1 for line in text.splitlines() if re.fullmatch(r"[-+]?[\d.,]+\s?%?", line.strip())) >= 6


def parse_pdf(body: bytes, max_pages: int) -> Parsed:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("PDF is encrypted")
        total = len(reader.pages)
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"Unreadable PDF: {type(exc).__name__}") from exc
    out = Parsed()
    if total > max_pages:
        out.warnings.append(f"Only the first {max_pages} of {total} pages were parsed")
    parts: list[str] = []
    offset = 0
    empty = 0
    for number, page in enumerate(reader.pages[:max_pages], start=1):
        try:
            content = normalize(page.extract_text() or "")
            if _broken_table(content):  # cells landed on separate lines; keep rows together instead
                content = normalize(page.extract_text(extraction_mode="layout") or "") or content
        except Exception:
            content = ""
            out.warnings.append(f"Page {number} could not be extracted")
        if not content:
            empty += 1
            continue
        out.pages.append([number, offset, offset + len(content)])
        parts.append(content)
        offset += len(content) + 2
        if offset > MAX_TEXT_CHARS:
            break
    out.text = "\n\n".join(parts)
    if empty:
        out.warnings.append(f"{empty} page(s) had no text layer (scanned or image-only; OCR not applied)")
    if not out.text:
        raise ParseError("PDF has no extractable text layer (scanned document; OCR is not configured)")
    info = reader.metadata
    out.title = str(info.title or "")[:300] if info else ""
    return out


def parse_text(body: bytes) -> Parsed:
    text = normalize(body.decode("utf-8", "replace"))
    if not text:
        raise ParseError("Empty document")
    first = next((line for line in text.splitlines() if line.strip()), "")
    return Parsed(title=first.lstrip("# ")[:200], text=text, sections=_sections(text))


def parse_bytes(body: bytes, content_type: str, max_pages: int = 150) -> Parsed:
    if body.startswith(b"%PDF") or content_type == "application/pdf":
        parsed = parse_pdf(body, max_pages)
    elif content_type in {"text/html", "application/xhtml+xml"}:
        parsed = parse_html(body)
    else:
        parsed = parse_text(body)
    if len(parsed.text) > MAX_TEXT_CHARS:
        parsed.text = parsed.text[:MAX_TEXT_CHARS]
        parsed.warnings.append("Text truncated at the size limit")
    return parsed


def parse_isolated(body: bytes, content_type: str, max_pages: int, timeout: float) -> Parsed:
    request = json.dumps({"content_type": content_type, "max_pages": max_pages,
                          "body": base64.b64encode(body).decode()})
    try:
        proc = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("parse_worker.py"))],
                              input=request.encode(), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ParseError("Parser exceeded its time limit") from exc
    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise ParseError(f"Parser process failed (exit {proc.returncode})") from exc
    if "error" in result:
        raise ParseError(result["error"])
    return Parsed(**result)


def to_json(parsed: Parsed) -> str:
    return json.dumps(asdict(parsed))
