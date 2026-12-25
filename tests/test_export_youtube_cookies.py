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
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.setenv("YOUTUBE_FIREFOX_PROFILE", "/tmp/youtube-profile")
    monkeypatch.setenv("MEDIA_FIREFOX_PROFILE", "/tmp/shared-profile")

    assert export.resolve_profile(None) == "firefox:/tmp/youtube-profile"


def test_resolve_profile_falls_back_to_the_shared_profile(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.delenv("YOUTUBE_FIREFOX_PROFILE", raising=False)
    monkeypatch.setenv("MEDIA_FIREFOX_PROFILE", "/tmp/shared-profile")

    assert export.resolve_profile(None) == "firefox:/tmp/shared-profile"


def test_resolve_profile_reuses_the_configured_browser_spec(monkeypatch):
    monkeypatch.setenv(
        "YTDLP_YOUTUBE_COOKIES_FROM_BROWSER",
        "firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release",
    )
    monkeypatch.delenv("YOUTUBE_FIREFOX_PROFILE", raising=False)
    monkeypatch.delenv("MEDIA_FIREFOX_PROFILE", raising=False)

    assert export.resolve_profile(None) == (
        "firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release"
    )


def test_resolve_profile_accepts_a_bare_path_argument(monkeypatch):
    for name in export.PROFILE_ENV_ORDER:
        monkeypatch.delenv(name, raising=False)

    assert export.resolve_profile("/tmp/some-profile") == "firefox:/tmp/some-profile"


def test_resolve_profile_requires_a_profile(monkeypatch):
    for name in export.PROFILE_ENV_ORDER:
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit):
        export.resolve_profile(None)


def _write_jar(path, cookies):
    lines = ["# Netscape HTTP Cookie File", ""]
    lines += [f".youtube.com\tTRUE\t/\tFALSE\t0\t{name}\tx" for name in cookies]
    path.write_text("\n".join(lines) + "\n")
    return path


def test_if_needed_reseeds_a_jar_without_login_info(tmp_path, monkeypatch):
    """A signed-out jar must be re-seeded even if a lenient client still gets formats."""
    out = _write_jar(tmp_path / "youtube.txt", ["SAPISID", "VISITOR_INFO1_LIVE"])
    monkeypatch.setattr(export, "load_env", lambda: None)
    monkeypatch.setattr(export, "resolve_profile", lambda _arg: "firefox:/tmp/profile")
    monkeypatch.setattr(export, "validate", lambda *_a, **_k: "ok")
    exported = {"called": False}

    def fake_export(_profile, path):
        exported["called"] = True
        return {"cookies": 3, "login_info": True, "sapisid": True}

    monkeypatch.setattr(export, "export_from_browser", fake_export)

    assert export.main(["--if-needed", "--out", str(out)]) == 0
    assert exported["called"] is True


def test_if_needed_skips_a_signed_in_jar(tmp_path, monkeypatch):
    out = _write_jar(tmp_path / "youtube.txt", ["LOGIN_INFO", "SAPISID"])
    monkeypatch.setattr(export, "load_env", lambda: None)
    monkeypatch.setattr(export, "validate", lambda *_a, **_k: "ok")
    monkeypatch.setattr(
        export, "export_from_browser", lambda *_a, **_k: pytest.fail("should not re-seed")
    )

    assert export.main(["--if-needed", "--out", str(out)]) == 0


def test_validate_uses_the_player_client_from_env(monkeypatch):
    seen = {}

    class FakeYDL:
        def __init__(self, options):
            seen.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def extract_info(self, *_a, **_k):
            return {"formats": [{"vcodec": "avc1"}]}

    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT", "web")
    monkeypatch.setattr(export.yt_dlp, "YoutubeDL", FakeYDL)

    assert export.validate(Path("/tmp/cookies.txt"), 10.0) == "ok"
    assert seen["extractor_args"] == {"youtube": {"player_client": ["web"]}}


def test_validate_probes_a_copy_and_leaves_the_live_jar_untouched(tmp_path, monkeypatch):
    """A cron run that finds nothing to do must not rewrite the jar the bot uses."""
    out = _write_jar(tmp_path / "youtube.txt", ["LOGIN_INFO", "SAPISID"])
    before = (out.read_bytes(), out.stat().st_mtime_ns)
    seen = {}

    class FakeYDL:
        def __init__(self, options):
            seen["cookiefile"] = options["cookiefile"]

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def extract_info(self, *_a, **_k):
            return {"formats": [{"vcodec": "avc1"}]}

    monkeypatch.setattr(export.yt_dlp, "YoutubeDL", FakeYDL)

    assert export.validate(out, 5.0) == "ok"
    assert seen["cookiefile"] != str(out)
    assert (out.read_bytes(), out.stat().st_mtime_ns) == before
