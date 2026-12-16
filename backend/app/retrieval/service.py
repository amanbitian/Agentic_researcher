"""Hybrid retrieval: FTS5/BM25 + optional dense vectors, RRF fusion, optional cross-encoder,
source-family diversity. SQLite stays authoritative; vectors are rebuildable."""
from __future__ import annotations

import hashlib
import heapq
import re
import threading
from typing import Any, Iterable

from app.config.settings import Settings
from app.db.database import Database, dumps, now
from app.evidence.quality import quality
from app.observability.events import cache_get, cache_put
from app.retrieval.models import LocalModels

STOPWORDS = set("a an and are as at be been by can do does for from has have how in into is it its of on or "
                "that the their there these this to was were what when where which who why will with".split())
RANKING_VERSION = "rank-2"
DENSE_BATCH = 20_000


def rrf(ranked_lists: Iterable[list[str]], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for position, item in enumerate(ranked, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + position)
    return scores


def terms(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.\-]*[A-Za-z0-9]|[A-Za-z0-9]", text.lower()):
        if word not in STOPWORDS and len(word) > 1:
            seen.setdefault(word)
    return list(seen)


def fts_query(text: str) -> str:
    return " OR ".join('"' + t.replace('"', "") + '"' for t in terms(text)[:24])


class Retriever:
    def __init__(self, settings: Settings, db: Database, models: LocalModels):
        self.settings, self.db, self.models = settings, db, models
        self._checked_index = ""
        self._indexing = threading.Lock()  # two tasks must not embed the same queued passages

    @property
    def index_id(self) -> str:
        return "idx_" + hashlib.sha256(self.settings.retrieval.embedding_model.encode()).hexdigest()[:12]

    def process_outbox(self, limit: int = 200) -> int:
        """Bring vectors up to date. Without an embedding model the outbox simply stays queued."""
        with self._indexing:
            return self._process_outbox(limit)

    def _process_outbox(self, limit: int) -> int:
        self.reindex_missing()
        rows = self.db.all("SELECT * FROM index_outbox WHERE attempts<5 ORDER BY id LIMIT ?", (limit,))
        deletes = [r for r in rows if r["op"] == "delete"]
        for row in deletes:
            self.db.run("DELETE FROM index_outbox WHERE id=?", (row["id"],))  # vectors are keyed by content hash
        upserts = [r for r in rows if r["op"] == "upsert"]
        if not upserts or not self.settings.retrieval.embedding_model:
            return len(deletes)
        passages = []
        for row in upserts:
            passage = self.db.one("SELECT hash,text FROM passages WHERE id=?", (row["passage_id"],))
            if passage and not self.db.one("SELECT 1 FROM embeddings WHERE passage_hash=? AND index_id=?",
                                           (passage["hash"], self.index_id)):
                passages.append(passage)
        if passages:
            vectors = self.models.embed([p["text"] for p in passages])
            if vectors is None:
                return len(deletes)
            with self.db.tx():
                self.db.insert("index_versions", {"id": self.index_id, "model": self.settings.retrieval.embedding_model,
                                                  "dimension": len(vectors[0]), "created_at": now()}, ignore=True)
                for passage, vector in zip(passages, vectors):
                    self.db.insert("embeddings", {"passage_hash": passage["hash"], "index_id": self.index_id,
                                                  "vector": vector.astype("float32").tobytes()}, ignore=True)
        with self.db.tx():
            for row in upserts:
                self.db.run("DELETE FROM index_outbox WHERE id=?", (row["id"],))
        return len(rows)

    def reindex_missing(self) -> int:
        """After the embedding model changes, queue every passage the new index has no vector for."""
        if not self.settings.retrieval.embedding_model or self._checked_index == self.index_id:
            return 0
        self._checked_index = self.index_id
        return self.db.run(
            "INSERT INTO index_outbox (passage_id,op,created_at) SELECT p.id,'upsert',? FROM passages p WHERE "
            "NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.passage_hash=p.hash AND e.index_id=?) AND "
            "NOT EXISTS (SELECT 1 FROM index_outbox o WHERE o.passage_id=p.id)", (now(), self.index_id))

    def _scope(self, source_version_ids: list[str] | None, namespaces: list[str]) -> tuple[str, list[Any]]:
        marks = ",".join("?" for _ in namespaces)
        sql = f"s.namespace IN ({marks})"
        params: list[Any] = list(namespaces)
        if source_version_ids is not None:
            sql += f" AND p.source_version_id IN ({','.join('?' for _ in source_version_ids) or 'NULL'})"
            params += source_version_ids
        return sql, params

    def lexical(self, query: str, scope: str, params: list, limit: int) -> list[str]:
        match = fts_query(query)
        if not match:
            return []
        rows = self.db.all(
            "SELECT p.id FROM passages_fts f JOIN passages p ON p.rowid=f.rowid "
            "JOIN source_versions v ON v.id=p.source_version_id JOIN sources s ON s.id=v.source_id "
            f"WHERE passages_fts MATCH ? AND {scope} ORDER BY bm25(passages_fts) LIMIT ?",
            (match, *params, limit))
        return [r["id"] for r in rows]

    def dense(self, query: str, scope: str, params: list, limit: int) -> list[str] | None:
        if not self.settings.retrieval.embedding_model:
            return None
        encoded = self.models.embed([query])
        if encoded is None:
            return None
        import numpy as np

        # Exact search over the whole corpus, a batch at a time, so no passage is ever silently left out.
        wanted = encoded[0].astype("float32")
        best: list[tuple[float, str]] = []
        after = 0
        while True:
            rows = self.db.all(
                "SELECT p.rowid AS r,p.id,e.vector FROM passages p JOIN source_versions v ON v.id=p.source_version_id "
                "JOIN sources s ON s.id=v.source_id JOIN embeddings e ON e.passage_hash=p.hash "
                f"WHERE e.index_id=? AND p.rowid>? AND {scope} ORDER BY p.rowid LIMIT ?",
                (self.index_id, after, *params, DENSE_BATCH))
            if not rows:
                break
            after = rows[-1]["r"]
            matrix = np.frombuffer(b"".join(r["vector"] for r in rows), dtype="float32").reshape(len(rows), -1)
            best = heapq.nlargest(limit, best + list(zip((matrix @ wanted).tolist(), (r["id"] for r in rows))))
        return [passage_id for _, passage_id in best]

    def status(self) -> dict[str, Any]:
        semantic = bool(self.settings.retrieval.embedding_model) and "embedding" not in self.models.errors
        return {"mode": "hybrid" if semantic else "lexical-only", "degraded": not semantic,
                "degraded_reason": None if semantic else
                self.models.errors.get("embedding", "no local embedding model is configured"),
                "pending_index": self.db.scalar("SELECT COUNT(*) FROM index_outbox"),
                "models": self.models.status()}

    def search(self, query: str, *, namespaces: list[str], source_version_ids: list[str] | None = None,
               limit: int = 8, per_family: int = 3, use_cache: bool = True) -> dict[str, Any]:
        cfg = self.settings.retrieval
        snapshot = (self.db.scalar("SELECT COUNT(*) FROM feedback WHERE target_type='source'"),
                    self.db.scalar("SELECT COALESCE(MAX(rowid),0) FROM passages"),
                    self.db.scalar("SELECT COUNT(*) FROM embeddings"))
        key = "rank:" + hashlib.sha256(dumps([
            RANKING_VERSION, " ".join(terms(query)), sorted(namespaces), sorted(source_version_ids or []),
            source_version_ids is None, limit, per_family, cfg.model_dump(), snapshot]).encode()).hexdigest()
        if use_cache and (cached := cache_get(self.db, key, "retrieval")) is not None:
            return cached
        scope, params = self._scope(source_version_ids, namespaces)
        lexical = self.lexical(query, scope, params, cfg.shortlist) if cfg.mode != "dense" else []
        dense = self.dense(query, scope, params, cfg.shortlist) if cfg.mode != "lexical" else None
        if cfg.mode == "dense" and dense is None:
            lexical = self.lexical(query, scope, params, cfg.shortlist)
        fused = rrf([lst for lst in (lexical, dense or []) if lst], cfg.rrf_k)
        ordered = sorted(fused, key=lambda i: (-fused[i], i))[:cfg.shortlist * 2]
        results = []
        if ordered:
            marks = ",".join("?" for _ in ordered)
            rows = {r["id"]: r for r in self.db.all(
                "SELECT p.id,p.source_version_id,p.ord,p.start,p.end,p.page,p.section,p.text,s.id AS source_id,"
                "s.family_id,s.title,s.url,s.doi,s.source_type,s.namespace,v.access_level,v.published_at,"
                "v.retraction_status FROM passages p JOIN source_versions v ON v.id=p.source_version_id "
                f"JOIN sources s ON s.id=v.source_id WHERE p.id IN ({marks})", tuple(ordered))}
            # Relevance first, weighted by how far the kind of source can be relied on. Retracted work is out.
            trust = {i: quality(r["source_type"], r["url"] or "", access_level=r["access_level"],
                                retraction=r["retraction_status"] or "")[0] for i, r in rows.items()}
            # Sources a reader rated poorly count for less from then on.
            distrusted = {r["target_id"] for r in self.db.all(
                "SELECT target_id FROM feedback WHERE target_type='source' AND rating IS NOT NULL "
                "GROUP BY target_id HAVING AVG(rating)<=2")}
            trust = {i: t * (0.4 if rows[i]["source_id"] in distrusted else 1) for i, t in trust.items()}
            ordered = sorted((i for i in ordered if rows[i]["retraction_status"] != "retracted"),
                             key=lambda i: (-fused[i] * (0.7 + 0.6 * trust[i]), i))[:cfg.shortlist]
            scores = self.models.rerank(query, [rows[i]["text"] for i in ordered]) if cfg.rerank else None
            if scores is not None:
                by_id = dict(zip(ordered, scores))
                # The reranker judges relevance; how far the source can be relied on still counts.
                ordered.sort(key=lambda i: -by_id[i] * (0.7 + 0.6 * trust[i]))
            families: dict[str, int] = {}
            for passage_id in ordered:
                row = rows[passage_id]
                if families.get(row["family_id"], 0) >= per_family:
                    continue
                families[row["family_id"]] = families.get(row["family_id"], 0) + 1
                results.append({**row, "scores": {
                    "lexical_rank": lexical.index(passage_id) + 1 if passage_id in lexical else None,
                    "dense_rank": dense.index(passage_id) + 1 if dense and passage_id in dense else None,
                    "rrf": round(fused[passage_id], 6), "source_quality": trust[passage_id],
                    "rerank_raw": by_id[passage_id] if scores is not None else None}})
                if len(results) >= limit:
                    break
        out = {"results": results, "mode": "hybrid" if dense is not None else "lexical-only",
               "reranked": bool(results) and results[0]["scores"]["rerank_raw"] is not None}
        namespace = "private" if any(n != "public" for n in namespaces) else "public"
        cache_put(self.db, key, "retrieval", namespace, out, 3600)
        return out
