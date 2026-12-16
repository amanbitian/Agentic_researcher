"""First-time setup: `python scripts/bootstrap.py` (virtualenv, pinned dependencies, web UI build).

    --download-models   ALSO install sentence-transformers and download the embedding, reranker and NLI
                        weights (about 5.5 GB in all). Never done unless you pass this flag.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.exists():
        venv.create(env, with_pip=True)
    subprocess.check_call([str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.lock")])
    npm = shutil.which("npm")
    if npm:
        subprocess.check_call([npm, "ci"], cwd=ROOT / "frontend")
        subprocess.check_call([npm, "run", "build"], cwd=ROOT / "frontend")
    else:
        print("Node.js/npm not found: the API will run, but the web UI is not built.")
    for name, example in (("agentic.toml", "agentic.example.toml"),):
        if not (ROOT / name).exists():
            shutil.copy(ROOT / example, ROOT / name)
    if "--download-models" in sys.argv:
        subprocess.check_call([str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements-models.txt")])
        subprocess.check_call([str(python), str(ROOT / "scripts" / "download_models.py")])
    subprocess.check_call([str(python), str(ROOT / "scripts" / "doctor.py")])


if __name__ == "__main__":
    main()
