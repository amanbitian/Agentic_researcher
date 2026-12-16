"""Optional local models. Loaded only from files already on disk (never downloaded here).
When absent, retrieval degrades to lexical-only and says so."""
from __future__ import annotations

import os
import re
import threading
from typing import Any, Sequence

from app.config.settings import RetrievalSettings
from app.observability.events import log


def short_name(model: str) -> str:
    """`org/name` for a Hugging Face cache folder, so settings and health do not show a long path."""
    found = re.search(r"models--([^/\\]+?)--([^/\\]+)", model)
    return f"{found.group(1)}/{found.group(2)}" if found else model


class LocalModels:
    def __init__(self, settings: RetrievalSettings):
        self.settings = settings
        self._lock = threading.Lock()
        self._running = threading.Lock()  # one inference at a time: tokenizers are not safe to share
        self._cache: dict[str, Any] = {}
        self.errors: dict[str, str] = {}

    def _load(self, kind: str, name: str):
        if not name:
            self.errors[kind] = "not configured"
            return None
        with self._lock:
            if kind not in self._cache:
                # Nothing is fetched or reported while the app runs; the files must already be on disk.
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
                try:
                    from sentence_transformers import CrossEncoder, SentenceTransformer

                    kwargs = {"device": self.settings.device, "local_files_only": True}
                    if kind != "nli" and self.settings.device == "cpu":
                        import torch

                        # On CPUs with native bfloat16 this is about twice as fast and ranks the same.
                        if getattr(torch.cpu, "_is_avx512_bf16_supported", lambda: False)():
                            kwargs["model_kwargs"] = {"dtype": torch.bfloat16}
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
        with self._running:
            return model.encode(list(texts), batch_size=16, normalize_embeddings=True, show_progress_bar=False)

    def rerank(self, query: str, texts: Sequence[str]) -> list[float] | None:
        model = self._load("reranker", self.settings.reranker_model) if self.settings.rerank else None
        if model is None:
            return None
        import torch

        with self._running:  # scores between 0 and 1, so they can be weighted by source quality
            return [float(s) for s in model.predict([(query, t) for t in texts], batch_size=16, show_progress_bar=False,
                                                    activation_fn=torch.nn.Sigmoid())]

    def nli(self, premise: str, hypothesis: str) -> dict[str, float] | None:
        model = self._load("nli", self.settings.nli_model)
        if model is None:
            return None
        import numpy as np
        import torch

        with self._running:
            logits = np.asarray(model.predict([(premise, hypothesis)], show_progress_bar=False,
                                              activation_fn=torch.nn.Identity()))[0]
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
            out[kind] = {"model": short_name(name) or None, "loaded": loaded,
                         "state": "loaded" if loaded else "not configured" if not name else
                         "unavailable" if kind in self.errors else "not loaded yet",
                         "error": self.errors.get(kind) if name else None}
        return out
