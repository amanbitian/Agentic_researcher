"""All tests are offline: synthetic fixtures through httpx.MockTransport. No GPU, no network."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import fixtures  # noqa: E402
from app.config.settings import Settings  # noqa: E402
from app.orchestration.runs import RunRequest, create_run  # noqa: E402
from app.orchestration.worker import Worker  # noqa: E402
from app.services import Services  # noqa: E402

GOAL = "How does Q4 quantization affect accuracy and memory use?"


def make_settings(path: Path, **changes) -> Settings:
    settings = Settings(data_dir=str(path), fixture_mode=True, **changes)
    for provider in settings.providers.values():
        provider.min_interval_seconds = 0
    settings.fetch.per_domain_interval_seconds = 0
    return settings


class Hooks:
    """Lets a test intercept requests before the fixture transport answers."""

    def __init__(self):
        self.intercept = None
        self.requests = []

    def handler(self, request):
        self.requests.append(request)
        if self.intercept:
            reply = self.intercept(request)
            if reply is not None:
                return reply
        return fixtures.handler(request)


@pytest.fixture
def hooks():
    return Hooks()


@pytest.fixture
def svc(tmp_path, hooks):
    import httpx

    service = Services(make_settings(tmp_path / "data"), transport=httpx.MockTransport(hooks.handler),
                       resolver=fixtures.resolver)
    yield service
    service.db.close()


@pytest.fixture
def start(svc):
    def _start(goal: str = GOAL, mode: str = "quick", **extra):
        return create_run(svc, RunRequest(goal=goal, mode=mode, **extra))

    return _start


@pytest.fixture
def drive(svc):
    def _drive(timeout: float = 90):
        Worker(svc).run_until_idle(timeout)

    return _drive


def run_row(svc, run_id):
    return svc.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
