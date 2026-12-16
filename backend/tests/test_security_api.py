import gzip
import json
import os

import httpx
import pytest
from conftest import GOAL
from fastapi.testclient import TestClient

from app.config.settings import FetchSettings
from app.experiments import service as experiments
from app.ingest import library
from app.ingest.fetcher import Fetcher, FetchError
from app.ingest.parsers import ParseError, parse_isolated
from app.main import create_app
from app.observability.events import redact

TOKEN = "test-token-0123456789abcdef0123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(svc):
    return TestClient(create_app(svc, token=TOKEN))


def fetcher(handler, **settings):
    return Fetcher(FetchSettings(per_domain_interval_seconds=0, **settings), transport=httpx.MockTransport(handler),
                   resolver=lambda h, p: ["10.0.0.1"] if h.startswith("internal") else ["93.184.216.34"])


def test_redirect_to_private_address_is_blocked():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(FetchError) as info:
        fetcher(handler).fetch("https://a.example.com/x")
    assert info.value.kind == "blocked"


@pytest.mark.parametrize("response,kind", [
    (httpx.Response(200, headers={"content-type": "text/html"}, content=b"x" * 50_000), "too_large"),
    (httpx.Response(200, headers={"content-type": "application/zip"}, content=b"PK"), "type"),
    (httpx.Response(403), "denied"),
])
def test_hostile_responses(response, kind):
    with pytest.raises(FetchError) as info:
        fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt" else response, max_bytes=20_000).fetch("https://a.example.com/x")
    assert info.value.kind == kind


class Wire(httpx.SyncByteStream):
    """Delivered as a stream so wire bytes are counted like a real download."""

    def __init__(self, data):
        self.data = data

    def __iter__(self):
        yield self.data


def test_decompression_bomb_and_robots():
    bomb = gzip.compress(b"0" * 9_000_000)
    with pytest.raises(FetchError) as info:
        fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt" else httpx.Response(
            200, headers={"content-type": "text/plain", "content-encoding": "gzip"}, stream=Wire(bomb))).fetch("https://a.example.com/x")
    assert info.value.kind in ("decompression", "too_large")
    with pytest.raises(FetchError) as blocked:
        fetcher(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text="User-agent: *\nDisallow: /")).fetch("https://a.example.com/x")
    assert blocked.value.kind == "robots"


@pytest.mark.parametrize("body,content_type", [(b"%PDF-1.7 garbage", "application/pdf"), (b"", "text/plain"),
                                               (b"<html></html>", "text/html")])
def test_parser_failures_are_contained(body, content_type):
    with pytest.raises(ParseError):
        parse_isolated(body, content_type, 10, 30)


def test_import_boundary_and_symlink_escape(svc, tmp_path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("secret " * 50, encoding="utf-8")
    svc.settings.import_roots = [str(allowed)]
    collection = library.create_collection(svc, "c")
    for path in (str(outside / "secret.txt"), str(allowed / ".." / "outside" / "secret.txt")):
        with pytest.raises(library.ImportRefused):
            library.import_path(svc, collection["id"], path)
    try:
        os.symlink(outside / "secret.txt", allowed / "link.txt")
    except OSError:
        return  # creating symlinks needs a privilege on Windows
    result = library.import_path(svc, collection["id"], str(allowed))
    assert not result["imported"] and result["skipped"]


def test_local_use_needs_no_token_but_keeps_host_and_origin_checks(client):
    assert client.get("/api/v1/runs").status_code == 200
    assert client.get("/api/v1/runs", headers={"Host": "attacker.example.com"}).status_code == 400
    for origin in ("https://attacker.example.com", "null"):
        assert client.post("/api/v1/runs", headers={"Origin": origin}, json={}).status_code == 403


def test_lan_mode_needs_the_token(svc):
    svc.settings.allow_lan = True
    client = TestClient(create_app(svc, token=TOKEN))
    assert client.get("/api/v1/runs").status_code == 401
    assert client.get("/api/v1/runs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/v1/runs", headers=AUTH).status_code == 200
    assert client.get("/api/v1/exports/exp_none").status_code == 401
    assert client.get("/api/v1/runs/x/stream").status_code == 401
    assert client.get("/healthz").status_code == 200


def test_api_run_flow_and_errors(client, svc, drive):
    bad = client.post("/api/v1/runs", headers=AUTH, json={"goal": "short"})
    assert bad.status_code == 422 and bad.json()["error"]["type"] == "validation"
    created = client.post("/api/v1/runs", headers={**AUTH, "Idempotency-Key": "abc"}, json={"goal": GOAL, "mode": "quick"})
    assert created.status_code == 202
    run_id = created.json()["id"]
    drive()
    base = f"/api/v1/runs/{run_id}"
    assert client.get(base, headers=AUTH).json()["status"] == "completed"
    for part in ("plan", "events", "objectives", "tasks", "budget", "queries", "sources", "claims", "conflicts"):
        assert client.get(f"{base}/{part}", headers=AUTH).status_code == 200, part
    stream = client.get(f"{base}/stream", headers=AUTH)
    assert "event: run" in stream.text and "event: end" in stream.text
    claim = client.get(f"{base}/claims?status=supported", headers=AUTH).json()["items"][0]
    detail = client.get(f"/api/v1/claims/{claim['id']}/evidence", headers=AUTH).json()
    context = client.get(f"/api/v1/evidence/{detail['evidence'][0]['id']}/context", headers=AUTH).json()
    assert context["integrity"] and context["match"] == detail["evidence"][0]["quote"]
    reviewed = client.post(f"/api/v1/claims/{claim['id']}/review", headers=AUTH,
                           json={"decision": "disputed", "reason": "checked by hand"}).json()
    assert reviewed["status"] == "disputed" and reviewed["history"][-1]["actor"] == "owner"
    report = client.get(base, headers=AUTH).json()["report"]
    export = client.post(f"/api/v1/reports/{report['id']}/export", headers=AUTH, json={"format": "pdf"}).json()
    download = client.get(f"/api/v1/exports/{export['id']}", headers=AUTH)
    assert download.status_code == 200 and download.content.startswith(b"%PDF")
    assert client.post(f"{base}/resume", headers=AUTH).status_code == 409
    for path in ("/api/v1/settings", "/api/v1/providers", "/api/v1/inference/aliases", "/api/v1/system/health",
                 "/api/v1/system/metrics", "/api/v1/reports", "/api/v1/experiments", "/api/v1/openapi.json"):
        assert client.get(path, headers=AUTH).status_code == 200, path
    metrics = client.get("/api/v1/system/metrics", headers=AUTH).json()
    assert metrics["gpu"]["available"] is False and metrics["paid_calls"] == 0


def test_settings_api_is_versioned_and_cannot_open_remote_access(client, monkeypatch):
    monkeypatch.setenv("AR_OPENALEX_KEY", "oa-super-secret-value")
    view = client.get("/api/v1/settings", headers=AUTH)
    assert "oa-super-secret-value" not in view.text
    assert view.json()["settings"]["providers"]["openalex"]["credential_present"]
    for body in ({"allow_lan": True}, {"host": "0.0.0.0"}, {"inference": {"base_url": "https://api.example.com/v1"}},
                 {"inference": {"allow_remote_endpoint": True}}):
        assert client.put("/api/v1/settings", headers=AUTH, json=body).status_code == 422, body
    saved = client.put("/api/v1/settings", headers=AUTH, json={"providers": {"arxiv": {"enabled": False}}}).json()
    assert saved["version"] >= 1 and saved["settings"]["providers"]["arxiv"]["enabled"] is False


def test_secrets_are_redacted():
    text = redact('Authorization: Bearer abcdefgh12345 url=https://x.test/a?api_key=zzz999 key tvly-ABCDEFGHIJKLMN')
    assert "abcdefgh12345" not in text and "zzz999" not in text and "tvly-ABCDEFGHIJKLMN" not in text


def test_experiment_needs_exact_approval_and_sandbox(svc):
    plan = experiments.ExperimentPlan(hypothesis="printing works", code="print(1)")
    row = experiments.create(svc, plan)
    assert row["status"] == "awaiting_approval"
    with pytest.raises(experiments.ExperimentError, match="approved"):
        experiments.start(svc, row["id"])
    with pytest.raises(experiments.ExperimentError, match="digest"):
        experiments.approve(svc, row["id"], "0" * 64, "owner")
    svc.db.run("UPDATE experiment_plans SET plan=replace(plan,'print(1)','print(2)') WHERE id=?", (row["id"],))
    with pytest.raises(experiments.ExperimentError, match="digest"):
        experiments.approve(svc, row["id"], row["digest"], "owner")
    fresh = experiments.create(svc, plan)
    experiments.approve(svc, fresh["id"], fresh["digest"], "owner")
    with pytest.raises(experiments.ExperimentError, match="disabled"):
        experiments.start(svc, fresh["id"])
    command = experiments.container_command("docker", "n", "img", plan, "/c", "/o")
    for flag in ("--network", "none", "--read-only", "no-new-privileges", "never"):
        assert flag in command
    assert not any("docker.sock" in part for part in command)
