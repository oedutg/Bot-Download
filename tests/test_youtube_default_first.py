"""Regression tests for default-first authenticated video downloads (no network)."""
import copy
from unittest.mock import Mock

import pytest

from services.platforms.youtube_media import (
    YTDLP_FORMAT_720,
    YouTubeMediaService,
    get_video_stream,
    video_client_attempt_options,
)
from tests.conftest import FakeYoutubeDL

URL = "https://www.youtube.com/watch?v=synthetic01"


@pytest.fixture
def options(tmp_path, monkeypatch):
    cookie = tmp_path / "cookies.txt"
    cookie.write_text("# Netscape HTTP Cookie File\n")
    monkeypatch.setenv("YTDLP_YOUTUBE_PREFER_DEFAULT", "1")
    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", "")
    return {
        "cookiefile": str(cookie),
        "extractor_args": {
            "youtube": {"player_client": ["web"], "po_token": ["fake-token"], "formats": ["duplicate"],
                        "fetch_pot": ["auto"]},
            "youtubepot-bgutilhttp": {"base_url": ["http://provider.invalid:4416"]},
        },
        "remote_components": {"ejs:github"},
        "js_runtimes": {"deno": {}},
        "format": YTDLP_FORMAT_720,
        "outtmpl": str(tmp_path / "test.mp4"),
    }


def service(tmp_path, factory=lambda opts: FakeYoutubeDL(opts)):
    async def retry(fn, **kwargs):
        return await fn()
    return YouTubeMediaService(
        str(tmp_path), retry_async_operation_func=retry, youtube_dl_factory=factory,
    )


def test_default_first_preserves_configured_pot_fallback(options):
    original = copy.deepcopy(options)
    primary, fallback = video_client_attempt_options(options)
    assert primary["extractor_args"]["youtube"] == {"player_client": ["default"], "fetch_pot": ["never"]}
    assert "youtubepot-bgutilhttp" not in primary["extractor_args"]
    assert primary["cookiefile"] == options["cookiefile"]
    assert primary["remote_components"] == options["remote_components"]
    assert primary["format"] == options["format"]
    assert fallback == original
    assert options == original
    assert fallback is not options


@pytest.mark.parametrize("condition", ["opt_out", "no_cookie", "audio"])
def test_other_modes_keep_legacy_behavior(options, monkeypatch, condition):
    kwargs = {}
    if condition == "opt_out":
        monkeypatch.setenv("YTDLP_YOUTUBE_PREFER_DEFAULT", "0")
    elif condition == "no_cookie":
        options.pop("cookiefile")
    else:
        kwargs["prefer_default"] = False
    primary, fallback = video_client_attempt_options(options, **kwargs)
    assert primary is options
    assert fallback is None


def test_video_download_default_success_does_not_invoke_provider(tmp_path, options):
    s = service(tmp_path)
    s._run_ytdlp_download = Mock()
    s._run_ytdlp_download_with_fallbacks(URL, options)
    assert s._run_ytdlp_download.call_count == 1
    primary = s._run_ytdlp_download.call_args.args[1]
    assert primary["extractor_args"]["youtube"]["player_client"] == ["default"]
    assert primary["extractor_args"]["youtube"]["fetch_pot"] == ["never"]


def test_video_download_fallback_once_on_missing_formats(tmp_path, options):
    s = service(tmp_path)
    s._run_ytdlp_download = Mock(side_effect=[RuntimeError("Requested format is not available"), None])
    s._run_ytdlp_download_with_fallbacks(URL, options)
    first, second = [call.args[1] for call in s._run_ytdlp_download.call_args_list]
    assert first["extractor_args"]["youtube"]["player_client"] == ["default"]
    assert second == options


@pytest.mark.parametrize("error", [
    "Sign in to confirm you're not a bot.",
    "Private video; no video formats found",
    "HTTP Error 403: Forbidden",
    "Too many requests; requested format is not available",
    "Video unavailable",
])
def test_restricted_or_authentication_failure_is_not_retried(tmp_path, options, error):
    s = service(tmp_path)
    s._run_ytdlp_download = Mock(side_effect=RuntimeError(error))
    with pytest.raises(RuntimeError):
        s._run_ytdlp_download_with_fallbacks(URL, options)
    assert s._run_ytdlp_download.call_count == 1


def test_metadata_without_formats_uses_fallback_only_for_public_media(tmp_path, options):
    s = service(tmp_path)
    initial = {"id": "synthetic", "availability": "public",
               "formats": [{"vcodec": "none", "acodec": "none", "format_id": "sb0"}]}
    final = {"id": "synthetic", "availability": "public", "formats": [{"vcodec": "avc1", "height": 720}]}
    s._extract_info = Mock(side_effect=[initial, final])
    assert s._extract_info_with_fallbacks(URL, options) == final
    assert s._extract_info.call_args_list[0].args[1]["extractor_args"]["youtube"]["fetch_pot"] == ["never"]
    assert s._extract_info.call_args_list[1].args[1] == options


@pytest.mark.parametrize("availability", ["private", "needs_auth", "premium_only", None])
def test_metadata_refuses_retry_for_unknown_or_restricted_availability(tmp_path, options, availability):
    s = service(tmp_path)
    initial = {"id": "synthetic", "availability": availability, "formats": []}
    s._extract_info = Mock(return_value=initial)
    assert s._extract_info_with_fallbacks(URL, options) is None
    assert s._extract_info.call_count == 1


def test_progressive_360_does_not_override_available_720_merge():
    yt = {"webpage_url": URL, "formats": [
        {"height": 360, "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a"},
        {"height": 720, "ext": "mp4", "vcodec": "avc1", "acodec": "none"},
        {"ext": "m4a", "vcodec": "none", "acodec": "mp4a"},
    ]}
    assert get_video_stream(yt) is None
    assert get_video_stream(yt, max_height=360)["height"] == 360
    assert YTDLP_FORMAT_720.startswith("bestvideo*[height<=720]")


def test_progressive_is_used_if_no_higher_compatible_audio_pair():
    yt = {"webpage_url": URL, "formats": [
        {"height": 360, "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a"},
        {"height": "N/A", "ext": "mp4", "vcodec": "avc1", "acodec": "none"},
        {"height": 720, "ext": "webm", "vcodec": "vp9", "acodec": "none"},
    ]}
    assert get_video_stream(yt)["height"] == 360
