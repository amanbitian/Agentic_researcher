"""Regression tests for retrieval: semantic triage, source trust and index rebuilding."""
import json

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


def test_results_rated_irrelevant_are_not_downloaded(svc, start, drive, hooks):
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
    urls = [r["url"] for r in svc.db.all(
        "SELECT s.url FROM run_sources r JOIN source_versions v ON v.id=r.source_version_id "
        "JOIN sources s ON s.id=v.source_id WHERE r.run_id=?", (run["id"],))]
    assert urls and not any("blog.example" in u for u in urls)
