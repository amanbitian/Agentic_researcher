"""`python -m app` — start the API and its worker process. `--no-worker` runs the API only."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

import uvicorn

from app.config.settings import LOOPBACK_HOSTS
from app.inference.studio import StudioStartError, ensure_studio
from app.main import create_app
from app.observability.events import configure_logging
from app.services import Services


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentic Researcher")
    parser.add_argument("--no-worker", action="store_true")
    parser.add_argument("--fixture", action="store_true", help="synthetic demo data, clearly labelled, no network")
    args = parser.parse_args()
    if args.fixture:
        os.environ["AR_FIXTURE_MODE"] = "1"
        os.environ.setdefault("AR_CONFIG", os.devnull)  # demo runs ignore your agentic.toml
        os.environ.setdefault("AR_DATA_DIR", str(Path(__file__).resolve().parents[2] / "data-fixture"))
    configure_logging()
    svc = Services()
    app = create_app(svc)
    try:
        studio = ensure_studio(svc.settings)
        if studio != "off":
            print(f"  Dual GPU Studio: {studio}", flush=True)
    except StudioStartError as exc:
        # The workbench still opens; runs pause until a model is available.
        print(f"  Dual GPU Studio: {exc}", flush=True)
    worker = None
    if not args.no_worker:
        worker = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=Path(__file__).resolve().parents[1],
                                  env=os.environ.copy())
    tls = svc.settings.host not in LOOPBACK_HOSTS
    host = svc.settings.host if tls else "127.0.0.1"
    url = f"{'https' if tls else 'http'}://{host}:{svc.settings.port}/"
    if app.state.token:
        url += f"#token={app.state.token}"
    print(f"\n  Agentic Researcher{' [FIXTURE MODE]' if svc.settings.fixture_mode else ''}\n  Open: {url}\n", flush=True)
    try:
        uvicorn.run(app, host=svc.settings.host, port=svc.settings.port, log_level="warning", access_log=False,
                    ssl_certfile=svc.settings.tls_certfile or None, ssl_keyfile=svc.settings.tls_keyfile or None)
    finally:
        if worker:
            worker.terminate()
            worker.wait(timeout=15)


if __name__ == "__main__":
    main()
