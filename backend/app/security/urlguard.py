"""SSRF defence: only public http(s) destinations, and connect to the exact address that was vetted."""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import SplitResult, parse_qsl, urlencode, urlsplit, urlunsplit

ALLOWED_PORTS = {80, 443, 8080, 8443}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".intranet", ".test", ".onion")
TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid",
                   "mc_cid", "mc_eid", "igshid"}
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeURL(ValueError):
    pass


@dataclass(frozen=True)
class SafeTarget:
    url: str
    host: str
    port: int
    ip: str

    @property
    def pinned_url(self) -> str:
        """Same request addressed to the vetted IP; pair with the Host header and SNI."""
        parts = urlsplit(self.url)
        netloc = f"[{self.ip}]" if ":" in self.ip else self.ip
        if parts.port:
            netloc += f":{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))

    @property
    def host_header(self) -> str:
        parts = urlsplit(self.url)
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{parts.port}" if parts.port else host


def is_public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        embedded = address.ipv4_mapped or address.sixtofour
        if address.teredo:
            embedded = address.teredo[1]
        if address in NAT64:
            embedded = ipaddress.ip_address(int(address) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_address(str(embedded))
    return address.is_global and not (address.is_multicast or address.is_reserved or address.is_unspecified)


def resolve(host: str, port: int) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def check_url(url: str, resolver: Callable[[str, int], list[str]] = resolve) -> SafeTarget:
    if len(url) > 4096 or any(c in url for c in "\r\n\t \\"):
        raise UnsafeURL("URL is too long or contains forbidden characters")
    try:
        parts: SplitResult = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeURL(f"Malformed URL: {exc}") from exc
    if parts.scheme not in {"http", "https"}:
        raise UnsafeURL(f"Scheme '{parts.scheme}' is not allowed")
    if parts.username is not None or parts.password is not None:
        raise UnsafeURL("Credentials in URLs are not allowed")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURL("URL has no host")
    if port not in ALLOWED_PORTS:
        raise UnsafeURL(f"Port {port} is not allowed")
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if not literal and (host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host):
        raise UnsafeURL(f"Host '{host}' is not a public name")
    try:
        addresses = [host] if literal else resolver(host, port)
    except (OSError, UnicodeError) as exc:
        raise UnsafeURL(f"Could not resolve '{host}'") from exc
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise UnsafeURL(f"'{host}' resolves to a non-public address")
    v4 = [a for a in addresses if ":" not in a]
    return SafeTarget(url=url, host=host, port=port, ip=(v4 or addresses)[0])


def canonical_url(url: str) -> str:
    """Lower-case scheme/host, drop fragment and known tracking parameters only."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").rstrip(".").lower()
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    if port and not (parts.scheme.lower() == "http" and port == 80 or parts.scheme.lower() == "https" and port == 443):
        host += f":{port}"
    query = parts.query
    pairs = parse_qsl(query, keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if k.lower() not in TRACKING_PARAMS]
    if len(kept) != len(pairs):
        query = urlencode(kept)
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", query, ""))
