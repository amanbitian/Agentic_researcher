"""Durable per-run events (monotonic seq), redacted structured logging, cache counters."""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from typing import Any

from app.db.database import Database, dumps, now

SECRET_PATTERNS = [
    re.compile(r"(?i)(authorization|api[_-]?key|token|password|secret)(\"?\s*[:=]\s*\"?)(?!Bearer\b)([^\s\"&,}]+)"),
    re.compile(r"(?i)(bearer\s+)()([A-Za-z0-9._\-]{8,})"),
    re.compile(r"(?i)([?&](?:key|api_key|token|sig|signature|email|mailto)=)()([^&\s\"]+)"),
    re.compile(r"()()\b(sk|tvly|ghp|github_pat|hf)[-_][A-Za-z0-9_\-]{10,}"),
]


def redact(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        item = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)), "level": record.levelname,
                "logger": record.name, "msg": record.getMessage()}
        item.update(getattr(record, "fields", {}))
        if record.exc_info:
            item["exception"] = self.formatException(record.exc_info)
        return redact(json.dumps(item, ensure_ascii=False, default=str))


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs may carry query text
    logging.getLogger("trafilatura").setLevel(logging.ERROR)


log = logging.getLogger("agentic")


def emit(db: Database, run_id: str, type_: str, **payload: Any) -> int:
    """Append an event. Payloads carry ids, counts and short public strings, never private passages."""
    with db.tx() as conn:
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
        conn.execute("INSERT INTO events (run_id,seq,type,ts,payload) VALUES (?,?,?,?,?)",
                     (run_id, seq, type_, now(), redact(dumps(payload))))
        return seq


def read_events(db: Database, run_id: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    rows = db.all("SELECT seq,type,ts,payload FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                  (run_id, after, limit))
    return [{"id": r["seq"], "type": r["type"], "ts": r["ts"], "payload": json.loads(r["payload"])} for r in rows]


def cache_count(db: Database, kind: str, hit: bool) -> None:
    column = "hits" if hit else "misses"
    db.run(f"INSERT INTO cache_stats (kind,{column}) VALUES (?,1) ON CONFLICT(kind) DO UPDATE SET {column}={column}+1",
           (kind,))


def cache_get(db: Database, key: str, kind: str) -> Any | None:
    row = db.one("SELECT value,expires_at FROM caches WHERE key=?", (key,))
    hit = bool(row) and (row["expires_at"] is None or row["expires_at"] > time.time())
    cache_count(db, kind, hit)
    return json.loads(row["value"]) if hit else None


def cache_put(db: Database, key: str, kind: str, namespace: str, value: Any, ttl: float | None) -> None:
    db.run("INSERT OR REPLACE INTO caches (key,kind,namespace,value,created_at,expires_at) VALUES (?,?,?,?,?,?)",
           (key, kind, namespace, dumps(value), time.time(), time.time() + ttl if ttl else None))
