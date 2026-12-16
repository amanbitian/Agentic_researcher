"""Embed every passage that has no vector for the configured embedding model: `python scripts/build_index.py`.

Research and imports do this as they go; run it once after adding or changing the model so the first run does not
wait for the whole library. Safe to stop and start again.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config.settings import load_settings  # noqa: E402
from app.services import Services  # noqa: E402


def main() -> int:
    svc = Services(load_settings())
    try:
        if not svc.settings.retrieval.embedding_model:
            print("No embedding model is configured (retrieval.embedding_model).")
            return 1
        svc.retriever.reindex_missing()
        total, started = svc.db.scalar("SELECT COUNT(*) FROM index_outbox"), time.perf_counter()
        while svc.retriever.process_outbox(200):
            left = svc.db.scalar("SELECT COUNT(*) FROM index_outbox")
            print(f"{total - left}/{total} after {time.perf_counter() - started:.0f} s", flush=True)
            if not left:
                break
        if "embedding" in svc.models.errors:
            print("Embedding failed:", svc.models.errors["embedding"])
            return 1
        print(f"Index up to date: {svc.db.scalar('SELECT COUNT(*) FROM embeddings')} vectors.")
        return 0
    finally:
        svc.db.close()


if __name__ == "__main__":
    sys.exit(main())
