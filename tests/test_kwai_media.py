"""Regression tests for Kwai's public HTML video extraction (no network)."""

import importlib.util
from pathlib import Path

import pytest

# Isolate public-page extraction from the bot's mandatory runtime secrets
# and database services, so this test runs directly on a developer machine.
_SPEC = importlib.util.spec_from_file_location(
    "kwai_media",
    Path(__file__).resolve().parents[1] / "services/platforms/kwai_media.py",
)
assert _SPEC and _SPEC.loader
kwai_media = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(kwai_media)


@pytest.mark.parametrize("url", [
    "https://k.kwai.com/p/CMtEC74X",
    "https://s.kw.ai/p/CMtEC74X",
    "https://www.kwai.com/@gabyvalence/video/5200118832330956026",
    "https://m.kwai.com/@gabyvalence/photo/5200118832330956026",
])
def test_kwai_links_are_detected(url):
    assert kwai_media.is_kwai_url(url)


@pytest.mark.parametrize("url", [
    "https://fakekwai.com/video/123",
    "https://kwai.com.evil.example/video/123",
    "https://example.org/video/123",
])
def test_unrelated_links_are_not_detected(url):
    assert not kwai_media.is_kwai_url(url)


def test_prefers_og_video_over_an_unrelated_recommended_video():
    wanted = "https://aws-br-cdn.kwai.net/upic/wanted.mp4?tag=abc&v=1"
    unrelated = "https://aws-br-cdn.kwai.net/upic/other.mp4"
    page = (
        f'<meta property="og:video" content="{wanted.replace("&", "&amp;")}">'
        f'<script>{{"videoUrl":"{unrelated}"}}</script>'
    )
    assert kwai_media._extract_media_url(page) == wanted


def test_reads_escaped_video_url_with_signed_query():
    wanted = "https://aws-br-cdn.kwai.net/upic/clip.mp4?tag=abc&exp=123"
    escaped = wanted.replace("/", r"\u002F").replace("&", r"\u0026")
    page = '{"videoUrl":"' + escaped + '"}'
    assert kwai_media._extract_media_url(page) == wanted


def test_rejects_unlabelled_mp4_as_unverified_recommendation():
    wanted = "https://aws-br-cdn.kwai.net/upic/clip.mp4?tag=abc"
    assert kwai_media._extract_media_url(f"<script>const video = '{wanted}';</script>") is None


def test_rejects_external_hosts_and_images():
    assert kwai_media._extract_media_url(
        '<meta property="og:video" content="https://127.0.0.1/private.mp4">'
    ) is None
    assert kwai_media._extract_media_url(
        '{"videoUrl":"https://evil.example/content.mp4"}'
    ) is None
    assert kwai_media._extract_media_url(
        '{"videoUrl":"https://aws-br-cdn.kwai.net/upic/cover.webp"}'
    ) is None


SHORT = "https://k.kwai.com/p/CMtEC74X"
CANONICAL = "https://www.kwai.com/@gabyvalence/video/5200118832330956026"
TRACKED = CANONICAL + "?share_uid=123"
MEDIA = "https://aws-br-cdn.kwai.net/upic/wanted.mp4?tag=signed"


def _verified_page(media=MEDIA, post=CANONICAL):
    escaped = media.replace("&", "&amp;")
    return (
        f'<meta property="og:url" content="{post}">'
        '<meta property="og:description" content="Video de teste">'
        f'<meta property="og:video" content="{escaped}">'
    )


class FakeResponse:
    def __init__(self, url, body="", status=200, headers=None):
        self.url = url
        self.body = body
        self.status = status
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def text(self, **_kwargs):
        return self.body


def _mock_share(monkeypatch, body, *, location=TRACKED):
    requested_urls = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def get(self, url, **kwargs):
            requested_urls.append(url)
            if url == SHORT:
                assert kwargs["allow_redirects"] is False
                return FakeResponse(url, status=302, headers={"Location": location})
            assert url == CANONICAL
            return FakeResponse(CANONICAL, body)

    monkeypatch.setattr(
        kwai_media.aiohttp, "ClientSession", lambda **_kwargs: FakeSession()
    )
    # No network/browser calls are permitted by these fixtures.
    monkeypatch.setattr(kwai_media, "_fetch_kwai_chrome_page", lambda *_args: None)
    return requested_urls


def test_rejects_og_video_from_different_post():
    wrong_post = CANONICAL.replace("5200118832330956026", "5200118832330956027")
    assert kwai_media._extract_verified_media_url(
        _verified_page(post=wrong_post), CANONICAL
    ) is None


@pytest.mark.asyncio
async def test_short_share_redirect_uses_target_post_metadata(monkeypatch):
    requested = _mock_share(monkeypatch, _verified_page())
    result = await kwai_media.extract_kwai_video_page(SHORT)
    assert result == {
        "page_url": CANONICAL,
        "media_url": MEDIA,
        "title": "Video de teste",
        "author": "gabyvalence",
    }
    assert requested == [SHORT, CANONICAL]


@pytest.mark.asyncio
async def test_resolves_canonical_post_without_share_tracking(monkeypatch):
    requested = _mock_share(monkeypatch, _verified_page(), location=TRACKED)
    result = await kwai_media.extract_kwai_video_page(SHORT)
    assert result["media_url"] == MEDIA
    assert requested == [SHORT, CANONICAL]


@pytest.mark.asyncio
async def test_chrome_fallback_recovers_media_from_video_free_html(monkeypatch):
    requested = _mock_share(monkeypatch, "<html>app shell without MP4</html>")
    chrome_urls = []
    wanted = MEDIA + "&exp=123"

    def chrome_fetch(url):
        chrome_urls.append(url)
        return CANONICAL, _verified_page(wanted)

    monkeypatch.setattr(kwai_media, "_fetch_kwai_chrome_page", chrome_fetch)
    result = await kwai_media.extract_kwai_video_page(SHORT)
    assert result is not None
    assert result["media_url"] == wanted
    assert result["page_url"] == CANONICAL
    assert result["author"] == "gabyvalence"
    assert requested == [SHORT, CANONICAL]
    assert chrome_urls == [CANONICAL]


@pytest.mark.asyncio
async def test_chrome_fallback_rejects_untrusted_media_and_fails_closed(monkeypatch):
    # The sender's short link resolves to an identifiable post; a loopback
    # MP4 must still be rejected even when og:url identifies that post.
    _mock_share(monkeypatch, "Kwai app shell", location=CANONICAL)
    monkeypatch.setattr(
        kwai_media, "_fetch_kwai_chrome_page",
        lambda *_args: (CANONICAL, _verified_page("http://127.0.0.1/internal.mp4")),
    )

    assert await kwai_media.extract_kwai_video_page(CANONICAL) is None


@pytest.mark.asyncio
async def test_manual_share_resolver_does_not_contact_untrusted_redirect(monkeypatch):
    requested = _mock_share(monkeypatch, "", location="https://example.com/other")
    assert await kwai_media._kwai_resolve_share(SHORT) is None
    assert requested == [SHORT]
