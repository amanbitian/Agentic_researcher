"""Regression tests for model routing, thinking budgets, reservations and the use of feedback."""
import json

import pytest
from pydantic import BaseModel

from app.db.database import now
from app.inference.gateway import Envelope
from app.orchestration.budgets import Budget, BudgetExhausted
from app.ingest.parsers import parse_text
from app.ingest.store import save_document


class Anything(BaseModel):
    """Accepts whatever the fixture model answers."""


def test_only_the_roles_given_a_budget_think(svc, hooks):
    svc.settings.inference.thinking_budgets = {"conflict": 500}
    for role in ("conflict", "verify"):
        svc.gateway.complete(Envelope(role=role, max_output_tokens=100), "s", "u", Anything)
    sent = [json.loads(r.content) for r in hooks.requests if r.url.path.endswith("/chat/completions")][-2:]
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": True} and sent[0]["max_tokens"] == 600
    assert sent[1]["chat_template_kwargs"] == {"enable_thinking": False} and sent[1]["max_tokens"] == 100


def test_a_refused_output_reservation_does_not_keep_the_input_one(svc, start):
    run = start()
    budget = Budget(svc.db, run["id"], {"llm_input_tokens": 1000, "llm_output_tokens": 10}, synthesis=True)
    with pytest.raises(BudgetExhausted):
        budget.reserve_all([("llm_input_tokens", 100), ("llm_output_tokens", 100)])
    assert budget.used("llm_input_tokens") == 0


def test_a_statement_a_reviewer_rejected_is_not_accepted_again(svc, start, drive):
    run = start()
    drive()
    claim = svc.db.one("SELECT * FROM claims WHERE run_id=? AND status='supported' LIMIT 1", (run["id"],))
    assert not svc.ledger.rejected_by_reviewer(claim["proposition"])
    svc.ledger.review(claim["id"], "unsupported", "the figure is from a different model", "me")
    assert "different model" in svc.ledger.rejected_by_reviewer(claim["proposition"])


def test_a_poorly_rated_source_ranks_lower(svc):
    for name in ("one", "two"):
        save_document(svc.db, svc.artifacts, parsed=parse_text(f"Aurora quantization accuracy {name}.".encode()),
                      raw=None, mime="text/plain", namespace="public", url=f"https://docs.aurora.example/{name}")
    search = lambda: svc.retriever.search("Aurora quantization accuracy", namespaces=["public"])["results"]
    first = search()[0]["source_id"]
    svc.db.insert("feedback", {"target_type": "source", "target_id": first, "label": "wrong", "rating": 1,
                               "reason": "", "created_at": now()})
    assert search()[0]["source_id"] != first


def test_human_reviews_become_benchmark_cases(svc, start, drive):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("export_reviews", Path(__file__).parents[2] / "scripts" / "export_reviews.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    run = start()
    drive()
    claim = svc.db.one("SELECT * FROM claims WHERE run_id=? AND status='supported' LIMIT 1", (run["id"],))
    svc.ledger.review(claim["id"], "unsupported", "wrong model", "me")
    cases = module.export(svc)["cases"]
    assert [(c["id"], c["supported"]) for c in cases] == [(claim["id"], False)]
