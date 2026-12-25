from pathlib import Path

import pytest

from services.platforms.youtube_media import (
    YTDLP_FORMAT_720,
    YouTubeMediaService,
    build_ytdlp_youtube_options,
    is_missing_formats_error,
    with_fallback_player_clients,
)
from tests.conftest import FakeYoutubeDL


def _make_service(tmp_path: Path, *, youtube_dl_factory=None) -> YouTubeMediaService:
    async def passthrough_retry(operation, **_kwargs):
        return await operation()

    return YouTubeMediaService(
        str(tmp_path),
        retry_async_operation_func=passthrough_retry,
        youtube_dl_factory=youtube_dl_factory or (lambda options: FakeYoutubeDL(options)),
    )


@pytest.mark.asyncio
async def test_download_with_ytdlp_resolves_postprocessed_extension(tmp_path):
    service = _make_service(
        tmp_path,
        youtube_dl_factory=lambda options: FakeYoutubeDL(options, ext="mkv", payload=b"video-bytes"),
    )

    resolved_path = await service.download_with_ytdlp(
        "https://youtube.com/watch?v=abc123",
        "video.mp4",
    )

    assert resolved_path == str(tmp_path / "video.mkv")
    assert Path(resolved_path).read_bytes() == b"video-bytes"


@pytest.mark.asyncio
async def test_download_with_ytdlp_metrics_resolves_postprocessed_extension(tmp_path):
    service = _make_service(
        tmp_path,
        youtube_dl_factory=lambda options: FakeYoutubeDL(options, ext="mkv", payload=b"video-bytes"),
    )

    metrics = await service.download_with_ytdlp_metrics(
        "https://youtube.com/watch?v=abc123",
        "video.mp4",
        "bestvideo+bestaudio/best",
        "youtube_video",
    )

    assert metrics is not None
    assert metrics.path == str(tmp_path / "video.mkv")
    assert metrics.size == len(b"video-bytes")


def test_ytdlp_format_720_prefers_progressive_and_falls_back_to_merge():
    assert "acodec!=none" in YTDLP_FORMAT_720
    assert "bestvideo[height<=720]" in YTDLP_FORMAT_720
    assert "bestaudio" in YTDLP_FORMAT_720
    assert all("[height<=720]" in part for part in YTDLP_FORMAT_720.split("/"))


def test_get_youtube_video_uses_single_video_metadata_options(tmp_path):
    captured = {}

    class CapturingYoutubeDL(FakeYoutubeDL):
        def extract_info(self, url, download):
            captured["options"] = self.options
            captured["download"] = download
            return super().extract_info(url, download)

    service = _make_service(tmp_path, youtube_dl_factory=lambda options: CapturingYoutubeDL(options))

    info = service.get_youtube_video("https://music.youtube.com/watch?v=abc123&list=RDAMVMdemo")

    assert info is not None
    assert captured["download"] is False
    assert captured["options"]["noplaylist"] is True
    assert captured["options"]["skip_download"] is True
    assert captured["options"]["ignore_no_formats_error"] is True


def test_search_youtube_track_resolves_first_result(tmp_path):
    calls = []

    class SearchYoutubeDL:
        def __init__(self, options):
            calls.append(options)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, url, download):
            if url.startswith("ytsearch1:"):
                return {"entries": [{"id": "abcdefghijk"}]}
            return {
                "id": "abcdefghijk",
                "title": "Track Name",
                "webpage_url": url,
                "formats": [],
            }

    service = _make_service(tmp_path, youtube_dl_factory=SearchYoutubeDL)

    result = service.search_youtube_track("Artist - Track Name")

    assert result["webpage_url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert calls[0]["extract_flat"] == "in_playlist"
    assert calls[0]["playlistend"] == 1


def test_build_ytdlp_youtube_options_includes_optional_access_env(monkeypatch, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FILE", str(cookies))
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", "firefox:Profile 1")
    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT", "web,android")
    monkeypatch.setenv("YTDLP_YOUTUBE_PO_TOKEN", "web.gvs+token")
    monkeypatch.setenv("YTDLP_YOUTUBE_REMOTE_COMPONENTS", "ejs:github,ejs:npm")
    monkeypatch.setenv(
        "YTDLP_YOUTUBE_JS_RUNTIMES", "deno:/opt/deno/bin/deno,node"
    )
    monkeypatch.setenv("YTDLP_YOUTUBE_SLEEP_REQUESTS_SECONDS", "0.25")

    options = build_ytdlp_youtube_options(skip_download=True)

    # The browser jar wins: the file is only used when no browser is configured
    # (or when YTDLP_YOUTUBE_COOKIES_MERGE opts into merging both).
    assert "cookiefile" not in options
    assert options["cookiesfrombrowser"] == ("firefox", "Profile 1", None, None)
    assert options["extractor_args"]["youtube"]["player_client"] == ["web", "android"]
    assert options["extractor_args"]["youtube"]["po_token"] == ["web.gvs+token"]
    assert options["remote_components"] == {"ejs:github", "ejs:npm"}
    assert options["js_runtimes"] == {
        "deno": {"path": "/opt/deno/bin/deno"},
        "node": {},
    }
    assert options["sleep_interval_requests"] == 0.25
    assert options["skip_download"] is True


def test_build_ytdlp_youtube_options_enables_node_fallback_by_default(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_JS_RUNTIMES", raising=False)

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["js_runtimes"] == {"deno": {}, "node": {}}


def test_build_ytdlp_youtube_options_uses_default_cookies_file(monkeypatch, tmp_path):
    cookies_dir = tmp_path / "cookies"
    cookies_dir.mkdir()
    (cookies_dir / "youtube.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("services.platforms.youtube_media.DEFAULT_YOUTUBE_COOKIES_FILE", str(tmp_path / "cookies" / "youtube.txt"))
    monkeypatch.setattr("services.platforms.youtube_media.firefox_ytdlp_options", lambda _: {})
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FILE", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", raising=False)

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["cookiefile"] == str(cookies_dir / "youtube.txt")


def test_build_ytdlp_youtube_options_skips_missing_default_cookies_file(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("services.platforms.youtube_media.DEFAULT_YOUTUBE_COOKIES_FILE", str(tmp_path / "cookies" / "youtube.txt"))
    monkeypatch.setattr("services.platforms.youtube_media.firefox_ytdlp_options", lambda _: {})
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FILE", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", raising=False)

    options = build_ytdlp_youtube_options(skip_download=True)

    assert "cookiefile" not in options


def test_build_ytdlp_youtube_options_does_not_force_player_clients(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PO_TOKEN", raising=False)

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["extractor_args"] == {}


def test_with_fallback_player_clients_uses_pot_free_clients(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", raising=False)
    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT", "web")
    options = build_ytdlp_youtube_options(skip_download=True)

    fallback = with_fallback_player_clients(options)

    assert fallback["extractor_args"]["youtube"]["player_client"] == ["tv_samsung", "visionos"]
    # The primary options must never be mutated: they are retried as-is elsewhere.
    assert options["extractor_args"]["youtube"]["player_client"] == ["web"]


def test_with_fallback_player_clients_can_be_disabled(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PO_TOKEN", raising=False)
    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", "")

    options = build_ytdlp_youtube_options(skip_download=True)

    assert with_fallback_player_clients(options) is None


def test_is_missing_formats_error_matches_storyboard_only_extraction():
    assert is_missing_formats_error(
        Exception("ERROR: [youtube] DhmxUZF9zCI: Requested format is not available")
    )
    assert is_missing_formats_error("No video formats found!")
    assert not is_missing_formats_error(Exception("Video unavailable"))


@pytest.mark.asyncio
async def test_download_with_ytdlp_metrics_retries_with_fallback_clients(tmp_path, monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", raising=False)
    seen_clients: list[list[str]] = []

    class FailingPrimaryYoutubeDL(FakeYoutubeDL):
        def download(self, urls):
            raise RuntimeError("ERROR: [youtube] abc123: Requested format is not available")

    def failing_factory(options):
        clients = options.get("extractor_args", {}).get("youtube", {}).get("player_client") or []
        seen_clients.append(list(clients))
        if not clients:
            return FailingPrimaryYoutubeDL(options)
        return FakeYoutubeDL(options, payload=b"fallback-bytes")

    service = _make_service(tmp_path, youtube_dl_factory=failing_factory)

    metrics = await service.download_with_ytdlp_metrics(
        "https://youtube.com/shorts/abc123",
        "video.mp4",
        "bestvideo+bestaudio/best",
        "youtube_video",
    )

    assert metrics is not None
    assert Path(metrics.path).read_bytes() == b"fallback-bytes"
    assert seen_clients[0] == []
    assert seen_clients[1] == ["tv_samsung", "visionos"]


@pytest.mark.asyncio
async def test_download_with_ytdlp_does_not_retry_for_unavailable_video(tmp_path, monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", raising=False)
    attempts: list[int] = []

    class UnavailableYoutubeDL(FakeYoutubeDL):
        def download(self, urls):
            attempts.append(1)
            raise RuntimeError("ERROR: [youtube] abc123: Video unavailable")

    service = _make_service(tmp_path, youtube_dl_factory=lambda options: UnavailableYoutubeDL(options))

    result = await service.download_with_ytdlp("https://youtube.com/watch?v=abc123", "video.mp4")

    assert result is None
    assert len(attempts) == 1


def test_build_ytdlp_youtube_options_chrome_browser_wins_over_cookie_file(monkeypatch, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FILE", str(cookies))
    monkeypatch.setenv(
        "YTDLP_YOUTUBE_COOKIES_FROM_BROWSER",
        "chrome:/home/firefoxbot/.config/google-chrome/Default",
    )

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["cookiesfrombrowser"] == (
        "chrome",
        "/home/firefoxbot/.config/google-chrome/Default",
        None,
        None,
    )
    assert "cookiefile" not in options


def test_build_ytdlp_youtube_options_prefers_browser_cookies_over_cookie_file(monkeypatch, tmp_path):
    """Merging a live browser jar with an exported file breaks the YouTube session."""
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FILE", str(cookies))
    monkeypatch.setenv(
        "YTDLP_YOUTUBE_COOKIES_FROM_BROWSER",
        "firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release",
    )
    monkeypatch.delenv("YTDLP_YOUTUBE_COOKIES_MERGE", raising=False)

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["cookiesfrombrowser"] == (
        "firefox",
        "/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release",
        None,
        None,
    )
    assert "cookiefile" not in options


def test_build_ytdlp_youtube_options_can_merge_cookie_file_on_request(monkeypatch, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FILE", str(cookies))
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", "firefox:/tmp/profile")
    monkeypatch.setenv("YTDLP_YOUTUBE_COOKIES_MERGE", "1")

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["cookiefile"] == str(cookies)
    assert options["cookiesfrombrowser"] == ("firefox", "/tmp/profile", None, None)


def test_get_youtube_video_retries_when_metadata_has_no_streams(tmp_path, monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", raising=False)
    seen_clients: list[list[str]] = []

    class StoryboardOnlyYoutubeDL(FakeYoutubeDL):
        def extract_info(self, url, download):
            return {
                "id": "abc123",
                "title": "Storyboards only",
                "webpage_url": url,
                # Real YouTube storyboards: vcodec/acodec "none", protocol mhtml.
                "formats": [
                    {"format_id": "sb0", "ext": "mhtml", "protocol": "mhtml", "vcodec": "none", "acodec": "none"}
                ],
            }

    def factory(options):
        clients = options.get("extractor_args", {}).get("youtube", {}).get("player_client") or []
        seen_clients.append(list(clients))
        if not clients:
            return StoryboardOnlyYoutubeDL(options)
        return FakeYoutubeDL(
            options,
            extract_info_result={
                "id": "abc123",
                "title": "Recovered",
                "webpage_url": "https://youtube.com/shorts/abc123",
                "formats": [{"format_id": "18", "vcodec": "avc1", "acodec": "mp4a", "height": 360}],
            },
        )

    service = _make_service(tmp_path, youtube_dl_factory=factory)

    info = service.get_youtube_video("https://youtube.com/shorts/abc123")

    assert info["title"] == "Recovered"
    assert seen_clients == [[], ["tv_samsung", "visionos"]]


def test_get_youtube_video_keeps_first_result_when_fallback_is_also_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS", raising=False)

    class StoryboardOnlyYoutubeDL(FakeYoutubeDL):
        def extract_info(self, url, download):
            return {
                "id": "abc123",
                "title": "Storyboards only",
                "webpage_url": url,
                # Real YouTube storyboards: vcodec/acodec "none", protocol mhtml.
                "formats": [
                    {"format_id": "sb0", "ext": "mhtml", "protocol": "mhtml", "vcodec": "none", "acodec": "none"}
                ],
            }

    service = _make_service(tmp_path, youtube_dl_factory=lambda options: StoryboardOnlyYoutubeDL(options))

    info = service.get_youtube_video("https://youtube.com/shorts/abc123")

    assert info["title"] == "Storyboards only"


def test_build_ytdlp_youtube_options_passes_the_pot_provider_url(monkeypatch):
    monkeypatch.delenv("YTDLP_YOUTUBE_PLAYER_CLIENT", raising=False)
    monkeypatch.setenv("YTDLP_YOUTUBE_POT_BASE_URL", "http://127.0.0.1:4417")

    options = build_ytdlp_youtube_options(skip_download=True)

    assert options["extractor_args"] == {
        "youtubepot-bgutilhttp": {"base_url": ["http://127.0.0.1:4417"]}
    }


def test_build_options_reads_extra_extractor_args(monkeypatch):
    monkeypatch.setenv("YTDLP_YOUTUBE_EXTRACTOR_ARGS", "formats=duplicate;player-client=web")

    options = build_ytdlp_youtube_options()

    assert options["extractor_args"]["youtube"] == {
        "formats": ["duplicate"],
        "player_client": ["web"],
    }


def test_extra_extractor_args_override_the_player_client_variable(monkeypatch):
    monkeypatch.setenv("YTDLP_YOUTUBE_PLAYER_CLIENT", "default")
    monkeypatch.setenv("YTDLP_YOUTUBE_EXTRACTOR_ARGS", "player_client=web,mweb")

    options = build_ytdlp_youtube_options()

    assert options["extractor_args"]["youtube"]["player_client"] == ["web", "mweb"]
