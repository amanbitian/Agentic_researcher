"""Offline exports of one report version: Markdown, HTML, DOCX, PDF, JSON bundle, CSV, BibTeX, CSL-JSON."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import re
from typing import Any

from app.db.database import new_id, now
from app.synthesis import report

FORMATS = {"md": "text/markdown", "html": "text/html", "docx":
           "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "pdf": "application/pdf",
           "json": "application/json", "csv": "text/csv", "bib": "application/x-bibtex", "csl": "application/json"}
KIND_LABEL = {"observation": "", "inference": "Inference: ", "hypothesis": "Hypothesis: ",
              "recommendation": "Recommendation: "}


def blocks(data: dict) -> list[tuple[str, str]]:
    """Format-neutral document: (style, text)."""
    out: list[tuple[str, str]] = [("title", data["title"])]
    out.append(("note", f"Status: {data['status']} \u00b7 version {data['version']} \u00b7 {data['created_at'][:10]}. "
                        "Claims were checked by automated local models and rules; this is not peer review."))
    if data["audit"].get("fixture_data"):
        out.append(("note", "FIXTURE DATA: produced in demonstration mode from synthetic sources. Not research."))
    for section in data["sections"]:
        out.append(("h2", section["title"]))
        for paragraph in section["paragraphs"]:
            cited = paragraph.get("citations", [])
            against = sorted({c["number"] for c in cited if c["relation"] == "contradicts"})
            marks = "".join(f"[{n}]" for n in sorted({c["number"] for c in cited if c["relation"] != "contradicts"}))
            if against:
                marks += f" (contradicted by {''.join(f'[{n}]' for n in against)})"
            out.append(("p", f"{KIND_LABEL[paragraph['kind']]}{paragraph['text']} {marks}".strip()))
        if section.get("objective_id") and section.get("limitations"):
            out.append(("note", "Not settled by the evidence used for this section:"))
        out += [("li", item) for item in section.get("limitations", [])]
    out.append(("h2", "Limitations and gaps"))
    out += [("li", item) for item in data["limitations"]] or [("p", "None recorded.")]
    audit = data["audit"]
    if "sources_discovered" in audit:
        out.append(("note", f"Sources: {audit['sources_discovered']} discovered, {audit['sources_screened']} screened, "
                            f"{audit['sources_retrieved']} retrieved, {audit['sources_cited']} cited."))
    out.append(("h2", "References"))
    for ref in data["references"]:
        link = f"https://doi.org/{ref['doi']}" if ref["doi"] else (ref["final_url"] or ref["url"] or "local file")
        flags = []
        if ref["access_level"] != "full":
            flags.append(ref["access_level"].replace("_", " "))
        if ref["retraction_status"]:
            flags.append(ref["retraction_status"].upper())
        out.append(("ref", f"[{ref['number']}] {ref['title']}. {ref['source_type']}; published "
                           f"{ref['published_at'] or 'date unknown'}; retrieved {ref['fetched_at'][:10]}"
                           f"{'; ' + ', '.join(flags) if flags else ''}. {link}"))
        for quote in list({(q["start"], q["end"]): q for q in ref["quotes"]}.values())[:4]:  # two claims can share a quote
            where = f"p. {quote['page']}" if quote["page"] else (quote["section"] or f"chars {quote['start']}-{quote['end']}")
            if quote["relation"] == "contradicts":
                where = f"contradicts the claim; {where}"
            out.append(("quote", f"\u201c{quote['quote'][:400]}\u201d ({where})"))
    return out


def to_markdown(data: dict) -> str:
    def esc(text: str) -> str:
        return re.sub(r"([\\`*_<>\[\]#|])", r"\\\1", text).replace("\n", " ")

    prefix = {"title": "# ", "h2": "## ", "li": "- ", "quote": "  > ", "note": "> ", "p": "", "ref": ""}
    lines = []
    for style, text in blocks(data):
        lines.append(prefix[style] + esc(text).replace("\\[", "[").replace("\\]", "]"))
        if style != "li":
            lines.append("")
    return "\n".join(lines)


def to_html(data: dict) -> str:
    tags = {"title": "h1", "h2": "h2", "p": "p", "li": "li", "quote": "blockquote", "note": "aside", "ref": "p"}
    body, in_list = [], False
    for style, text in blocks(data):
        if style == "li" and not in_list:
            body.append("<ul>")
            in_list = True
        elif style != "li" and in_list:
            body.append("</ul>")
            in_list = False
        body.append(f"<{tags[style]}>{html.escape(text)}</{tags[style]}>")
    if in_list:
        body.append("</ul>")
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{html.escape(data['title'])}</title><style>body{{font:16px/1.55 system-ui;max-width:52rem;"
            "margin:2rem auto;padding:0 1rem}blockquote{color:#444;border-left:3px solid #999;padding-left:.8rem}"
            "aside{background:#f1f1f1;padding:.6rem}</style></head><body>" + "".join(body) + "</body></html>")


def to_docx(data: dict) -> bytes:
    from docx import Document

    def xml_safe(text: str) -> str:
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)

    document = Document()
    for style, text in blocks(data):
        text = xml_safe(text)
        if style == "title":
            document.add_heading(text, 0)
        elif style == "h2":
            document.add_heading(text, 1)
        elif style == "li":
            document.add_paragraph(text, style="List Bullet")
        elif style == "quote":
            document.add_paragraph(text, style="Intense Quote")
        else:
            document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _pdf_font() -> str:
    """Use a system Unicode font when present; the built-in Helvetica covers Latin-1 only."""
    from pathlib import Path

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for path in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"):
        if Path(path).is_file():
            pdfmetrics.registerFont(TTFont("ReportFont", path))
            return "ReportFont"
    return "Helvetica"


def to_pdf(data: dict) -> bytes:
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    font = _pdf_font()
    sizes = {"title": 18, "h2": 13, "p": 10, "li": 10, "quote": 9, "note": 9, "ref": 9}
    styles = {name: ParagraphStyle(name, fontName=font, fontSize=size, leading=size * 1.4, spaceAfter=6,
                                   spaceBefore=8 if name == "h2" else 0, leftIndent=14 if name in ("li", "quote") else 0)
              for name, size in sizes.items()}
    out = io.BytesIO()
    SimpleDocTemplate(out, title=data["title"]).build(
        [Paragraph(html.escape(("\u2022 " if style == "li" else "") + text), styles[style]) for style, text in blocks(data)])
    return out.getvalue()


def to_json(data: dict, svc) -> str:
    claims = [svc.ledger.claim_detail(claim_id) for claim_id in data["claims"]]
    return json.dumps({"report": data, "claim_evidence_bundle": claims}, ensure_ascii=False, indent=1)


def to_csv(data: dict) -> str:
    """Claim table. Cells that a spreadsheet could execute are neutralised."""
    def safe(value: Any) -> Any:
        text = str(value if value is not None else "")
        return "'" + text if text[:1] in ("=", "+", "-", "@", "\t") else text

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["claim_id", "status", "claim_type", "claim", "qualifiers", "reference", "relation", "quote", "page"])
    for ref in data["references"]:
        for quote in ref["quotes"]:
            claim = data["claims"][quote["claim_id"]]
            writer.writerow([safe(v) for v in (claim["id"], claim["status"], claim["claim_type"], claim["proposition"],
                                               claim["qualifiers"], ref["number"], quote["relation"], quote["quote"],
                                               quote["page"])])
    return out.getvalue()


def _bibliographic(data: dict) -> list[dict]:
    """Only entries with enough recorded metadata; nothing is inferred."""
    return [r for r in data["references"] if r["title"] and r["namespace"] == "public" and (r["doi"] or r["final_url"] or r["url"])]


def to_bibtex(data: dict) -> str:
    def esc(text: str) -> str:
        return re.sub(r"([{}%&#_$])", r"\\\1", str(text).replace("\\", " "))

    entries = []
    for ref in _bibliographic(data):
        fields = {"title": "{" + esc(ref["title"]) + "}",
                  "author": " and ".join(esc(a) for a in ref["metadata"].get("authors", [])),
                  "year": (ref["published_at"] or "")[:4], "doi": ref["doi"] or "",
                  "url": ref["final_url"] or ref["url"] or "", "urldate": ref["fetched_at"][:10]}
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields.items() if v)
        entries.append(f"@{'article' if ref['doi'] else 'misc'}{{ref{ref['number']},\n{body}\n}}")
    return "\n\n".join(entries) + "\n"


def to_csl(data: dict) -> str:
    items = []
    for ref in _bibliographic(data):
        item = {"id": f"ref{ref['number']}", "type": "article" if ref["doi"] else "webpage", "title": ref["title"],
                "URL": ref["final_url"] or ref["url"], "author": [{"literal": a} for a in ref["metadata"].get("authors", [])]}
        if ref["doi"]:
            item["DOI"] = ref["doi"]
        if (ref["published_at"] or "")[:4].isdigit():
            item["issued"] = {"date-parts": [[int(ref["published_at"][:4])]]}
        items.append(item)
    return json.dumps(items, ensure_ascii=False, indent=1)


def export(svc, report_id: str, fmt: str, version: int | None = None) -> dict:
    if fmt not in FORMATS:
        raise ValueError(f"unsupported format '{fmt}'")
    data = report.load(svc, report_id, version)
    if data is None:
        raise KeyError(report_id)
    render = {"md": to_markdown, "html": to_html, "docx": to_docx, "pdf": to_pdf, "csv": to_csv,
              "bib": to_bibtex, "csl": to_csl}
    content = to_json(data, svc) if fmt == "json" else render[fmt](data)
    payload = content if isinstance(content, bytes) else content.encode("utf-8")
    export_id = new_id("exp")
    folder = svc.settings.data_path / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{export_id}.{fmt}"
    path.write_bytes(payload)
    row = {"id": export_id, "report_id": report_id, "version": data["version"], "format": fmt, "path": path.name,
           "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload), "created_at": now()}
    svc.db.insert("exports", row)
    return row
