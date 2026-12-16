"""Immutable hash-addressed files (temp write, fsync, atomic rename) plus refcounts."""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from app.db.database import Database, now


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ArtifactStore:
    def __init__(self, root: Path, db: Database):
        self.root = Path(root)
        self.db = db
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, digest: str) -> Path:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Invalid artifact hash")
        return self.root / digest[:2] / digest

    def put(self, data: bytes, mime: str) -> str:
        digest = sha256(data)
        target = self.path(digest)
        if not target.exists() or sha256(target.read_bytes()) != digest:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
            try:
                with os.fdopen(handle, "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temp, target)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
        self.db.insert("artifacts", {"hash": digest, "size": len(data), "mime": mime, "created_at": now()}, ignore=True)
        return digest

    def get(self, digest: str) -> bytes:
        data = self.path(digest).read_bytes()
        if sha256(data) != digest:
            raise OSError(f"Artifact {digest[:12]} is corrupt")
        return data

    def text(self, digest: str) -> str:
        return self.get(digest).decode("utf-8")

    def verify_all(self) -> list[str]:
        bad = []
        for row in self.db.all("SELECT hash FROM artifacts"):
            try:
                self.get(row["hash"])
            except OSError:
                bad.append(row["hash"])
        return bad

    def collect_garbage(self) -> int:
        """Delete only artifacts that no source version references."""
        orphans = self.db.all(
            "SELECT hash FROM artifacts a WHERE NOT EXISTS (SELECT 1 FROM source_versions v "
            "WHERE v.raw_hash=a.hash OR v.text_hash=a.hash)")
        for row in orphans:
            self.db.run("DELETE FROM artifacts WHERE hash=?", (row["hash"],))
            self.path(row["hash"]).unlink(missing_ok=True)
        return len(orphans)
