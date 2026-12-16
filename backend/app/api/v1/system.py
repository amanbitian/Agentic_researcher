"""Settings, providers, inference capabilities, health, metrics and evaluation results."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.api.v1.deps import services
from app.config.settings import EDITABLE, NOT_EDITABLE_NESTED, REPO_ROOT
from app.experiments import service as experiments
from app.providers.base import ProviderError

router = APIRouter()
_eval_lock = threading.Lock()


def _settings_view(svc) -> dict:
    data = svc.settings.model_dump()
    for name, provider in data["providers"].items():
        adapter = svc.adapters.get(name)
        provider["credential_present"] = bool(adapter and adapter.key)  # never the value
    return {"version": svc.settings_version, "settings": data, "editable": sorted(EDITABLE)}


@router.get("/settings")
def get_settings(svc=Depends(services)):
    return _settings_view(svc)


@router.put("/settings")
def put_settings(body: dict[str, Any], svc=Depends(services)):
    unknown = set(body) - EDITABLE
    if unknown:
        raise HTTPException(422, f"not editable through the API: {', '.join(sorted(unknown))}")
    for section, key in NOT_EDITABLE_NESTED:
        if isinstance(body.get(section), dict) and key in body[section]:
            raise HTTPException(422, f"{section}.{key} can only be set in the config file")
    inference = body.get("inference") or {}
    if "base_url" in inference:
        from urllib.parse import urlsplit

        if urlsplit(inference["base_url"]).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(422, "the API only accepts a loopback inference endpoint; remote needs the config file")
    for provider in (body.get("providers") or {}).values():
        if isinstance(provider, dict):
            provider.pop("credential_present", None)
    svc.save_overrides(body, "edited in the workbench")
    return _settings_view(svc)


def _providers(svc) -> list[dict]:
    states = {r["provider"]: r for r in svc.db.all("SELECT * FROM provider_state")}
    out = []
    for name, adapter in svc.adapters.items():
        state = states.get(name, {})
        reason = "local-only mode" if svc.settings.local_only else adapter.disabled_reason()
        paused = max(0, state.get("open_until", 0) - time.time())
        out.append({"id": name, "purpose": adapter.purpose, "billing_class": adapter.billing, "enabled": adapter.config.enabled,
                    "usable": not reason and not paused, "reason": reason or ("cooling down after errors" if paused else None),
                    "daily_cap": adapter.config.daily_cap, "used_today": state.get("used", 0), "reset_at": state.get("reset_at"),
                    "retry_in_seconds": round(paused), "last_error": state.get("last_error"), "last_ok_at": state.get("last_ok_at"),
                    "free_confirmed": adapter.config.free_confirmed, "base_url": adapter.config.base_url,
                    "api_key_env": adapter.config.api_key_env, "credential_present": bool(adapter.key)})
    return out


@router.get("/providers")
def providers(svc=Depends(services)):
    return {"items": _providers(svc)}


@router.get("/providers/health")
def provider_health(svc=Depends(services)):
    """Recorded outcomes only; use the test action to make a live request."""
    return {"items": [{k: p[k] for k in ("id", "usable", "reason", "last_ok_at", "last_error", "retry_in_seconds")} for p in _providers(svc)]}


@router.post("/providers/{provider_id}/test")
def test_provider(provider_id: str, svc=Depends(services)):
    adapter = svc.adapters.get(provider_id)
    if adapter is None:
        raise HTTPException(404, "unknown provider")
    reason = adapter.disabled_reason()
    if reason:
        return {"ok": False, "error": reason}
    started = time.monotonic()
    try:
        if provider_id == "unpaywall":
            results = [1] if adapter.open_access_url("10.1038/nature12373") else []
        else:
            results = adapter.search("open source software", 2)
    except ProviderError as exc:
        return {"ok": False, "error": str(exc), "kind": exc.kind}
    return {"ok": True, "results": len(results), "latency_ms": round((time.monotonic() - started) * 1000)}


@router.get("/inference/capabilities")
def capabilities(refresh: bool = False, svc=Depends(services)):
    return svc.gateway.capabilities(refresh)


@router.get("/inference/aliases")
def aliases(refresh: bool = False, svc=Depends(services)):
    return svc.gateway.aliases(refresh)


@router.post("/inference/probe")
def probe(svc=Depends(services)):
    """A tiny strictly bounded request to each configured role (may load a model in Studio)."""
    return {tier: svc.gateway.probe(tier) for tier in ("fast", "reasoning")}


def _studio_hardware(svc) -> dict:
    try:
        with httpx.Client(transport=svc._transport, timeout=4, trust_env=False) as client:
            response = client.get(f"{svc.gateway.root}/api/hardware")
        data = response.json()["hardware"]
        if not data.get("available"):
            return {"available": False, "reason": data.get("unavailable_reason") or "Studio reports no GPU source"}
        return {"available": True, "source": "Dual GPU Studio /api/hardware", "gpus": [
            {"name": g.get("name"), "lane": g.get("lane"), "vram_total_bytes": g.get("vram_total_bytes"), "latest": g.get("latest")}
            for g in data["gpus"]]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {"available": False, "reason": "Studio telemetry is not reachable"}


@router.get("/system/health")
def health(svc=Depends(services)):
    components: dict[str, dict] = {}
    try:
        svc.db.scalar("SELECT 1")
        components["database"] = {"status": "ok"}
    except Exception as exc:
        components["database"] = {"status": "failed", "detail": type(exc).__name__}
    stuck = svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE status='leased' AND lease_expires<?", (time.time(),))
    pending = svc.db.scalar("SELECT COUNT(*) FROM tasks WHERE status IN ('pending','leased')")
    components["queue"] = {"status": "degraded" if stuck else "ok", "open_tasks": pending, "expired_leases": stuck}
    retrieval = svc.retriever.status()
    components["retrieval"] = {"status": "degraded" if retrieval["degraded"] else "ok", "detail": retrieval["degraded_reason"],
                               "mode": retrieval["mode"], "pending_index": retrieval["pending_index"]}
    usable = [p["id"] for p in _providers(svc) if p["usable"]]
    components["providers"] = {"status": "ok" if usable else "degraded", "usable": usable}
    aliases_ = svc.gateway.aliases()
    reachable = svc.gateway.capabilities()["reachable"]
    components["inference"] = {"status": "ok" if all(a["available"] for a in aliases_.values()) else "unavailable",
                               "endpoint": svc.gateway.base, "reachable": reachable, "aliases": aliases_}
    components["parser"] = {"status": "ok", "ocr": "not configured (scanned PDFs are rejected)"}
    components["experiments"] = experiments.availability(svc)
    overall = "failed" if components["database"]["status"] == "failed" else (
        "degraded" if any(c.get("status") in ("degraded", "unavailable") for c in components.values()) else "ok")
    return {"status": overall, "fixture_mode": svc.settings.fixture_mode, "local_only": svc.settings.local_only, "components": components}


@router.get("/system/metrics")
def metrics(svc=Depends(services)):
    db = svc.db
    per_role = db.all("SELECT role,alias,COUNT(*) AS calls,SUM(status!='ok') AS failures,AVG(latency_ms) AS avg_latency_ms,"
                      "AVG(queue_ms) AS avg_queue_ms,AVG(ttft_ms) AS avg_ttft_ms,SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,"
                      "SUM(estimated) AS calls_without_usage,SUM(CASE WHEN decode_ms>0 THEN output_tokens END)*1000.0/"
                      "SUM(CASE WHEN decode_ms>0 THEN decode_ms END) AS decode_tokens_per_second FROM llm_calls GROUP BY role,alias")
    latencies = sorted(r["latency_ms"] for r in db.all("SELECT latency_ms FROM llm_calls WHERE latency_ms IS NOT NULL ORDER BY id DESC LIMIT 2000"))
    pick = lambda q: latencies[min(len(latencies) - 1, int(q * len(latencies)))] if latencies else None
    caches = db.all("SELECT kind,hits,misses FROM cache_stats ORDER BY kind")
    return {"runs": {r["status"]: r["n"] for r in db.all("SELECT status,COUNT(*) AS n FROM runs GROUP BY status")},
            "model_calls": per_role, "model_latency_ms": {"p50": pick(0.5), "p95": pick(0.95), "samples": len(latencies)},
            "cache": caches, "paid_calls": 0, "external_spend": 0,
            "storage_bytes": db.scalar("SELECT COALESCE(SUM(size),0) FROM artifacts"),
            "disk_limit_bytes": svc.settings.disk_limit_mb * 1_000_000,
            "gpu": _studio_hardware(svc)}


@router.get("/evals/runs")
def eval_runs():
    folder = REPO_ROOT / "evals" / "reports"
    items = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "tables" in data and "gates" in data:  # only evaluation reports are shown
            items.append({"file": path.name, **data})
    return {"items": items[:20], "running": _eval_lock.locked()}


@router.post("/evals/runs", status_code=202)
def start_eval():
    """Offline, local-only ablation over the bundled synthetic corpus."""
    if not _eval_lock.acquire(blocking=False):
        raise HTTPException(409, "an evaluation is already running")

    def work():
        try:
            subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "run_evals.py")], capture_output=True, timeout=1800, cwd=REPO_ROOT)
        finally:
            _eval_lock.release()

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}
