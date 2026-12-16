"""How much a source can be relied on, from what kind of thing it is. A coarse, transparent ordering,
not a judgement of whether a particular page is right."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

OFFICIAL = ("docs.", "documentation.", "developer.", "developers.", "support.")
SCHOLARLY = ("arxiv.org", "doi.org", "nature.com", "science.org", "acm.org", "ieee.org", "springer.com",
             "sciencedirect.com", "nih.gov", "europepmc.org", "openreview.net", "aclanthology.org", "medrxiv.org")
SOCIAL = ("reddit.com", "x.com", "twitter.com", "facebook.com", "quora.com", "medium.com", "substack.com",
          "news.ycombinator.com", "stackexchange.com", "stackoverflow.com", "youtube.com", "linkedin.com")
SHOP = re.compile(r"(amazon\.|flipkart\.|ebay\.|aliexpress\.|/product[s]?/|/shop/|/dp/|/item/)", re.I)
NEWS = ("reuters.com", "apnews.com", "bbc.", "nytimes.com", "theverge.com", "arstechnica.com", "techcrunch.com",
        "the-decoder.com", "mashable.com", "wired.com", "theregister.com", "indiatimes.com", "zdnet.com")


def _host_is(host: str, names: tuple[str, ...]) -> bool:
    return any(host == n or host.endswith("." + n) or (n.endswith(".") and n in host) for n in names)


def quality(source_type: str, url: str, *, access_level: str = "full", retraction: str = "") -> tuple[float, str]:
    """(score from 0 to 1, label)."""
    if retraction == "retracted":
        return 0.0, "retracted"
    host = (urlsplit(url or "").hostname or "").removeprefix("www.")
    if SHOP.search(url or ""):
        score, label = 0.25, "shop listing"
    elif _host_is(host, SOCIAL) or "forum" in host:
        score, label = 0.2, "forum or social post"
    elif source_type == "paper" or _host_is(host, SCHOLARLY):
        score, label = 0.85, "research paper"
    elif host.startswith(OFFICIAL) or host.endswith((".gov", ".edu")) or ".gov." in host or ".ac." in host:
        score, label = 0.9, "official or institutional"
    elif source_type in ("repository", "model_card"):
        score, label = 0.7, "project page"
    elif _host_is(host, NEWS):
        score, label = 0.55, "news"
    else:
        score, label = 0.45, "web page"
    if access_level != "full":
        score *= 0.7
    return round(score, 3), label
