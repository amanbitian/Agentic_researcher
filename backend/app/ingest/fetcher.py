"""Safe acquisition: vetted-IP connections, re-checked redirects, size/ratio/type limits,
robots.txt and per-domain pacing. Never sends credentials or cookies."""
from __future__ import annotations

import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import httpx

from app.config.settings import FetchSettings
from app.security.urlguard import SafeTarget, UnsafeURL, check_url, resolve

ALLOWED_TYPES = ("text/", "application/pdf", "application/xhtml+xml", "application/json", "application/xml",
                 "application/atom+xml", "application/rss+xml")
MAX_RATIO = 120  # decompressed / wire bytes


class FetchError(Exception):
    def __init__(self, message: str, *, kind: str = "error", retryable: bool = False, retry_after: float = 0):
        super().__init__(message)
        self.kind, self.retryable, self.retry_after = kind, retryable, retry_after


class Cancelled(Exception):
    pass


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


class Fetcher:
    def __init__(self, settings: FetchSettings, *, transport: httpx.BaseTransport | None = None,
                 resolver: Callable[[str, int], list[str]] = resolve):
        self.settings = settings
        self.transport = transport
        self.resolver = resolver
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}
        self._robots: dict[str, robotparser.RobotFileParser] = {}
        self._ssl = ssl.create_default_context()

    def _pace(self, host: str, cancelled: Callable[[], bool]) -> None:
        with self._lock:
            slot = max(time.monotonic(), self._next_slot.get(host, 0))
            self._next_slot[host] = slot + self.settings.per_domain_interval_seconds
        while (wait := slot - time.monotonic()) > 0:
            if cancelled():
                raise Cancelled()
            time.sleep(min(wait, 0.2))

    def _request(self, target: SafeTarget, limit: int, cancelled: Callable[[], bool]) -> tuple[int, dict, bytes]:
        headers = {"Host": target.host_header, "User-Agent": self.settings.user_agent,
                   "Accept": "text/html,application/pdf,text/plain;q=0.9,application/xhtml+xml,application/json;q=0.5",
                   "Accept-Encoding": "gzip, deflate"}
        deadline = time.monotonic() + self.settings.timeout_seconds
        # A fresh client per request: no cookie jar, no pooled connection shared across host names.
        with httpx.Client(transport=self.transport, verify=self._ssl, trust_env=False,
                          timeout=self.settings.timeout_seconds, follow_redirects=False) as client:
            with client.stream("GET", target.pinned_url, headers=headers,
                               extensions={"sni_hostname": target.host}) as response:
                out = dict((k.lower(), v) for k, v in response.headers.items())
                if response.status_code != 200:
                    return response.status_code, out, b""
                declared = out.get("content-length", "")
                if declared.isdigit() and int(declared) > limit:
                    raise FetchError("Declared size exceeds the limit", kind="too_large")
                body = bytearray()
                for chunk in response.iter_bytes(65536):
                    if cancelled():
                        raise Cancelled()
                    body += chunk
                    if len(body) > limit:
                        raise FetchError("Body exceeds the size limit", kind="too_large")
                    wire = response.num_bytes_downloaded
                    if len(body) > 2_000_000 and wire and len(body) / wire > MAX_RATIO:
                        raise FetchError("Suspicious decompression ratio", kind="decompression")
                    if time.monotonic() > deadline:
                        raise FetchError("Download exceeded the time limit", kind="timeout", retryable=True)
                return 200, out, bytes(body)

    def _allowed_by_robots(self, url: str, cancelled: Callable[[], bool]) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        parser = self._robots.get(origin)
        if parser is None:
            parser = robotparser.RobotFileParser()
            try:
                result = self.fetch(origin + "/robots.txt", robots=False, max_bytes=500_000, cancelled=cancelled)
                parser.parse(result.body.decode("utf-8", "replace").splitlines())
            except FetchError as exc:
                # 4xx (no robots file) allows; an unreachable or failing server disallows.
                parser.parse([] if exc.kind in {"http_4xx", "denied"} else ["User-agent: *", "Disallow: /"])
            self._robots[origin] = parser
        return parser.can_fetch(self.settings.user_agent.split("/")[0], url)

    def fetch(self, url: str, *, robots: bool = True, max_bytes: int | None = None,
              cancelled: Callable[[], bool] = lambda: False) -> FetchResult:
        limit = max_bytes or self.settings.max_bytes
        current = url
        for _ in range(self.settings.max_redirects + 1):
            try:
                target = check_url(current, self.resolver)
            except UnsafeURL as exc:
                raise FetchError(str(exc), kind="blocked") from exc
            if robots and self.settings.respect_robots and not self._allowed_by_robots(current, cancelled):
                raise FetchError("Disallowed by robots.txt", kind="robots")
            self._pace(target.host, cancelled)
            try:
                status, headers, body = self._request(target, limit, cancelled)
            except httpx.TimeoutException as exc:
                raise FetchError("Timed out", kind="timeout", retryable=True) from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"Network error: {type(exc).__name__}", kind="network", retryable=True) from exc
            if status in {301, 302, 303, 307, 308} and headers.get("location"):
                current = urljoin(current, headers["location"])
                continue
            if status != 200:
                retry_after = headers.get("retry-after", "")
                kind = ("denied" if status in {401, 402, 403, 451} else
                        "rate_limited" if status == 429 else f"http_{status // 100}xx")
                raise FetchError(f"HTTP {status}", kind=kind, retryable=status == 429 or status >= 500,
                                 retry_after=float(retry_after) if retry_after.isdigit() else 0)
            content_type = headers.get("content-type", "").split(";")[0].strip().lower()
            if not content_type:
                content_type = "application/pdf" if body.startswith(b"%PDF") else "text/plain"
            if not content_type.startswith(ALLOWED_TYPES):
                raise FetchError(f"Unsupported content type {content_type}", kind="type")
            return FetchResult(url, current, status, content_type, body, headers)
        raise FetchError("Too many redirects", kind="redirects")
