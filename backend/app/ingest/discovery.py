"""Checks on a fetched page before it is trusted as the document it claims to be, and the primary sources
it points to."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from app.security.urlguard import canonical_url

BODY_HEADINGS = re.compile(r"(?im)^\W{0,6}(?:\d+(?:\.\d+)*\.?\s+)?(introduction|methods?|methodology|"
                           r"materials and methods|results|discussion|evaluation|experiments?|conclusions?|"
                           r"references|related work)\b")
PAYWALL = re.compile(r"(access through your (institution|organization)|subscribe to (continue|read)|purchase (this )?"
                     r"(article|pdf)|sign in to read|get full access|buy this article)", re.I)
PRIMARY_HOSTS = ("doi.org", "arxiv.org", "github.com", "openreview.net", "aclanthology.org", "nih.gov",
                 "europepmc.org", "nature.com", "science.org", "acm.org", "ieee.org", "huggingface.co")
NOT_EVIDENCE = re.compile(r"(/search|/login|/signin|/signup|/share|/privacy|/terms|/tag/|/category/|/author/|"
                          r"\.(png|jpe?g|gif|svg|css|js|zip|exe)$|[?&](utm_|ref=|share=))", re.I)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[list[str]] = []
        self._href = ""
        self._text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("nav", "header", "footer", "aside"):
            self._skip += 1
        elif tag == "a" and not self._skip:
            self._href, self._text = dict(attrs).get("href") or "", []

    def handle_endtag(self, tag):
        if tag in ("nav", "header", "footer", "aside"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href:
            self.links.append([self._href, " ".join("".join(self._text).split())[:160]])
            self._href = ""

    def handle_data(self, data):
        if self._href:
            self._text.append(data)


def extract_links(body: bytes) -> list[list[str]]:
    """[href, anchor text] outside navigation. The readable text is kept separately, so quotes are unchanged."""
    parser = _Links()
    try:
        parser.feed(body[:3_000_000].decode("utf-8", "replace"))
    except Exception:  # a malformed page yields the links read so far
        pass
    return parser.links[:600]


def classify(url: str) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    path = urlsplit(url).path
    if host in ("doi.org", "dx.doi.org"):
        return "doi"
    if host.endswith("arxiv.org"):
        return "paper"
    if host == "github.com" and path.count("/") >= 2:
        return "repository"
    if host.startswith(("docs.", "developer.", "developers.", "support.")) or "/docs/" in path:
        return "official documentation"
    if host == "huggingface.co":
        return "model card"
    if any(host == h or host.endswith("." + h) for h in PRIMARY_HOSTS) or path.lower().endswith(".pdf"):
        return "paper"
    return "other"


def primary_links(links: list[list[str]], base: str) -> list[tuple[str, str, str]]:
    """(absolute url, anchor, kind) for outgoing links that look like a source behind this page."""
    own = (urlsplit(base).hostname or "").removeprefix("www.")
    out: dict[str, tuple[str, str, str]] = {}
    for href, anchor in links:
        url = urljoin(base, href)
        if not url.startswith(("http://", "https://")) or NOT_EVIDENCE.search(url):
            continue
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        kind = classify(url)
        if kind == "other" or (host == own and kind != "official documentation"):
            continue
        if kind == "repository" and urlsplit(url).path.count("/") > 4:
            continue
        out.setdefault(canonical_url(url), (url, anchor, kind))
    order = {"doi": 0, "paper": 1, "official documentation": 2, "repository": 3, "model card": 4}
    return sorted(out.values(), key=lambda item: order[item[2]])


def access_level(url: str, text: str, source_type: str, mime: str) -> str:
    """'full' only when what was read looks like the whole document."""
    if "pdf" in mime:
        return "full"
    if re.search(r"arxiv\.org/abs/", url):
        return "abstract_only"
    if PAYWALL.search(text) and len(text) < 8000:
        return "abstract_only" if re.search(r"(?i)\babstract\b", text[:4000]) else "partial"
    headings = {m.group(1).lower() for m in BODY_HEADINGS.finditer(text)}
    if source_type == "paper" and len(text) < 15_000 and len(headings) < 2:
        return "abstract_only"
    return "full"


def title_mismatch(expected: str, parsed_title: str, text: str, source_type: str) -> str:
    """Why this page is not the document the search result described, or ''."""
    words = set(re.findall(r"[a-z0-9]{4,}", expected.lower()))
    if len(words) < 4:
        return ""
    seen = set(re.findall(r"[a-z0-9]{4,}", f"{parsed_title} {text[:6000]}".lower()))
    needed = 0.5 if source_type == "paper" else 0.2  # web titles often carry site names and slogans
    return "" if len(words & seen) / len(words) >= needed else "the page does not match the expected title"
