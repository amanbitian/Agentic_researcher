"""First-time setup: `python scripts/bootstrap.py` (virtualenv, pinned dependencies, web UI build).

    --download-models   ALSO download the BGE-M3 embedding and reranker weights (several GB) and
                        install sentence-transformers. Never done unless you pass this flag.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ("BAAI/bge-m3", "BAAI/bge-reranker-v2-m3")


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
        subprocess.check_call([str(python), "-m", "pip", "install", "sentence-transformers"])
        code = "import sys; from huggingface_hub import snapshot_download; [print(snapshot_download(m)) for m in sys.argv[1:]]"
        subprocess.check_call([str(python), "-c", code, *MODELS])
        print(f"Set retrieval.embedding_model = \"{MODELS[0]}\" and reranker_model = \"{MODELS[1]}\" in Settings.")
    subprocess.check_call([str(python), str(ROOT / "scripts" / "doctor.py")])


if __name__ == "__main__":
    main()
