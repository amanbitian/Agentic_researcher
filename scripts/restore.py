"""Restore a backup: `python scripts/restore.py BACKUP_DIR [--replace]`. Stop the app first.

Every file is checked against the manifest before anything is written. With --replace an existing
data directory is renamed aside, never deleted.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from backup import digest  # noqa: E402


def restore(source: Path, data: Path, replace: bool = False) -> Path | None:
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        path = (source / name).resolve()
        if not path.is_relative_to(source.resolve()) or not path.is_file() or digest(path) != expected:
            raise SystemExit(f"backup is damaged or altered: {name}")
    check = sqlite3.connect(f"file:{(source / 'agentic.sqlite3').resolve().as_posix()}?mode=ro", uri=True)
    healthy = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    check.close()
    if not healthy:
        raise SystemExit("database in the backup fails its integrity check")
    aside = None
    if (data / "agentic.sqlite3").exists():
        if not replace:
            raise SystemExit(f"{data} already holds a database; pass --replace to move it aside")
        aside = data.with_name(f"{data.name}.before-restore-{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}")
        data.rename(aside)
    data.mkdir(parents=True, exist_ok=True)
    for name in manifest["files"]:
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, data / name)
    return aside


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--replace"]
    if len(args) != 1:
        raise SystemExit(__doc__)
    from app.config.settings import load_settings

    moved = restore(Path(args[0]), load_settings().data_path, "--replace" in sys.argv)
    print("restored" + (f"; previous data is in {moved}" if moved else ""))
