"""Optional local models. Loaded only from files already on disk (never downloaded here).
When absent, retrieval degrades to lexical-only and says so."""
from __future__ import annotations

import threading
from typing import Any, Sequence

from app.config.settings import RetrievalSettings
from app.observability.events import log


class LocalModels:
    def __init__(self, settings: RetrievalSettings):
        self.settings = settings
        self._lock = threading.Lock()
        self._cache: dict[str, Any] = {}
        self.errors: dict[str, str] = {}

    def _load(self, kind: str, name: str):
        if not name:
            self.errors[kind] = "not configured"
            return None
        with self._lock:
            if kind not in self._cache:
                try:
                    from sentence_transformers import CrossEncoder, SentenceTransformer

                    kwargs = {"device": self.settings.device, "local_files_only": True}
                    self._cache[kind] = (SentenceTransformer(name, **kwargs) if kind == "embedding"
                                         else CrossEncoder(name, **kwargs))
                    self.errors.pop(kind, None)
                except Exception as exc:  # missing package, missing files, unsupported device
                    log.warning("local %s model unavailable: %s", kind, type(exc).__name__)
                    self.errors[kind] = f"{type(exc).__name__}: {str(exc)[:200]}"
                    self._cache[kind] = None
            return self._cache[kind]

    def embed(self, texts: Sequence[str]):
        model = self._load("embedding", self.settings.embedding_model)
        if model is None:
            return None
        return model.encode(list(texts), batch_size=16, normalize_embeddings=True, show_progress_bar=False)

    def rerank(self, query: str, texts: Sequence[str]) -> list[float] | None:
        model = self._load("reranker", self.settings.reranker_model) if self.settings.rerank else None
        if model is None:
            return None
        return [float(s) for s in model.predict([(query, t) for t in texts], batch_size=16, show_progress_bar=False)]

    def nli(self, premise: str, hypothesis: str) -> dict[str, float] | None:
        model = self._load("nli", self.settings.nli_model)
        if model is None:
            return None
        import numpy as np

        logits = np.asarray(model.predict([(premise, hypothesis)], show_progress_bar=False))[0]
        probs = np.exp(logits - logits.max())
        probs /= probs.sum()
        labels = {int(k): str(v).lower() for k, v in model.config.id2label.items()}
        out = {"support": 0.0, "contradiction": 0.0, "neutral": 0.0}
        for index, value in enumerate(probs):
            label = labels.get(index, "")
            key = ("support" if label.startswith("entail") else
                   "contradiction" if label.startswith("contra") else "neutral")
            out[key] = float(value)
        return out

    def status(self) -> dict[str, Any]:
        out = {}
        for kind, name in (("embedding", self.settings.embedding_model), ("reranker", self.settings.reranker_model),
                           ("nli", self.settings.nli_model)):
            loaded = self._cache.get(kind) is not None
            out[kind] = {"model": name or None, "loaded": loaded,
                         "state": "loaded" if loaded else "not configured" if not name else
                         "unavailable" if kind in self.errors else "not loaded yet",
                         "error": self.errors.get(kind) if name else None}
        return out
