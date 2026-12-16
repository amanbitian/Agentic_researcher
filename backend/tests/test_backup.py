import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from backup import backup  # noqa: E402
from restore import restore  # noqa: E402


def test_backup_restores_and_rejects_tampering(svc, start, drive, tmp_path):
    start()
    drive()
    data = svc.settings.data_path
    (data / "secrets.env").write_text("AR_TAVILY_KEY=not-a-real-key\n")
    saved = backup(data, tmp_path / "backups")
    assert not (saved / "secrets.env").exists() and not (saved / "auth_token").exists()
    restored = tmp_path / "restored"
    assert restore(saved, restored) is None
    assert (restored / "agentic.sqlite3").is_file() and any((restored / "artifacts").rglob("*"))
    with pytest.raises(SystemExit):
        restore(saved, restored)
    assert restore(saved, restored, replace=True).is_dir()
    (saved / "agentic.sqlite3").write_bytes(b"tampered")
    with pytest.raises(SystemExit):
        restore(saved, tmp_path / "other")
    assert not (tmp_path / "other").exists()


def test_lan_binding_requires_opt_in_and_tls(tmp_path):
    from app.config.settings import Settings

    with pytest.raises(ValueError, match="allow_lan"):
        Settings(host="0.0.0.0").validate_policy()
    with pytest.raises(ValueError, match="TLS"):
        Settings(host="0.0.0.0", allow_lan=True).validate_policy()
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("x")
    key.write_text("x")
    Settings(host="0.0.0.0", allow_lan=True, tls_certfile=str(cert), tls_keyfile=str(key)).validate_policy()
