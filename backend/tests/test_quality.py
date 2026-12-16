"""Regression tests for the research-quality defects. Each states the failure it prevents."""
import json

import pytest
from conftest import run_row

from app.evidence.checks import needs_unit_conversion, numeric_problems
from app.evidence.ledger import Ledger
from app.evidence.meaning import definitions, meaning_problems, same_statement
from app.evidence.quality import quality

HR_DOC = "The scheme distinguishes verifiable fabrication (VF) from honest refusal (HR). Claude Opus 4.6 was audited."


def problems(claim, quote, document=""):
    return meaning_problems(claim, quote, quote, f"{document} {quote}")


@pytest.mark.parametrize("claim,quote,document", [
    ("The model needs 5 GB of memory.", "The model needs 5 MB of memory.", ""),
    ("12% of sessions failed.", "12 sessions failed.", ""),
    ("Model A uses 10 GB and model B uses 20 GB.", "Model A uses 20 GB and model B uses 10 GB.", ""),
    ("Accuracy increased by 5% after quantization.", "Accuracy decreased by 5% after quantization.", ""),
    ("Claude Opus 4.6 has a 91.4% hallucination rate (HR).", "The model's HR rate of 91.4% is consistent.", HR_DOC),
    ("Claude Opus 4.6 refuses more often.", "Claude Opus 4.5 refuses more often.", ""),
])
def test_a_claim_that_changes_the_meaning_of_its_source_is_rejected(claim, quote, document):
    assert problems(claim, quote, document)


@pytest.mark.parametrize("claim,quote", [
    ("Model A uses 20 GB and model B uses 10 GB.", "Model A uses 20 GB and model B uses 10 GB."),
    ("The file is 1.5 GB.", "The file is 1500 MB."),
    ("A reranker raised recall at five from 0.61 to 0.74.", "Adding a reranker raised recall at five from 0.61 to 0.74."),
    ("Claude Opus 4.6 had a 62.5% hallucination rate among value-bearing responses.",
     "Claude Opus 4.6 showed the 62.5% hallucination rate among value-bearing responses."),
])
def test_faithful_claims_pass_the_meaning_checks(claim, quote):
    assert not problems(claim, quote, HR_DOC)


def test_the_document_defines_its_own_abbreviations():
    assert definitions(HR_DOC) == {"VF": "verifiable fabrication", "HR": "honest refusal"}


def test_opposing_or_different_statements_are_never_merged():
    base = "Q4 quantization of the Aurora model reduces benchmark accuracy on long context reasoning tasks for users"
    assert same_statement(base, base + " overall")
    assert not same_statement(base, base.replace("reduces", "does not reduce"))
    assert not same_statement(base, base.replace("reduces", "increases"))
    assert not same_statement(base, base.replace("Q4", "Q8"))


def test_numbers_still_have_to_appear():
    assert numeric_problems("It uses 7 GB.", "It uses memory.")


def test_one_weak_source_does_not_settle_a_critical_claim():
    assert Ledger.decide(["supports"], False, weak_only=True)[0] == "partially_supported"
    assert quality("web", "https://www.reddit.com/r/x")[0] < 0.3 < quality("paper", "https://arxiv.org/abs/1")[0]


def test_an_objective_is_not_covered_while_a_requirement_has_no_evidence(svc, start, drive):
    run = start()
    drive()
    objective = svc.db.one("SELECT * FROM objectives WHERE run_id=? ORDER BY ord LIMIT 1", (run["id"],))
    svc.db.run("UPDATE objectives SET requirements=? WHERE id=?",
               (json.dumps(["a measured figure", "a figure from a second model size"]), objective["id"]))
    covered = next(o for o in svc.ledger.coverage(run["id"], "quick") if o["id"] == objective["id"])
    assert covered["status"] != "covered" and covered["coverage"]["unmet"] == ["a figure from a second model size"]


def test_critical_claims_are_judged_by_two_models(svc, start, drive, hooks):
    run = start()
    drive()
    models = [r["model"] for r in svc.db.all(
        "SELECT v.model FROM verifications v JOIN claims c ON c.id=v.claim_id WHERE c.run_id=? AND c.importance=3 "
        "AND v.method='llm'", (run["id"],))]
    assert models and all("fixture-fast" in m and "fixture-reason" in m for m in models)
    assert run_row(svc, run["id"])["status"] == "completed"


def test_a_second_opinion_that_disagrees_downgrades_the_claim(svc, start, drive, hooks):
    import httpx

    def dissent(request):
        if request.headers.get("x-dgpu-task-label") != "verify":
            return None
        payload = json.loads(request.content)
        if payload["model"] != "fixture-fast" or "Requirement 1:" not in payload["messages"][1]["content"]:
            return None
        user = payload["messages"][1]["content"]
        from app import fixtures

        verdicts = [{**v, "verdict": "neutral", "reason": "does not follow"}
                    for v in fixtures.fake_model("verify", user)["verdicts"]]
        return fixtures.completion(json.dumps({"verdicts": verdicts}), user)

    hooks.intercept = dissent
    run = start()
    drive()
    statuses = {r["status"] for r in svc.db.all("SELECT status FROM claims WHERE run_id=? AND importance=3", (run["id"],))}
    assert statuses and "supported" not in statuses


def test_a_disconfirming_query_is_not_a_duplicate_of_the_plain_one():
    from app.orchestration.coordinator import is_duplicate_query

    existing = [("Claude sabotaging user projects evidence", "primary")]
    assert not is_duplicate_query("Claude sabotaging user projects evidence criticism", existing, "counter")
    assert is_duplicate_query("evidence Claude sabotaging user projects", existing, "counter")


def test_a_question_about_the_users_own_things_is_recognised():
    from app.orchestration.intent import personal_subject

    assert personal_subject("Is Claude sabotaging my project?") == "project"
    assert not personal_subject("How does Q4 quantization affect accuracy?")


def test_a_plan_that_drops_what_the_goal_names_is_reported():
    from app.inference.contracts import Plan
    from app.orchestration.intent import drift_problems

    plan = Plan(objectives=[{"question": "What is the general history of software testing?",
                             "queries": [{"text": "software testing history"}]}])
    found = drift_problems("How does the Aurora model handle Q4 quantization?", plan)
    assert any("Aurora" in p for p in found) and any("shares nothing" in p for p in found)


def test_a_report_missing_a_section_or_a_requirement_is_not_complete():
    from app.orchestration.stages import report_status

    coverage = [{"id": "o1", "importance": 2, "status": "covered", "coverage": {"unmet": []}},
                {"id": "o2", "importance": 1, "status": "covered", "coverage": {"unmet": []}}]
    section = lambda i: {"objective_id": i, "paragraphs": [{}], "audit": {"removed": []}}
    done = dict(disputed=0, stop_reason="coverage_met")
    assert report_status(coverage, [section("o1"), section("o2")], **done)[0] == "complete_under_rubric"
    assert report_status(coverage, [section("o1")], **done)[0] == "partial"
    coverage[1]["coverage"]["unmet"] = ["a figure"]
    assert report_status(coverage, [section("o1"), section("o2")], **done)[0] == "partial"


def test_the_plan_is_audited_and_requirements_are_stored(svc, start, drive):
    run = start()
    drive()
    events = [r["type"] for r in svc.db.all("SELECT type FROM events WHERE run_id=?", (run["id"],))]
    assert "plan_audited" in events
    assert svc.db.scalar("SELECT COUNT(*) FROM objectives WHERE run_id=? AND requirements IS NOT NULL", (run["id"],))


def test_a_relevant_claim_that_meets_no_requirement_is_still_used(svc, start, drive, hooks):
    from app import fixtures

    def none_met(request):
        if request.headers.get("x-dgpu-task-label") != "verify":
            return None
        user = json.loads(request.content)["messages"][1]["content"]
        verdicts = [{**v, "answers": [], "relevant": True} for v in fixtures.fake_model("verify", user)["verdicts"]]
        return fixtures.completion(json.dumps({"verdicts": verdicts}), user)

    hooks.intercept = none_met
    run = start()
    drive()
    answers = {r["answers"] for r in svc.db.all("SELECT answers FROM claims WHERE run_id=? AND status='supported'", (run["id"],))}
    assert answers == {"[0]"}
    from app.synthesis import writer

    assert writer.ranked_findings(svc, run["id"], 10)


def test_the_classifier_is_skipped_only_where_units_must_be_converted():
    assert needs_unit_conversion("The checkpoint is 1.5 GB.", "The checkpoint is 1500 MB.")
    assert not needs_unit_conversion("The checkpoint is 1500 MB.", "The checkpoint is 1500 MB.")
    assert not needs_unit_conversion("The checkpoint is 9 GB.", "The checkpoint is 1500 MB.")
