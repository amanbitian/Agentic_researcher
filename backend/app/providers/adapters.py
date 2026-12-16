"""Typed adapters. Provider output is untrusted data; fields are coerced and length-capped."""
from __future__ import annotations

import html
import re
from typing import Any

from defusedxml import ElementTree

from app.providers.base import Adapter, ProviderError, ProviderHub, Record
from app.retrieval.service import terms


def clean(value: Any, limit: int = 1000) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(value or "")))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def plain_doi(value: str) -> str:
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", (value or "").strip(), flags=re.I).lower()


def guarded(fn):
    """A changed or hostile response shape becomes a ProviderError, not a crash."""

    def wrapper(self: Adapter, query: str, limit: int, **kwargs) -> list[Record]:
        try:
            return fn(self, query, limit, **kwargs)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(self.name, f"unexpected response ({type(exc).__name__})", kind="format") from exc

    return wrapper


class SearXNG(Adapter):
    name, billing, purpose = "searxng", "self_hosted", "General web discovery (your own instance)"
    paged = True

    @guarded
    def search(self, query: str, limit: int, *, page: int = 1) -> list[Record]:
        data = self.request("GET", self.config.base_url.rstrip("/") + "/search",
                            params={"q": query, "format": "json", **({"pageno": page} if page > 1 else {})}).json()
        # An empty answer while engines refuse is a failed search, not a search that found nothing.
        blocked = data.get("unresponsive_engines") or []
        if not data["results"] and blocked:
            raise ProviderError(self.name, "no search engine answered: " + ", ".join(
                f"{clean(entry[0], 40)} ({clean(entry[-1], 60)})" for entry in blocked[:5]), kind="blocked")
        return [Record(self.name, query, (page - 1) * limit + i + 1, url=r.get("url", ""), title=clean(r.get("title")),
                       snippet=clean(r.get("content")), published=clean(r.get("publishedDate"), 40))
                for i, r in enumerate(data["results"][:limit])]


class Arxiv(Adapter):
    name, purpose, host_suffixes = "arxiv", "Scientific paper metadata", ("arxiv.org",)

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        words = terms(query)[:3]  # every word must match, so keep only the leading subject words
        xml = self.request("GET", self.config.base_url, params={
            "search_query": " AND ".join(f"all:{w}" for w in words), "start": 0, "max_results": limit,
            "sortBy": "relevance"}).content
        ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
        out = []
        for i, entry in enumerate(ElementTree.fromstring(xml).findall("a:entry", ns)):
            url = clean(entry.findtext("a:id", "", ns)).replace("http://", "https://")
            match = re.search(r"abs/([^v]+)(v\d+)?$", url)
            out.append(Record(self.name, query, i + 1, url=url, arxiv_id=match.group(1) if match else "",
                              doi=plain_doi(entry.findtext("x:doi", "", ns)),
                              title=clean(entry.findtext("a:title", "", ns)),
                              abstract=clean(entry.findtext("a:summary", "", ns), 6000),
                              published=clean(entry.findtext("a:published", "", ns), 10), source_type="paper",
                              pdf_url=url.replace("/abs/", "/pdf/"),
                              authors=[clean(a.findtext("a:name", "", ns), 100) for a in entry.findall("a:author", ns)][:20]))
        return out


class OpenAlex(Adapter):
    name, purpose, host_suffixes = "openalex", "Works and citations", ("openalex.org",)
    paged = True

    @guarded
    def search(self, query: str, limit: int, *, page: int = 1) -> list[Record]:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        data = self.request("GET", self.config.base_url + "/works", headers=headers,
                            params={"search": query, "per_page": min(limit, 50),
                                    **({"page": page} if page > 1 else {})}).json()
        out = []
        for i, work in enumerate(data["results"]):
            index = work.get("abstract_inverted_index") or {}
            positions = sorted((p, w) for w, ps in index.items() for p in ps)
            location = work.get("best_oa_location") or work.get("primary_location") or {}
            doi = plain_doi(work.get("doi") or "")
            out.append(Record(self.name, query, i + 1, url=location.get("landing_page_url") or work.get("id", ""),
                              doi=doi, title=clean(work.get("display_name")), source_type="paper",
                              abstract=clean(" ".join(w for _, w in positions), 6000),
                              published=clean(work.get("publication_date"), 10),
                              pdf_url=location.get("pdf_url") or "", license=clean(location.get("license"), 40),
                              retraction="retracted" if work.get("is_retracted") else ""))
        return out


class Crossref(Adapter):
    name, purpose, host_suffixes = "crossref", "DOI and bibliographic checks", ("crossref.org",)

    def _params(self, params: dict[str, Any]) -> dict[str, Any]:
        email = self.hub.settings.fetch.contact_email
        return {**params, "mailto": email} if email else params

    def _record(self, item: dict[str, Any], query: str, rank: int) -> Record:
        date = ((item.get("published") or item.get("issued") or {}).get("date-parts") or [[None]])[0]
        updates = " ".join(u.get("type", "") for u in item.get("updated-by", []) or [])
        retraction = "retracted" if "retract" in updates else "corrected" if "correct" in updates else ""
        return Record(self.name, query, rank, url=item.get("URL", ""), doi=plain_doi(item.get("DOI", "")),
                      title=clean((item.get("title") or [""])[0]), abstract=clean(item.get("abstract"), 6000),
                      published="-".join(f"{p:02d}" for p in date if p), source_type="paper", retraction=retraction,
                      newer_doi=plain_doi(next((r.get("id", "") for r in (item.get("relation") or {}).get(
                          "is-preprint-of", []) if r.get("id-type") == "doi"), "")),
                      authors=[clean(f"{a.get('given', '')} {a.get('family', '')}", 100)
                               for a in item.get("author", [])][:20])

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        data = self.request("GET", self.config.base_url + "/works",
                            params=self._params({"query.bibliographic": query, "rows": min(limit, 20)})).json()
        return [self._record(item, query, i + 1) for i, item in enumerate(data["message"]["items"])]

    def lookup(self, doi: str) -> Record | None:
        if not re.match(r"^10\.\d{4,9}/[^\s?#]+$", doi):
            return None
        try:
            data = self.request("GET", f"{self.config.base_url}/works/{doi}", params=self._params({})).json()
            return self._record(data["message"], doi, 1)
        except ProviderError as exc:
            if exc.kind == "http":
                return None
            raise


class GitHub(Adapter):
    name, purpose, host_suffixes = "github", "Public repositories", ("api.github.com",)
    intents = ("documentation", "primary", "exact")

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        headers = {"Accept": "application/vnd.github+json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        data = self.request("GET", self.config.base_url + "/search/repositories", headers=headers,
                            params={"q": " ".join(terms(query)[:4]), "per_page": min(limit, 30)}).json()
        return [Record(self.name, query, i + 1, url=r["html_url"], title=clean(r.get("full_name")),
                       snippet=clean(r.get("description")), published=clean(r.get("updated_at"), 10),
                       source_type="repository") for i, r in enumerate(data["items"])]


class HuggingFace(Adapter):
    name, purpose, host_suffixes = "huggingface", "Model and dataset cards", ("huggingface.co",)
    intents = ("exact", "documentation")

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        data = self.request("GET", self.config.base_url + "/api/models", headers=headers,
                            params={"search": " ".join(terms(query)[:2]), "limit": min(limit, 20)}).json()
        return [Record(self.name, query, i + 1, url=f"https://huggingface.co/{m['id']}", title=clean(m["id"]),
                       snippet=clean(", ".join(m.get("tags", [])[:12])), source_type="model_card")
                for i, m in enumerate(data)]


class SemanticScholar(Adapter):
    name, purpose, host_suffixes = "semantic_scholar", "Related works", ("semanticscholar.org",)

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        headers = {"x-api-key": self.key} if self.key else {}
        data = self.request("GET", self.config.base_url + "/paper/search", headers=headers, params={
            "query": query, "limit": min(limit, 20),
            "fields": "title,abstract,url,externalIds,publicationDate,openAccessPdf"}).json()
        return [Record(self.name, query, i + 1, url=p.get("url", ""), title=clean(p.get("title")),
                       abstract=clean(p.get("abstract"), 6000), source_type="paper",
                       doi=plain_doi((p.get("externalIds") or {}).get("DOI", "")),
                       arxiv_id=(p.get("externalIds") or {}).get("ArXiv", ""),
                       pdf_url=(p.get("openAccessPdf") or {}).get("url", ""),
                       published=clean(p.get("publicationDate"), 10)) for i, p in enumerate(data.get("data", []))]


class EuropePMC(Adapter):
    name, purpose, host_suffixes = "europepmc", "Biomedical literature", ("ebi.ac.uk",)

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        data = self.request("GET", self.config.base_url + "/search",
                            params={"query": query, "format": "json", "resultType": "core",
                                    "pageSize": min(limit, 25)}).json()
        return [Record(self.name, query, i + 1, doi=plain_doi(r.get("doi", "")), title=clean(r.get("title")),
                       url=f"https://europepmc.org/article/{r.get('source')}/{r.get('id')}",
                       abstract=clean(r.get("abstractText"), 6000), source_type="paper",
                       published=clean(r.get("firstPublicationDate"), 10))
                for i, r in enumerate(data["resultList"]["result"])]


class Unpaywall(Adapter):
    """Lookup only: finds a legitimate open-access copy for a DOI."""

    name, purpose, host_suffixes = "unpaywall", "Open-access locations", ("unpaywall.org",)
    credential_required = True  # the API asks for a contact email

    def search(self, query: str, limit: int) -> list[Record]:
        return []

    def open_access_url(self, doi: str) -> str:
        if not re.match(r"^10\.\d{4,9}/[^\s?#]+$", doi):
            return ""
        data = self.request("GET", f"{self.config.base_url}/{doi}", params={"email": self.key}).json()
        best = data.get("best_oa_location") or {}
        return best.get("url_for_pdf") or best.get("url") or ""


class Tavily(Adapter):
    name, billing, purpose, host_suffixes = "tavily", "free_tier", "Supplemental web discovery", ("tavily.com",)
    credential_required = True

    def assert_free_plan(self) -> None:
        """Fail closed: usable only while the account reports no pay-as-you-go allowance."""
        data = self.request("GET", self.config.base_url + "/usage",
                            headers={"Authorization": f"Bearer {self.key}"}).json()
        account = data.get("account") or {}
        if (account.get("paygo_limit") not in (0, None) or account.get("paygo_usage") not in (0, None)
                or str(account.get("current_plan", "")).lower() not in {"researcher", "free"}):
            raise ProviderError(self.name, "account is not verifiably on the free plan without pay-as-you-go",
                                kind="policy")

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        self.assert_free_plan()
        data = self.request("POST", self.config.base_url + "/search",
                            headers={"Authorization": f"Bearer {self.key}"},
                            json={"query": query, "search_depth": "basic", "max_results": min(limit, 10)}).json()
        return [Record(self.name, query, i + 1, url=r["url"], title=clean(r.get("title")),
                       snippet=clean(r.get("content"))) for i, r in enumerate(data["results"])]


class RSS(Adapter):
    """Feeds listed in base_url (space separated); entries matching the query terms."""

    name, purpose = "rss", "Watchlist feeds"

    def disabled_reason(self) -> str:
        return "" if self.config.enabled and self.config.base_url else "add feed URLs and enable"

    @guarded
    def search(self, query: str, limit: int) -> list[Record]:
        from app.ingest.fetcher import Fetcher

        fetcher = Fetcher(self.hub.settings.fetch, transport=self.hub.transport)
        terms = {t for t in re.findall(r"\w{4,}", query.lower())}
        out: list[Record] = []
        for feed in self.config.base_url.split()[:20]:
            self.hub.reserve(self)
            root = ElementTree.fromstring(fetcher.fetch(feed).body)
            for node in [n for n in root.iter() if n.tag.rsplit("}", 1)[-1] in {"item", "entry"}]:
                fields = {c.tag.rsplit("}", 1)[-1]: (c.text or c.get("href") or "") for c in node}
                blob = f"{fields.get('title', '')} {fields.get('description', fields.get('summary', ''))}".lower()
                if terms and sum(t in blob for t in terms) < min(2, len(terms)):
                    continue
                out.append(Record(self.name, query, len(out) + 1, url=fields.get("link", "").strip(),
                                  title=clean(fields.get("title")),
                                  snippet=clean(fields.get("description") or fields.get("summary")),
                                  published=clean(fields.get("pubDate") or fields.get("updated"), 40)))
        return out[:limit]


ADAPTERS: tuple[type[Adapter], ...] = (SearXNG, Arxiv, OpenAlex, Crossref, GitHub, HuggingFace, SemanticScholar,
                                       EuropePMC, Unpaywall, Tavily, RSS)


def build_adapters(hub: ProviderHub) -> dict[str, Adapter]:
    from app.config.settings import ProviderSettings

    return {cls.name: cls(hub.settings.providers.get(cls.name, ProviderSettings()), hub) for cls in ADAPTERS}
