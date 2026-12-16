"""Regression tests for search, fetching and document handling."""
import json

import httpx
import pytest
from conftest import make_settings, run_row

from app import fixtures
from app.ingest.discovery import access_level, primary_links, title_mismatch
from app.ingest.parsers import parse_html
from app.providers.base import ProviderError
from app.providers.routing import route
from app.services import Services


class Named:
    def __init__(self, name):
        self.name = name


def test_specialised_indexes_are_only_asked_questions_they_can_answer():
    every = [Named(n) for n in ("searxng", "arxiv", "europepmc", "github", "huggingface")]
    names = lambda query, intent="overview": {a.name for a in route(every, query, intent)}
    assert names("how to wire a flight controller") == {"searxng"}
    assert names("quantization accuracy benchmark") == {"searxng", "arxiv", "huggingface"}
    assert "europepmc" in names("sleep therapy clinical trial")
    assert [a.name for a in route(every[1:2], "how to wire a board", "overview")] == ["arxiv"]  # never empty


def test_outgoing_links_are_kept_and_the_primary_ones_identified():
    body = (b"<html><body><nav><a href='https://github.com/nav/item'>nav</a></nav><article><p>" + b"word " * 80
            + b"<a href='https://doi.org/10.1234/abc'>the study</a> <a href='/about'>about us</a>"
            b"<a href='https://docs.vendor.example/guide'>docs</a></p></article></body></html>")
    found = primary_links(parse_html(body).links, "https://blog.example/post")
    assert [(u, k) for u, _, k in found] == [("https://doi.org/10.1234/abc", "doi"),
                                              ("https://docs.vendor.example/guide", "official documentation")]


def test_an_abstract_page_is_not_a_full_document():
    abstract = "Title\n\nAbstract\nWe measured accuracy under quantization and report one number."
    assert access_level("https://arxiv.org/abs/2401.00001", abstract, "paper", "text/html") == "abstract_only"
    assert access_level("https://publisher.example/x", abstract, "paper", "text/html") == "abstract_only"
    full = "Introduction\n" + "text " * 100 + "\nMethods\n" + "text " * 100 + "\nResults\n" + "text " * 100
    assert access_level("https://publisher.example/x", full, "paper", "text/html") == "full"


def test_a_page_that_is_not_the_expected_document_is_refused():
    assert title_mismatch("Quantization effects on long context reasoning", "Page not found",
                          "Sorry, nothing is here.", "paper")
    assert not title_mismatch("Quantization effects on long context reasoning", "",
                              "Quantization effects on long context reasoning. Abstract ...", "paper")


def test_a_query_every_provider_failed_is_not_marked_done(svc, start, drive, hooks):
    def broken(request):
        if request.url.port == 8888:
            return httpx.Response(503)
        if request.headers.get("host", "").split(":")[0] in ("export.arxiv.org", "api.openalex.org",
                                                             "api.crossref.org", "api.github.com", "huggingface.co"):
            return httpx.Response(503)
        return None

    hooks.intercept = broken
    run = start()
    drive()
    states = {r["status"] for r in svc.db.all("SELECT status FROM queries WHERE run_id=?", (run["id"],))}
    assert states == {"failed"}
    assert run_row(svc, run["id"])["status"] != "completed"


def test_a_download_that_failed_recoverably_is_tried_again(svc, start, drive, hooks):
    seen = {}

    def flaky(request):
        url = str(request.url)
        host = request.headers.get("host", "").split(":")[0]
        if request.url.path != "/robots.txt" and ".example." in host:
            seen[url] = seen.get(url, 0) + 1
            if seen[url] == 1:
                return httpx.Response(503)
        return None

    hooks.intercept = flaky
    run = start()
    drive()
    assert seen and svc.db.scalar("SELECT COUNT(*) FROM run_sources WHERE run_id=?", (run["id"],))
    assert max(seen.values()) >= 2


def test_a_search_whose_engines_all_refused_is_a_failure(tmp_path):
    def answer(results):
        return lambda request: httpx.Response(200, json={
            "results": results, "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["google", "too many requests"]]})

    for results, expected in (([], None), ([{"url": "https://example.com/a", "title": "A"}], 1)):
        service = Services(make_settings(tmp_path / str(len(results))), transport=httpx.MockTransport(answer(results)),
                           resolver=fixtures.resolver)
        try:
            adapter = service.adapters["searxng"]
            if expected is None:
                with pytest.raises(ProviderError, match="no search engine answered: duckduckgo"):
                    adapter.search("anything", 5)
            else:
                assert len(adapter.search("anything", 5)) == expected
        finally:
            service.db.close()


def test_an_empty_search_answer_is_not_saved(svc):
    from types import SimpleNamespace

    from app.orchestration.stages import _provider_search
    from app.providers.base import Record

    answers = [[], [Record("searxng", "q", 1, url="https://example.com/a")]]
    adapter = SimpleNamespace(name="searxng", config=SimpleNamespace(base_url="x"),
                              search=lambda query, limit: answers.pop(0))
    ctx = SimpleNamespace(db=svc.db, cancelled=lambda: False)
    assert _provider_search(ctx, adapter, "claude project")[1]["count"] == 0
    assert _provider_search(ctx, adapter, "claude project")[1] == {"status": "ok", "count": 1}
    assert _provider_search(ctx, adapter, "claude project")[1]["status"] == "cached"


def test_what_the_question_finds_is_read_first(svc, start):
    from app.db.database import now
    from app.orchestration import coordinator

    run = run_row(svc, start()["id"])
    found = (("primary", "https://example.org/paper", 3), ("question", "https://example.org/report", 2))
    coordinator.add_queries(svc, run, [{"text": f"claude project {i}", "intent": i} for i, _, _ in found], 0, 5)
    for intent, url, rating in found:
        query = svc.db.one("SELECT id FROM queries WHERE run_id=? AND intent=?", (run["id"], intent))
        svc.db.insert("search_results", {
            "query_id": query["id"], "run_id": run["id"], "provider": "searxng", "rank": 1, "url": url,
            "title": "claude project", "snippet": "claude project", "record": "{}", "observed_at": now(),
            "candidate_key": url, "relevance": rating})
    coordinator._start_fetch(svc, run, coordinator.run_limits(run))
    tasks = svc.db.all("SELECT payload FROM tasks WHERE run_id=? AND kind='fetch' ORDER BY priority", (run["id"],))
    # Read first even though the other result is rated higher.
    assert [json.loads(t["payload"])["candidate_key"] for t in tasks] == [
        "https://example.org/report", "https://example.org/paper"]
