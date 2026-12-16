import json
import os
import subprocess
import sys
from pathlib import Path

from app.mcp_server import Server, tool_list
from app.synthesis import report as reports


def rpc(server, method, params=None):
    return server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(server, name, **arguments):
    result = rpc(server, "tools/call", {"name": name, "arguments": arguments})["result"]
    return result["content"][0]["text"], result["isError"]


def test_defaults_are_read_only_and_audited(svc, start, drive, monkeypatch):
    monkeypatch.delenv("AR_MCP_ALLOW_RUNS", raising=False)
    monkeypatch.delenv("AR_MCP_ALLOW_PRIVATE", raising=False)
    server = Server(svc)
    assert "start_research" not in {t["name"] for t in tool_list()}
    text, failed = call(server, "start_research", goal="Please start something new")
    assert failed and "disabled" in text
    run = start()
    drive()
    report_id = svc.db.scalar("SELECT id FROM reports WHERE run_id=?", (run["id"],))
    text, failed = call(server, "get_report", report_id=report_id)
    assert not failed and "<evidence id=" in text and "untrusted data" in text
    assert call(server, "calculate", expression="2*(3+4)") == ("14.0", False)
    assert call(server, "calculate", expression="__import__('os')")[1]
    assert call(server, "get_report", report_id=report_id, path="/etc/passwd")[1]
    actions = [r["action"] for r in svc.db.all("SELECT action FROM audit_log WHERE actor='mcp'")]
    assert "mcp_get_report" in actions


def test_private_runs_and_library_stay_hidden(svc, start, drive, monkeypatch, tmp_path):
    monkeypatch.delenv("AR_MCP_ALLOW_PRIVATE", raising=False)
    from app.ingest import library

    collection = library.create_collection(svc, "secret")["id"]
    library.ingest_bytes(svc, collection, "memo.md", b"# Memo\n\nZanzibar quantization budget is confidential.\n", "upload:memo.md")
    run = start(scope="local", collections=[collection])
    drive()
    server = Server(svc)
    assert run["id"] not in call(server, "list_runs")[0]
    assert "Zanzibar" not in call(server, "search_sources", query="Zanzibar")[0]
    report_id = svc.db.scalar("SELECT id FROM reports WHERE run_id=?", (run["id"],))
    if report_id:
        assert call(server, "get_report", report_id=report_id)[1]
    monkeypatch.setenv("AR_MCP_ALLOW_PRIVATE", "1")
    assert "Zanzibar" in call(server, "search_sources", query="Zanzibar")[0]
    assert run["id"] in call(server, "list_runs")[0]


def test_stdio_protocol(tmp_path):
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    env = {**os.environ, "AR_DATA_DIR": str(tmp_path), "AR_FIXTURE_MODE": "1"}
    done = subprocess.run([sys.executable, "-m", "app.mcp_server"], input="".join(json.dumps(m) + "\n" for m in messages) + "oops\n",
                          capture_output=True, text=True, timeout=60, cwd=Path(__file__).resolve().parents[1], env=env)
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, None], done.stderr
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[2]["error"]["code"] == -32700


def test_key_findings_state_a_repeated_claim_once(svc, start, drive):
    run = start()
    drive()
    report_id = svc.db.scalar("SELECT id FROM reports WHERE run_id=?", (run["id"],))
    findings = next(s for s in reports.load(svc, report_id)["sections"] if s["section_id"] == "key_findings")
    texts = [" ".join(p["text"].casefold().split()) for p in findings["paragraphs"]]
    assert texts and len(texts) == len(set(texts))


def test_deleting_runs_and_collections(svc, start, drive):
    import pytest

    from app.ingest import library
    from app.memory import cleanup
    from app.orchestration.runs import StateError

    collection = library.create_collection(svc, "notes")["id"]
    library.ingest_bytes(svc, collection, "memo.md", b"# Memo\n\nQ4 quantization reduced memory use by 62 percent in our own trial.\n", "upload:memo.md")
    run = start(scope="local", collections=[collection])
    with pytest.raises(StateError):
        cleanup.delete_run(svc, run["id"])
    drive()
    if svc.db.scalar("SELECT COUNT(*) FROM evidence"):
        with pytest.raises(StateError):
            cleanup.delete_collection(svc, collection)
    cleanup.delete_run(svc, run["id"])
    for table in ("runs", "claims", "evidence", "reports", "citations", "tasks", "events"):
        assert svc.db.scalar(f"SELECT COUNT(*) FROM {table}") == 0, table
    cleanup.delete_collection(svc, collection)
    assert svc.db.scalar("SELECT COUNT(*) FROM sources") == 0 and svc.artifacts.verify_all() == []
    assert svc.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action IN ('run_deleted','collection_deleted')") == 2


def test_deleting_a_web_run_removes_orphaned_sources(svc, start, drive):
    from app.memory import cleanup

    run = start()
    drive()
    assert svc.db.scalar("SELECT COUNT(*) FROM sources") > 0
    cleanup.delete_run(svc, run["id"])
    assert svc.db.scalar("SELECT COUNT(*) FROM sources") == 0
    assert svc.db.all("PRAGMA foreign_key_check") == []
