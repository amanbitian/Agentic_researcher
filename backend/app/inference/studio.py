"""Opt-in start of an existing Dual GPU Studio install through its own documented launcher.

This does not manage GPUs or model servers: it runs `launch_service.py --start` with a config that
this application owns, and only when that config cannot end other processes."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.config.settings import LOOPBACK_HOSTS, Settings
from app.observability.events import redact


class StudioStartError(RuntimeError):
    pass


def running(base_url: str, transport: httpx.BaseTransport | None = None) -> bool:
    url = urlsplit(base_url)
    try:
        with httpx.Client(transport=transport, timeout=3, trust_env=False) as client:
            reply = client.get(f"{url.scheme}://{url.netloc}/api/health")
            return reply.status_code == 200 and reply.json().get("service") == "dual-gpu-studio"
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def check_config(path: Path) -> None:
    """Refuse any config that lets Studio end processes or listen beyond this machine."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StudioStartError(f"Cannot read the Studio config {path}: {exc}") from exc
    project, policy = raw.get("project", {}), raw.get("policy", {})
    # Both default to true in Studio, so they must be written as false.
    if project.get("cleanup_ports_on_start") is not False or policy.get("kill_busy_ports") is not False:
        raise StudioStartError("The Studio config must set project.cleanup_ports_on_start = false and "
                               "policy.kill_busy_ports = false before this app will start it.")
    hosts = [project.get("host", "127.0.0.1"), *(lane.get("host", "127.0.0.1") for lane in raw.get("lanes", []))]
    if any(host not in LOOPBACK_HOSTS for host in hosts):
        raise StudioStartError("The Studio config must keep every host on loopback.")


def ensure_studio(settings: Settings, *, transport: httpx.BaseTransport | None = None, timeout: int = 90) -> str:
    """Returns "off", "already running" or "started"; raises StudioStartError."""
    config = settings.inference
    if not config.autostart or settings.fixture_mode:
        return "off"
    url = urlsplit(config.base_url)
    if url.hostname not in LOOPBACK_HOSTS:
        raise StudioStartError("Autostart only applies to a Studio on this machine.")
    if running(config.base_url, transport):
        return "already running"  # left exactly as it is, whatever config it uses
    launcher = Path(config.studio_dir).expanduser() / "launch_service.py"
    if not config.studio_dir or not launcher.is_file():
        raise StudioStartError("inference.studio_dir must point at the Dual GPU Studio folder.")
    studio_config = Path(config.studio_config).expanduser().resolve()
    check_config(studio_config)
    command = [config.studio_python or getattr(sys, "_base_executable", "") or sys.executable, str(launcher),
               "--start", "--no-browser", "--config", str(studio_config), "--host", "127.0.0.1",
               "--port", str(url.port or 8090), "--startup-timeout", str(timeout)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("AR_")}  # our keys are not Studio's business
    # A file, not a pipe: the detached server must not keep our handles open.
    with tempfile.TemporaryFile() as output:
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                  env=env, cwd=launcher.parent, timeout=timeout + 30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StudioStartError(f"Studio launcher did not finish: {type(exc).__name__}") from exc
        output.seek(0)
        text = output.read().decode("utf-8", "replace")
    if done.returncode != 0 or not running(config.base_url, transport):
        raise StudioStartError(f"Studio did not start: {redact(text.strip()[-600:])}")
    return "started"
