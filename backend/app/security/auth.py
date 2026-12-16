"""Access control: Host/Origin allow-lists (DNS rebinding, CSRF), rate limit, and a bearer token in LAN mode."""
from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.config.settings import LOOPBACK_HOSTS, Settings


def token_required(settings: Settings) -> bool:
    """Only when other machines can reach the app. On this machine alone the API is open."""
    return settings.allow_lan or settings.host not in LOOPBACK_HOSTS


def load_token(data_dir: Path) -> str:
    env = os.environ.get("AR_AUTH_TOKEN", "")
    if len(env) >= 24:
        return env
    path = data_dir / "auth_token"
    if not path.is_file():
        data_dir.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(handle, secrets.token_urlsafe(32).encode())
            os.close(handle)
        except FileExistsError:
            pass
    return path.read_text(encoding="utf-8").strip()


def token_matches(header: str, token: str) -> bool:
    return header.startswith("Bearer ") and hmac.compare_digest(header[7:].encode(), token.encode())


def host_allowed(host_header: str, settings: Settings) -> bool:
    if settings.allow_lan:
        return bool(host_header)  # LAN mode relies on the token; the operator opted in explicitly
    name = urlsplit("//" + host_header).hostname or ""
    return name in LOOPBACK_HOSTS or name == "testserver"


def origin_allowed(origin: str, host_header: str, settings: Settings) -> bool:
    if not origin:
        return True
    parts = urlsplit(origin)
    if parts.netloc == host_header:
        return True
    return parts.hostname in LOOPBACK_HOSTS and parts.port in (settings.port, 5173)


class RateLimiter:
    def __init__(self, rate: float = 40, burst: int = 200):
        self.rate, self.burst = rate, burst
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self.lock:
            tokens, seen = self.buckets.get(key, (self.burst, time.monotonic()))
            now = time.monotonic()
            tokens = min(self.burst, tokens + (now - seen) * self.rate)
            self.buckets[key] = (tokens - 1 if tokens >= 1 else tokens, now)
            return tokens >= 1
