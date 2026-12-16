"""Regression tests for what a published report is allowed to say."""
import json

from app import fixtures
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
