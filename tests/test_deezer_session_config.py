import stat

from services.platforms.deezer_media import _prepare_deemix_session


def test_no_session_is_safe(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEZER_ARL", raising=False)
    assert not _prepare_deemix_session(str(tmp_path))


def test_existing_session_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEZER_ARL", raising=False)
    target = tmp_path / ".arl"
    target.write_text("local-fixture")
    assert _prepare_deemix_session(str(tmp_path))
    assert target.read_text() == "local-fixture"


def test_env_session_is_written_privately(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEZER_ARL", "session-fixture")
    assert _prepare_deemix_session(str(tmp_path))
    target = tmp_path / ".arl"
    assert target.read_text() == "session-fixture"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
