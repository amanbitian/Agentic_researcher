"""Run the API and worker from anywhere: `python scripts/serve.py [--fixture] [--no-worker]`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.__main__ import main  # noqa: E402

main()
