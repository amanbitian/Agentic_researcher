"""Search adapter contract, free-only policy, atomic quota reservation and circuit breaker."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config.settings import LOOPBACK_HOSTS, ProviderSettings, Settings
from app.db.database import Database, now

# self_hosted: no fee by construction; public_free: documented no-charge access;
# free_tier: metered account that the operator must confirm cannot be billed; paid: never.
BILLING_CLASSES = {"self_hosted", "public_free", "free_tier", "paid"}


class ProviderError(Exception):
    def __init__(self, provider: str, message: str, *, retryable: bool = False, retry_after: float = 0,
                 kind: str = "error", reset_at: str = ""):
        super().__init__(f"{provider}: {message}")
        self.provider, self.retryable, self.retry_after, self.kind, self.reset_at = (
            provider, retryable, retry_after, kind, reset_at)


@dataclass
class Record:
    provider: str
    query: str
    rank: int
    url: str = ""
    doi: str = ""
    arxiv_id: str = ""
    title: str = ""
    snippet: str = ""
    abstract: str = ""  # retrievable metadata text; labelled abstract_only if it is all we get
    published: str = ""
    authors: list[str] = field(default_factory=list)
    source_type: str = "web"
    pdf_url: str = ""
    retraction: str = ""
    license: str = ""
    newer_doi: str = ""  # a later published version of this work
    observed_at: str = field(default_factory=now)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Adapter:
    name = ""
    billing = "public_free"
    credential_required = False
    host_suffixes: tuple[str, ...] = ()  # where the configured credential may be sent
    intents: tuple[str, ...] = ()  # empty = all query intents
    purpose = ""
    paged = False  # search() accepts page=

    def __init__(self, config: ProviderSettings, hub: "ProviderHub"):
        self.config = config
        self.hub = hub

    @property
    def key(self) -> str:
        return os.environ.get(self.config.api_key_env, "") if self.config.api_key_env else ""

    def disabled_reason(self) -> str:
        if not self.config.enabled:
            return "disabled in settings"
        if self.billing == "paid":
            return "paid services are never allowed"
        if self.billing == "free_tier" and not self.config.free_confirmed:
            return "needs free_confirmed: confirm the credential has no paid balance or overage"
        if self.credential_required and not self.key:
            return f"set {self.config.api_key_env}"
        host = urlsplit(self.config.base_url).hostname or ""
        if self.billing == "self_hosted":
            if host not in LOOPBACK_HOSTS:
                return "self-hosted search must be on a loopback address"
        else:
            if not self.config.base_url.startswith("https://"):
                return "public providers require https"
            # A rewritten base URL must not redirect a credential or query to another host.
            if not any(host == s or host.endswith("." + s) for s in self.host_suffixes):
                return f"base_url host '{host}' is not the provider's documented host"
        return ""

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return self.hub.request(self, method, url, **kwargs)

    def search(self, query: str, limit: int) -> list[Record]:
        raise NotImplementedError


class ProviderHub:
    def __init__(self, settings: Settings, db: Database, *, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.db = db
        self.transport = transport
        self._pace_lock = threading.Lock()

    def reserve(self, adapter: Adapter) -> None:
        """Atomically charge one request against today's local cap before it is sent."""
        if self.settings.local_only:
            raise ProviderError(adapter.name, "local-only mode blocks outbound requests", kind="policy")
        reason = adapter.disabled_reason()
        if reason:
            raise ProviderError(adapter.name, reason, kind="policy")
        today = datetime.now(timezone.utc).date()
        reset = datetime.combine(today + timedelta(days=1), datetime.min.time(), timezone.utc).isoformat()
        with self.db.tx():
            self.db.run("INSERT OR IGNORE INTO provider_state (provider,window) VALUES (?,?)", (adapter.name, str(today)))
            state = self.db.one("SELECT * FROM provider_state WHERE provider=?", (adapter.name,))
            if state["window"] != str(today):
                self.db.run("UPDATE provider_state SET window=?,used=0,reset_at=? WHERE provider=?",
                            (str(today), reset, adapter.name))
                state["used"] = 0
            if state["open_until"] > time.time():
                raise ProviderError(adapter.name, "temporarily paused after errors or rate limiting", kind="circuit",
                                    retryable=True, retry_after=state["open_until"] - time.time())
            if state["used"] >= adapter.config.daily_cap:
                raise ProviderError(adapter.name, "local daily cap exhausted", kind="quota", reset_at=reset)
            slot = max(time.time(), state["last_request"] + adapter.config.min_interval_seconds)
            self.db.run("UPDATE provider_state SET used=used+1,last_request=?,reset_at=? WHERE provider=?",
                        (slot, reset, adapter.name))
        if (wait := slot - time.time()) > 0:
            time.sleep(min(wait, 30))

    def request(self, adapter: Adapter, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.reserve(adapter)
        headers = {"User-Agent": self.settings.fetch.user_agent, **kwargs.pop("headers", {})}
        try:
            with httpx.Client(transport=self.transport, timeout=25, trust_env=False, follow_redirects=False) as client:
                response = client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            self._failure(adapter.name, type(exc).__name__, 0)
            raise ProviderError(adapter.name, f"unreachable ({type(exc).__name__})", retryable=True,
                                kind="network") from exc
        if response.status_code == 429:
            header = response.headers.get("retry-after", "")
            delay = float(header) if header.isdigit() else 60.0
            self._failure(adapter.name, "HTTP 429", delay)
            raise ProviderError(adapter.name, "rate limited", retryable=True, retry_after=delay, kind="rate_limited")
        if response.status_code >= 400:
            self._failure(adapter.name, f"HTTP {response.status_code}", 0)
            raise ProviderError(adapter.name, f"HTTP {response.status_code}",
                                retryable=response.status_code >= 500, kind="http")
        self.db.run("UPDATE provider_state SET failures=0,open_until=0,last_error=NULL,last_ok_at=? WHERE provider=?",
                    (now(), adapter.name))
        if len(response.content) > 8_000_000:
            raise ProviderError(adapter.name, "response too large", kind="too_large")
        return response

    def _failure(self, name: str, error: str, delay: float) -> None:
        with self.db.tx():
            state = self.db.one("SELECT failures FROM provider_state WHERE provider=?", (name,)) or {"failures": 0}
            failures = state["failures"] + 1
            if not delay and failures >= 3:
                delay = min(60 * 2 ** (failures - 3), 900)
            self.db.run("UPDATE provider_state SET failures=?,last_error=?,open_until=MAX(open_until,?) WHERE provider=?",
                        (failures, error[:200], time.time() + delay if delay else 0, name))
