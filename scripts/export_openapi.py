"""Write docs/openapi.json from the application: `python scripts/export_openapi.py`."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import Services  # noqa: E402

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    svc = Services(Settings(data_dir=folder))
    spec = create_app(svc, token="export-only").openapi()
    svc.db.close()
(ROOT / "docs" / "openapi.json").write_text(json.dumps(spec, indent=1, sort_keys=True), encoding="utf-8")
print(len(spec["paths"]), "paths written")
