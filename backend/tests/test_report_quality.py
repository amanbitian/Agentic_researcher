"""Regression tests for what a published report is allowed to say."""
import json

from conftest import run_row

from app import fixtures
from app.orchestration import coordinator
from app.synthesis import exports, report, writer


def claim(number, proposition, quote):
    return {"id": f"c{number}", "proposition": proposition, "qualifiers": "", "objective_id": "o",
            "evidence": [{"quote": quote, "title": "Source", "url": "https://docs.example/x"}]}


def test_a_sentence_with_a_figure_the_evidence_does_not_have_is_removed_from_any_paragraph(svc):
    by_id = {"c1": claim(1, "Q4 used 62 percent less memory.", "Q4 used 62 percent less memory.")}
    paragraph = {"text": "Q4 used 62 percent less memory. You should expect a 90 percent speedup.",
                 "claim_ids": ["c1"], "kind": "recommendation"}
    from app.inference.gateway import Envelope

    kept, reasons, checked = writer.check_sentences(svc, Envelope(role="audit"), [paragraph], by_id, "")
    assert checked and reasons and kept[0]["text"] == "Q4 used 62 percent less memory."


def test_a_sentence_the_model_check_rejects_is_removed(svc, hooks):
    def refuse(request):
        if request.headers.get("x-dgpu-task-label") != "audit":
            return None
        user = json.loads(request.content)["messages"][1]["content"]
        checks = [{"sentence": c["sentence"], "supported": "vendor" not in line}
                  for c, line in zip(fixtures.fake_model("audit", user)["checks"],
                                     [l for l in user.splitlines() if l.startswith("T")])]
        return fixtures.completion(json.dumps({"checks": checks}), user)

    hooks.intercept = refuse
    from app.inference.gateway import Envelope

    by_id = {"c1": claim(1, "Memory use fell.", "Memory use fell.")}
    kept, reasons, _ = writer.check_sentences(
        svc, Envelope(role="audit"), [{"text": "Memory use fell. The vendor hid this.", "claim_ids": ["c1"],
                                       "kind": "inference"}], by_id, "")
    assert kept[0]["text"] == "Memory use fell." and reasons


def test_the_report_opens_with_a_checked_answer_and_reports_distinct_source_counts(svc, start, drive):
    run = start()
    drive()
    data = report.load(svc, svc.db.one("SELECT id FROM reports WHERE run_id=?", (run["id"],))["id"])
    assert data["sections"][0]["section_id"] == "answer" and data["sections"][0]["paragraphs"]
    audit = data["audit"]
    assert audit["sources_discovered"] >= audit["sources_screened"] >= 1
    assert audit["sources_retrieved"] >= audit["sources_cited"] >= 1
    assert "discovered" in exports.to_markdown(data)


def test_contradicting_evidence_is_marked_as_such_in_exports():
    data = {"title": "t", "status": "partial", "version": 1, "created_at": "2026-01-01", "audit": {},
            "limitations": [], "references": [], "sections": [{"title": "s", "paragraphs": [
                {"text": "A.", "kind": "observation", "citations": [
                    {"number": 1, "relation": "supports"}, {"number": 1, "relation": "supports"},
                    {"number": 2, "relation": "contradicts"}]}]}]}
    assert ("p", "A. [1] (contradicted by [2])") in exports.blocks(data)


def test_a_claim_judged_off_the_question_is_not_written_up(svc, start, drive):
    run = start()
    drive()
    target = svc.db.one("SELECT * FROM claims WHERE run_id=? AND status='supported' LIMIT 1", (run["id"],))
    svc.db.run("UPDATE claims SET answers='[]' WHERE id=?", (target["id"],))
    assert target["id"] not in {c["id"] for c in writer.ranked_findings(svc, run["id"], 50)}


def test_the_evaluation_screen_is_only_given_evaluation_reports(tmp_path, monkeypatch):
    from app.api.v1 import system

    folder = tmp_path / "evals" / "reports"
    folder.mkdir(parents=True)
    (folder / "2026.json").write_text('{"tables": [], "gates": []}', encoding="utf-8")
    (folder / "z-benchmark.json").write_text('{"rows": []}', encoding="utf-8")
    monkeypatch.setattr(system, "REPO_ROOT", tmp_path)
    assert [item["file"] for item in system.eval_runs()["items"]] == ["2026.json"]


def test_findings_are_things_the_question_asked_for(svc, start, drive):
    run = start()
    drive()
    ids = [c["id"] for c in svc.db.all("SELECT id FROM claims WHERE run_id=? AND status='supported'", (run["id"],))]
    svc.db.run("UPDATE claims SET answers='[0]' WHERE run_id=?", (run["id"],))
    svc.db.run("UPDATE claims SET answers='[1]' WHERE id=?", (ids[0],))
    assert [c["id"] for c in writer.ranked_findings(svc, run["id"], 10)] == [ids[0]]


def test_the_writer_is_told_which_claims_are_opinions(svc, start, drive, hooks):
    run = start()
    drive()
    objective = svc.db.one("SELECT * FROM objectives WHERE run_id=? ORDER BY ord LIMIT 1", (run["id"],))
    svc.db.run("UPDATE claims SET claim_type='opinion' WHERE run_id=?", (run["id"],))
    svc.db.run("DELETE FROM section_drafts WHERE run_id=?", (run["id"],))
    hooks.requests.clear()
    writer.write_section(svc, run["id"], {**objective, "id": objective["id"]},
                         coordinator.run_limits(run_row(svc, run["id"])), cancelled=lambda: False)
    assert any(b"so say whose" in r.content for r in hooks.requests)


def test_removed_sentences_are_recorded(svc, start, drive):
    run = start()
    drive()
    objective = svc.db.one("SELECT * FROM objectives WHERE run_id=? ORDER BY ord LIMIT 1", (run["id"],))
    drafts = [json.loads(r["content"]) for r in svc.db.all("SELECT content FROM section_drafts WHERE run_id=?", (run["id"],))]
    assert objective and drafts
    assert all("removed_sentences" in d["audit"] for d in drafts if d["audit"]["assembly"] == "model")


def test_findings_are_varied_and_generic_ones_are_left_out(svc, start, drive):
    run = start()
    drive()
    claims = writer.ranked_findings(svc, run["id"], 45)
    first = claims[0]
    twin = {**first, "id": "twin", "proposition": first["proposition"].rstrip(".") + " in practice."}
    chosen = writer.select_findings(svc, [first, twin, *claims[1:]], None, limit=10, per_source=2)
    assert "twin" not in [c["id"] for c in chosen]
    pages = [svc.ledger.evidence_for(c["id"])[0]["url"] for c in chosen]
    assert all(pages.count(page) <= 2 for page in pages)
    rated = writer.select_findings(svc, claims, {claims[0]["id"]: 0, claims[-1]["id"]: 3}, limit=10, per_source=9)
    assert rated[0]["id"] == claims[-1]["id"] and claims[0]["id"] not in [c["id"] for c in rated]


def test_a_sentence_does_not_point_back_at_a_removed_one():
    claim = {"proposition": "Anthropic staff initially answered quality degradation reports without acknowledging the issues"}
    dangling = "Anthropic staff initially answered these reports without acknowledging the issues."
    assert writer.stands_alone(dangling, [claim]) == claim["proposition"] + "."
    assert writer.stands_alone("They then moved on.", [claim]) == ""
    assert writer.stands_alone("However, the tool keeps a log.", [claim]) == "The tool keeps a log."
    assert writer.stands_alone("Tools such as linters help.", [claim]) == "Tools such as linters help."


def test_the_question_itself_is_searched(svc, start, drive):
    run = start(goal="Is Claude sabotaging my project?")
    drive()
    first = svc.db.one("SELECT text,intent FROM queries WHERE run_id=? ORDER BY rowid LIMIT 1", (run["id"],))
    assert (first["intent"], first["text"]) == ("question", "Claude sabotaging project")
