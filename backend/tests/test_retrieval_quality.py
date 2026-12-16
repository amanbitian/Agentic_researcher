"""Regression tests for retrieval: semantic triage, source trust and index rebuilding."""
import json

from app.config.settings import RetrievalSettings
from app.orchestration.stages import model_rates_passages
from app.ingest.parsers import parse_text
from app.ingest.store import save_document


def add(svc, url, text, **extra):
    return save_document(svc.db, svc.artifacts, parsed=parse_text(text.encode()), raw=None, mime="text/plain",
                         namespace="public", url=url, **extra)


def test_a_reliable_source_outranks_a_forum_post_saying_the_same(svc):
    add(svc, "https://www.reddit.com/r/x/post", "Aurora quantization accuracy was measured in this forum post.")
    add(svc, "https://docs.aurora.example/quantization", "Aurora quantization accuracy was measured in the docs.")
    found = svc.retriever.search("Aurora quantization accuracy", namespaces=["public"], use_cache=False)["results"]
    assert "docs.aurora" in found[0]["url"] and found[0]["scores"]["source_quality"] > 0.8


def test_retracted_work_is_not_retrieved(svc):
    add(svc, "https://journal.example/a", "Aurora quantization accuracy retracted finding.", retraction="retracted")
    assert not svc.retriever.search("Aurora quantization", namespaces=["public"], use_cache=False)["results"]


def test_a_new_embedding_model_requeues_old_passages(svc):
    add(svc, "https://docs.aurora.example/q", "Aurora quantization accuracy.")
    svc.db.run("DELETE FROM index_outbox")
    svc.settings.retrieval.embedding_model = "another-local-model"
    assert svc.retriever.reindex_missing() == 1 and svc.retriever.reindex_missing() == 0


def test_a_result_rated_irrelevant_is_downloaded_last(svc, start, drive, hooks):
    from app import fixtures

    def reject_blog(request):
        if request.headers.get("x-dgpu-task-label") != "triage":
            return None
        user = json.loads(request.content)["messages"][1]["content"]
        ratings = fixtures.fake_model("triage", user)["ratings"]
        for rating, block in zip(ratings, user.split("<evidence")[1:]):
            rating["score"] = 0 if "Blog summary" in block else 2
        return fixtures.completion(json.dumps({"ratings": ratings}), user)

    hooks.intercept = reject_blog
    run = start()
    drive()
    order = [(r["priority"], r["payload"]) for r in svc.db.all(
        "SELECT priority,payload FROM tasks WHERE run_id=? AND kind='fetch' AND round=0", (run["id"],))]
    blog = [p for p, payload in order if "blog.example" in payload]
    assert blog and blog[0] == max(p for p, _ in order)


def test_the_rating_reorders_but_never_drops():
    from app.orchestration.stages import blended_order

    assert blended_order(3, {0: 0, 1: 3, 2: 2}) == [1, 2, 0]
    assert blended_order(2, {}) == [0, 1]


def test_a_switched_off_reranker_does_not_turn_off_the_model_rating():
    assert model_rates_passages(RetrievalSettings(reranker_model="some/model", rerank=False))
    assert not model_rates_passages(RetrievalSettings(reranker_model="some/model", rerank=True))
    assert model_rates_passages(RetrievalSettings())
    assert not model_rates_passages(RetrievalSettings(llm_rerank=False))
