"""Consistent backup: `python scripts/backup.py DEST`.

Copies the database with SQLite's online backup (safe while running), the source artifacts and
exports, and writes a SHA-256 manifest. The access token and secrets.env are deliberately left out.
The backup contains private research content: keep it somewhere only you can read.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def digest(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def backup(data: Path, destination: Path) -> Path:
    if not (data / "agentic.sqlite3").is_file():
        raise SystemExit(f"no database in {data}")
    target = destination / dt.datetime.now(dt.UTC).strftime("agentic-%Y%m%dT%H%M%SZ")
    target.mkdir(parents=True, exist_ok=False)
    source, copy = sqlite3.connect(data / "agentic.sqlite3"), sqlite3.connect(target / "agentic.sqlite3")
    with copy:
        source.backup(copy)
    source.close()
    copy.close()
    for folder in ("artifacts", "exports"):
        if (data / folder).is_dir():
            shutil.copytree(data / folder, target / folder, ignore=shutil.ignore_patterns(".tmp-*"))
    files = {p.relative_to(target).as_posix(): digest(p) for p in sorted(target.rglob("*")) if p.is_file()}
    (target / "manifest.json").write_text(json.dumps({"format": 1, "files": files}, indent=1), encoding="utf-8")
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    from app.config.settings import load_settings

    print(backup(load_settings().data_path, Path(sys.argv[1])))
