"""Wires configuration to components; reloads when settings are saved through the API."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config.settings import Settings, load_env_file, load_settings
from app.db.database import Database, dumps, now
from app.evidence.ledger import Ledger
from app.inference.gateway import InferenceGateway
from app.ingest.artifacts import ArtifactStore
from app.ingest.fetcher import Fetcher
from app.providers.adapters import build_adapters
from app.providers.base import ProviderHub
from app.retrieval.models import LocalModels
from app.retrieval.service import Retriever


class Services:
    def __init__(self, settings: Settings | None = None, *, transport=None, resolver=None,
                 config_path: Path | None = None):
        self._config_path = config_path
        self._explicit = settings
        base = settings or load_settings(config_path)
        load_env_file(base.data_path / "secrets.env")
        self.db = Database(base.data_path / "agentic.sqlite3")
        self.artifacts = ArtifactStore(base.data_path / "artifacts", self.db)
        self.ledger = Ledger(self.db)
        if base.fixture_mode and transport is None:
            from app import fixtures

            transport, resolver = fixtures.transport(), fixtures.resolver
        self._transport, self._resolver = transport, resolver
        self.settings_version = -1
        self.refresh()

    def latest_overrides(self) -> tuple[int, dict[str, Any]]:
        row = self.db.one("SELECT id,overrides FROM settings_versions ORDER BY id DESC LIMIT 1")
        return (row["id"], json.loads(row["overrides"])) if row else (0, {})

    def refresh(self) -> None:
        version, overrides = self.latest_overrides()
        if version == self.settings_version:
            return
        if self._explicit is not None:
            from app.config.settings import deep_merge

            settings = Settings.model_validate(deep_merge(self._explicit.model_dump(), overrides))
            settings.validate_policy()
        else:
            settings = load_settings(self._config_path, overrides)
        self.settings, self.settings_version = settings, version
        kwargs = {"resolver": self._resolver} if self._resolver else {}
        self.fetcher = Fetcher(settings.fetch, transport=self._transport, **kwargs)
        self.hub = ProviderHub(settings, self.db, transport=self._transport)
        self.adapters = build_adapters(self.hub)
        previous = getattr(self, "gateway", None)
        self.gateway = InferenceGateway(settings, self.db, transport=self._transport)
        if previous:
            self.gateway.loaded_by_us = previous.loaded_by_us
        self.models = LocalModels(settings.retrieval)
        self.retriever = Retriever(settings, self.db, self.models)

    def save_overrides(self, overrides: dict[str, Any], note: str = "") -> int:
        """Validate the merged result before persisting; raises ValueError when unsafe."""
        from app.config.settings import deep_merge

        _, current = self.latest_overrides()
        merged = deep_merge(current, overrides)
        base = self._explicit or load_settings(self._config_path)
        Settings.model_validate(deep_merge(base.model_dump(), merged)).validate_policy()
        version = self.db.insert("settings_versions", {"created_at": now(), "overrides": dumps(merged), "note": note})
        self.db.insert("audit_log", {"ts": now(), "actor": "operator", "action": "settings_saved",
                                     "detail": dumps(sorted(overrides))})
        self.refresh()
        return version
