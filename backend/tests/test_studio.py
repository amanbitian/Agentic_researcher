import httpx
import pytest

from app.config.settings import NOT_EDITABLE_NESTED, Settings
from app.inference.studio import StudioStartError, check_config, ensure_studio

SAFE = """
[project]
cleanup_ports_on_start = false
[policy]
kill_busy_ports = false
"""


def settings(**inference):
    return Settings.model_validate({"inference": inference})


def down(request):
    raise httpx.ConnectError("nothing listening", request=request)


def test_autostart_is_off_by_default_and_cannot_be_set_from_the_browser():
    assert ensure_studio(Settings()) == "off"
    for key in ("autostart", "studio_dir", "studio_config", "studio_python"):
        assert ("inference", key) in NOT_EDITABLE_NESTED


@pytest.mark.parametrize("text", [
    "",  # Studio's own defaults clean up and kill
    SAFE.replace("kill_busy_ports = false", "kill_busy_ports = true"),
    SAFE.replace("cleanup_ports_on_start = false", "cleanup_ports_on_start = true"),
    SAFE.replace("[project]", '[project]\nhost = "0.0.0.0"'),
])
def test_a_config_that_could_end_processes_or_listen_on_the_lan_is_refused(tmp_path, text):
    path = tmp_path / "studio.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(StudioStartError):
        check_config(path)


def test_a_running_studio_is_left_alone():
    healthy = httpx.MockTransport(lambda r: httpx.Response(200, json={"service": "dual-gpu-studio", "state": "idle"}))
    assert ensure_studio(settings(autostart=True), transport=healthy) == "already running"


def test_start_needs_a_studio_folder_and_uses_its_launcher(tmp_path):
    with pytest.raises(StudioStartError, match="studio_dir"):
        ensure_studio(settings(autostart=True), transport=httpx.MockTransport(down))
    (tmp_path / "launch_service.py").write_text("import sys; print('boom'); sys.exit(1)", encoding="utf-8")
    config = tmp_path / "studio.toml"
    config.write_text(SAFE, encoding="utf-8")
    with pytest.raises(StudioStartError, match="boom"):
        ensure_studio(settings(autostart=True, studio_dir=str(tmp_path), studio_config=str(config)),
                      transport=httpx.MockTransport(down))
