"""Permissioned local imports. Only configured roots or explicit uploads; private namespaces."""
from __future__ import annotations

import io
import os
from pathlib import Path

from app.db.database import dumps, new_id, now
from app.ingest.parsers import ParseError, Parsed, normalize, parse_isolated
from app.ingest.store import save_document

FORMATS = {".pdf": "application/pdf", ".md": "text/markdown", ".txt": "text/plain", ".html": "text/html",
           ".htm": "text/html", ".rst": "text/plain", ".csv": "text/csv", ".json": "application/json",
           ".py": "text/plain", ".ts": "text/plain", ".toml": "text/plain",
           ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX_FILES = 500


class ImportRefused(ValueError):
    pass


def create_collection(svc, name: str, private: bool = True) -> dict:
    row = {"id": new_id("col"), "name": name.strip()[:120], "private": int(private), "created_at": now()}
    if not row["name"]:
        raise ImportRefused("a collection needs a name")
    if not svc.db.insert("collections", row, ignore=True):
        raise ImportRefused("a collection with that name already exists")
    return row


def resolve_inside_roots(path: str, roots: list[str]) -> Path:
    """Resolve symlinks and '..' first, then require the real path to stay inside an allowed root."""
    if not roots:
        raise ImportRefused("no import folders are allowed yet; add one under Settings")
    target = Path(path).expanduser().resolve()
    for root in roots:
        base = Path(root).expanduser().resolve()
        if target == base or target.is_relative_to(base):
            return target
    raise ImportRefused("that path is outside the allowed import folders")


def _docx(data: bytes) -> Parsed:
    import zipfile

    from docx import Document

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 100_000_000:
                raise ImportRefused("document expands to an unreasonable size")
        document = Document(io.BytesIO(data))
    except ImportRefused:
        raise
    except Exception as exc:
        raise ParseError("Unreadable DOCX") from exc
    lines = [("## " if p.style.name.startswith("Heading") else "") + p.text for p in document.paragraphs]
    for table in document.tables:
        lines.append("\n".join(" | ".join(c.text for c in row.cells) for row in table.rows))
    return Parsed(text=normalize("\n\n".join(lines)))


def ingest_bytes(svc, collection_id: str, name: str, data: bytes, path: str) -> dict:
    suffix = Path(name).suffix.lower()
    if suffix not in FORMATS:
        raise ImportRefused(f"unsupported format '{suffix}'")
    cfg = svc.settings
    if len(data) > cfg.fetch.max_bytes:
        raise ImportRefused("file exceeds the size limit")
    if not svc.db.one("SELECT 1 FROM collections WHERE id=?", (collection_id,)):
        raise KeyError(collection_id)
    if suffix == ".docx":
        parsed = _docx(data)
    else:
        mime = FORMATS[suffix] if suffix in (".pdf", ".html", ".htm") else "text/plain"
        parsed = parse_isolated(data, mime, cfg.fetch.max_pdf_pages, cfg.fetch.parse_timeout_seconds)
    saved = save_document(svc.db, svc.artifacts, parsed=parsed, raw=data, mime=FORMATS[suffix],
                          namespace=f"col:{collection_id}", path=path, title=parsed.title or Path(name).name,
                          source_type="local_file", chunk_tokens=cfg.retrieval.chunk_tokens,
                          overlap=cfg.retrieval.chunk_overlap)
    svc.db.insert("collection_members", {"collection_id": collection_id, "source_id": saved["source_id"],
                                         "path": path, "added_at": now()}, ignore=True)
    return saved


def import_path(svc, collection_id: str, path: str) -> dict:
    target = resolve_inside_roots(path, svc.settings.import_roots)
    if target.is_file():
        files = [target]
    elif target.is_dir():
        files = []
        for folder, dirs, names in os.walk(target, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"node_modules", "__pycache__"}]
            files += [Path(folder) / n for n in names if Path(n).suffix.lower() in FORMATS and not n.startswith(".")]
            if len(files) > MAX_FILES:
                raise ImportRefused(f"more than {MAX_FILES} files; import a narrower folder")
    else:
        raise ImportRefused("path does not exist")
    imported, skipped = [], []
    for file in sorted(files):
        try:
            real = resolve_inside_roots(str(file), svc.settings.import_roots)  # symlinked files too
            if real.stat().st_size > svc.settings.fetch.max_bytes:
                raise ImportRefused("file exceeds the size limit")
            saved = ingest_bytes(svc, collection_id, real.name, real.read_bytes(), str(real))
            imported.append({"file": str(file), **saved})
        except (ImportRefused, ParseError, OSError) as exc:
            skipped.append({"file": str(file), "reason": str(exc)})
    svc.db.insert("audit_log", {"ts": now(), "actor": "operator", "action": "library_import",
                                "detail": dumps({"collection": collection_id, "files": len(imported)})})
    svc.retriever.process_outbox(1000)
    return {"imported": imported, "skipped": skipped}
