"""Versioned source storage: dedup (DOI/arXiv/URL, exact and near duplicates), chunks, FTS, outbox."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.db.database import Database, dumps, new_id, now
from app.ingest.artifacts import ArtifactStore
from app.ingest.chunker import CHUNKER_VERSION, chunk_text, estimate_tokens
from app.ingest.discovery import primary_links
from app.ingest.parsers import PARSER_VERSION, Parsed
from app.security.urlguard import canonical_url

DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>\]\[(){}]+[A-Za-z0-9/]", re.I)
ARXIV_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arXiv:\s?)(\d{4}\.\d{4,5})(v\d+)?", re.I)


def simhash(text: str) -> str:
    words = re.findall(r"\w+", text.lower())
    if len(words) < 30:
        return ""
    weights = [0] * 64
    for index in range(len(words) - 2):
        shingle = " ".join(words[index:index + 3]).encode()
        value = int.from_bytes(hashlib.blake2b(shingle, digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += 1 if value >> bit & 1 else -1
    return f"{sum(1 << b for b in range(64) if weights[b] > 0):016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def canonical_key(url: str = "", doi: str = "", arxiv_id: str = "", path: str = "") -> str:
    if doi:
        return f"doi:{doi.lower()}"
    if arxiv_id:
        return f"arxiv:{arxiv_id}"
    if url:
        match = ARXIV_RE.search(url)
        if match:
            return f"arxiv:{match.group(1)}"
        doi_match = re.match(r"https?://(?:dx\.)?doi\.org/(10\..+)$", url, re.I)
        if doi_match:
            return f"doi:{doi_match.group(1).lower()}"
        return f"url:{canonical_url(url)}"
    return f"file:{path}"


def cited_origin(text: str, own_key: str) -> str:
    """If a page's only scholarly reference is one DOI/arXiv work, treat it as derived from it."""
    found = {f"doi:{d.lower().rstrip('.')}" for d in DOI_RE.findall(text)}
    found |= {f"arxiv:{m.group(1)}" for m in ARXIV_RE.finditer(text)}
    found.discard(own_key)
    return next(iter(found)) if len(found) == 1 else ""


def save_document(db: Database, artifacts: ArtifactStore, *, parsed: Parsed, raw: bytes | None, mime: str,
                  namespace: str, url: str = "", final_url: str = "", doi: str = "", arxiv_id: str = "",
                  title: str = "", source_type: str = "web", access_level: str = "full", published: str = "",
                  license_: str = "", retraction: str = "", metadata: dict[str, Any] | None = None,
                  path: str = "", chunk_tokens: int = 500, overlap: float = 0.12) -> dict[str, Any]:
    text_bytes = parsed.text.encode("utf-8")
    text_hash = artifacts.put(text_bytes, "text/plain")
    raw_hash = artifacts.put(raw, mime) if raw else None
    key = canonical_key(url, doi, arxiv_id, path)
    title = (title or parsed.title or url or path)[:500]
    fingerprint = simhash(parsed.text)
    chunks = chunk_text(parsed.text, parsed.pages, parsed.sections, target_tokens=chunk_tokens, overlap=overlap)
    metadata = dict(metadata or {})
    if parsed.links and (url or final_url):
        metadata["links"] = [canonical_url(u) for u, _, _ in primary_links(parsed.links, final_url or url)][:60]
    with db.tx() as conn:
        source = db.one("SELECT * FROM sources WHERE namespace=? AND canonical_key=?", (namespace, key))
        if source is None:
            family = None
            origin = cited_origin(parsed.text, key) if source_type == "web" else ""
            if origin:
                row = db.one("SELECT family_id FROM sources WHERE namespace=? AND canonical_key=?", (namespace, origin))
                family = row["family_id"] if row else "origin:" + origin
            if family is None:
                row = db.one("SELECT family_id FROM sources WHERE namespace=? AND canonical_key!=? AND id IN "
                             "(SELECT source_id FROM source_versions WHERE text_hash=?)", (namespace, key, text_hash))
                family = row["family_id"] if row else None
            if family is None and fingerprint:
                for row in db.all("SELECT family_id,simhash FROM sources WHERE namespace=? AND simhash!=''", (namespace,)):
                    if hamming(row["simhash"], fingerprint) <= 3:
                        family = row["family_id"]
                        break
            if family is None:
                family = "origin:" + key if key.startswith(("doi:", "arxiv:")) else None
            source_id = new_id("src")
            db.insert("sources", {"id": source_id, "namespace": namespace, "canonical_key": key, "url": url or None,
                                  "doi": doi or None, "arxiv_id": arxiv_id or None, "title": title,
                                  "source_type": source_type, "family_id": family or source_id,
                                  "simhash": fingerprint, "metadata": dumps(metadata), "created_at": now()})
        else:
            source_id = source["id"]
            # Metadata moves on even when the text does not.
            merged = {**json.loads(source["metadata"] or "{}"), **{k: v for k, v in metadata.items() if v}}
            db.run("UPDATE sources SET metadata=?,doi=COALESCE(doi,?) WHERE id=?", (dumps(merged), doi or None, source_id))
        existing = db.one("SELECT id FROM source_versions WHERE source_id=? AND text_hash=?", (source_id, text_hash))
        if existing:
            db.run("UPDATE source_versions SET retraction_status=COALESCE(?,retraction_status),fetched_at=?,"
                   "published_at=COALESCE(published_at,?) WHERE id=?",
                   (retraction or None, now(), published or parsed.published or None, existing["id"]))
            return {"source_id": source_id, "source_version_id": existing["id"], "new": False}
        version = 1 + (db.scalar("SELECT MAX(version) FROM source_versions WHERE source_id=?", (source_id,)) or 0)
        version_id = new_id("sv")
        db.insert("source_versions", {
            "id": version_id, "source_id": source_id, "version": version, "raw_hash": raw_hash, "text_hash": text_hash,
            "requested_url": url or None, "final_url": final_url or url or None, "fetched_at": now(),
            "published_at": published or parsed.published or None, "access_level": access_level,
            "parser_version": PARSER_VERSION, "mime": mime, "license": license_ or parsed.license or None,
            "retraction_status": retraction or None, "warnings": dumps(parsed.warnings), "pages": len(parsed.pages) or None})
        for chunk in chunks:
            passage_id = f"p_{version_id[3:]}_{chunk.ord}"
            rowid = db.insert("passages", {
                "id": passage_id, "source_version_id": version_id, "ord": chunk.ord, "start": chunk.start,
                "end": chunk.end, "page": chunk.page, "section": chunk.section, "text": chunk.text,
                "hash": hashlib.sha256(chunk.text.encode()).hexdigest(), "tokens": estimate_tokens(chunk.text),
                "chunker_version": CHUNKER_VERSION})
            conn.execute("INSERT INTO passages_fts (rowid,text,title) VALUES (?,?,?)", (rowid, chunk.text, title))
            db.insert("index_outbox", {"passage_id": passage_id, "op": "upsert", "created_at": now()})
    return {"source_id": source_id, "source_version_id": version_id, "new": True}


def delete_source(db: Database, artifacts: ArtifactStore, source_id: str) -> None:
    """Refuses if any evidence or citation still references one of its versions."""
    with db.tx() as conn:
        pinned = db.scalar("SELECT COUNT(*) FROM evidence e JOIN source_versions v ON v.id=e.source_version_id "
                           "WHERE v.source_id=?", (source_id,))
        if pinned:
            raise ValueError("This source is cited by recorded evidence and cannot be deleted")
        rows = db.all("SELECT p.rowid AS r,p.id FROM passages p JOIN source_versions v ON v.id=p.source_version_id "
                      "WHERE v.source_id=?", (source_id,))
        for row in rows:
            conn.execute("DELETE FROM passages_fts WHERE rowid=?", (row["r"],))
            db.insert("index_outbox", {"passage_id": row["id"], "op": "delete", "created_at": now()})
        conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
    artifacts.collect_garbage()
