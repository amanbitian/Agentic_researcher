"""Health check: `python scripts/doctor.py`. Makes no research request and loads no model
(it does create the data directory and database if they do not exist yet)."""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

failed = False


def report(level: str, name: str, detail: str = "") -> None:
    global failed
    failed = failed or level == "FAIL"
    print(f"  {level:4}  {name}" + (f": {detail}" if detail else ""))


def main() -> int:
    report("OK" if sys.version_info >= (3, 11) else "FAIL", "Python", sys.version.split()[0])
    try:
        sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(x, content='', contentless_delete=1)")
        report("OK", "SQLite FTS5", sqlite3.sqlite_version)
    except sqlite3.Error as exc:
        report("FAIL", "SQLite FTS5 (3.43 or newer needed)", str(exc))
    try:
        from app.config.settings import load_settings
        from app.services import Services
    except ImportError as exc:
        report("FAIL", "dependencies", f"{exc}; install requirements.lock")
        return 1
    try:
        settings = load_settings()
        settings.validate_policy()
        report("OK", "configuration", f"bind {settings.host}:{settings.port}, data {settings.data_dir}")
    except ValueError as exc:
        report("FAIL", "configuration", str(exc))
        return 1
    report("OK" if (ROOT / "frontend" / "dist" / "index.html").is_file() else "WARN", "web UI build",
           "present" if (ROOT / "frontend" / "dist" / "index.html").is_file() else "run `npm ci && npm run build` in frontend/")

    svc = Services(settings)
    free = shutil.disk_usage(settings.data_path).free / 1e9
    report("OK" if free > 2 else "WARN", "disk space", f"{free:.1f} GB free")
    bad = svc.artifacts.verify_all()
    report("FAIL" if bad else "OK", "artifact integrity", f"{len(bad)} corrupt" if bad else "all hashes match")

    capabilities = svc.gateway.capabilities(refresh=True)
    if capabilities["reachable"]:
        for tier, info in svc.gateway.aliases().items():
            report("OK" if info["available"] else "WARN", f"Studio {tier} role",
                   f"{info['alias']} ({info['source']})" if info["available"] else info["reason"])
    else:
        report("WARN", "Dual GPU Studio", f"not reachable at {settings.inference.base_url}; research pauses at planning until it is")
    for name, adapter in svc.adapters.items():
        if adapter.config.enabled:
            reason = adapter.disabled_reason()
            report("WARN" if reason else "OK", f"provider {name}", reason or "enabled (not contacted by doctor)")

    status = svc.retriever.status()
    report("WARN" if status["degraded"] else "OK", "retrieval", status["mode"] + (f" ({status['degraded_reason']})" if status["degraded"] else ""))
    runtime = shutil.which(settings.experiments.runtime)
    if not runtime:
        report("WARN", "experiment sandbox", f"{settings.experiments.runtime} not found; execution stays disabled")
    else:
        alive = subprocess.run([runtime, "info"], capture_output=True, timeout=30).returncode == 0
        report("OK" if alive else "WARN", "experiment sandbox", "engine running" if alive else "engine not running")
    report("OK" if shutil.which("tesseract") else "WARN", "OCR", "tesseract found (not used yet)" if shutil.which("tesseract")
           else "not installed; scanned PDFs are rejected")
    svc.db.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
