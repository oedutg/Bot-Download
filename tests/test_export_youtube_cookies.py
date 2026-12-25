import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "export_youtube_cookies.py"
_SPEC = importlib.util.spec_from_file_location("export_youtube_cookies", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
export = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(export)


class FakeCookie:
    def __init__(self, name):
        self.name = name


def test_jar_summary_flags_a_signed_in_youtube_session():
    jar = [FakeCookie("LOGIN_INFO"), FakeCookie("SAPISID"), FakeCookie("VISITOR_INFO1_LIVE")]

    summary = export.jar_summary(jar)

    assert summary == {"cookies": 3, "login_info": True, "sapisid": True}
    assert export.looks_authenticated(summary)


def test_jar_summary_rejects_a_logged_out_jar():
    summary = export.jar_summary([FakeCookie("VISITOR_INFO1_LIVE"), FakeCookie("__Secure-3PSID")])

    assert summary["login_info"] is False
    assert export.looks_authenticated(summary) is False


def test_split_profile_keeps_absolute_profile_paths():
    assert export.split_profile("firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release") == (
        "firefox",
        "/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release",
    )
    assert export.split_profile("chrome") == ("chrome", None)


def test_resolve_profile_uses_the_bot_firefox_settings(monkeypatch):
    monkeypatch.setenv("YOUTUBE_FIREFOX_PROFILE", "/tmp/youtube-profile")
    monkeypatch.setenv("MEDIA_FIREFOX_PROFILE", "/tmp/shared-profile")

    assert export.resolve_profile(None) == "firefox:/tmp/youtube-profile"


def test_resolve_profile_falls_back_to_the_shared_profile(monkeypatch):
    monkeypatch.delenv("YOUTUBE_FIREFOX_PROFILE", raising=False)
    monkeypatch.setenv("MEDIA_FIREFOX_PROFILE", "/tmp/shared-profile")

    assert export.resolve_profile(None) == "firefox:/tmp/shared-profile"


def test_resolve_profile_requires_a_profile(monkeypatch):
    monkeypatch.delenv("YOUTUBE_FIREFOX_PROFILE", raising=False)
    monkeypatch.delenv("MEDIA_FIREFOX_PROFILE", raising=False)

    with pytest.raises(SystemExit):
        export.resolve_profile(None)
