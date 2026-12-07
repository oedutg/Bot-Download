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


def test_does_not_select_an_unlabelled_mp4_from_the_page():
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
CDN = "https://aws-br-cdn.kwai.net/upic/clip.mp4?tag=signed&exp=123"


def _metadata(page_url=CANONICAL, media_url=CDN):
    import html
    return (
        f'<meta property="og:url" content="{html.escape(page_url)}">'
        f'<meta property="og:video" content="{html.escape(media_url)}">'
        '<meta property="og:description" content="Video de teste">'
    )


def _mock_pages(monkeypatch, routes):
    requested = []

    class FakeResponse:
        def __init__(self, status, body, location):
            self.status = status
            self.body = body
            self.headers = {"Location": location} if location else {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def text(self, **_kwargs):
            return self.body

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def get(self, url, **kwargs):
            assert kwargs["allow_redirects"] is False
            requested.append(url)
            return FakeResponse(*routes[url])

    monkeypatch.setattr(kwai_media.aiohttp, "ClientSession", lambda **_kwargs: FakeSession())
    return requested


@pytest.mark.asyncio
@pytest.mark.parametrize("short", [SHORT, SHORT.replace("k.kwai.com", "s.kw.ai")])
async def test_short_share_redirect_uses_verified_target_post_metadata(monkeypatch, short):
    requested = _mock_pages(monkeypatch, {
        short: (302, "", CANONICAL),
        CANONICAL: (200, _metadata(), None),
    })
    result = await kwai_media.extract_kwai_video_page(short)
    assert result == {
        "page_url": CANONICAL,
        "media_url": CDN,
        "title": "Video de teste",
        "author": "gabyvalence",
    }
    assert requested == [short, CANONICAL]


@pytest.mark.asyncio
async def test_retries_canonical_post_when_short_share_returns_empty_tracked_page(monkeypatch):
    tracked = CANONICAL + "?sharePage=photo&share_uid=1234"
    requested = _mock_pages(monkeypatch, {
        SHORT: (302, "", tracked),
        tracked: (200, "<html>Loading...</html>", None),
        CANONICAL: (200, _metadata(), None),
    })
    result = await kwai_media.extract_kwai_video_page(SHORT)
    assert result["media_url"] == CDN
    assert requested == [SHORT, tracked, CANONICAL]


@pytest.mark.asyncio
@pytest.mark.parametrize("matching", [True, False])
async def test_chrome_fallback_requires_matching_post_metadata(monkeypatch, matching):
    from unittest.mock import Mock

    requested = _mock_pages(monkeypatch, {
        SHORT: (302, "", CANONICAL),
        CANONICAL: (200, "<html>app shell without MP4</html>", None),
    })
    og_url = CANONICAL if matching else CANONICAL.replace("5200118832330956026", "5200118832330956000")
    chrome = Mock(return_value=(CANONICAL, _metadata(page_url=og_url)))
    monkeypatch.setattr(kwai_media, "_fetch_kwai_chrome_page", chrome)

    result = await kwai_media.extract_kwai_video_page(SHORT)
    if matching:
        assert result["media_url"] == CDN
        assert result["page_url"] == CANONICAL
    else:
        assert result is None
    assert requested == [SHORT, CANONICAL]
    chrome.assert_called_once_with(CANONICAL)


@pytest.mark.asyncio
async def test_chrome_fallback_rejects_untrusted_media_and_fails_closed(monkeypatch):
    requested = _mock_pages(monkeypatch, {
        SHORT: (302, "", CANONICAL),
        CANONICAL: (200, "Kwai app shell", None),
    })
    monkeypatch.setattr(
        kwai_media, "_fetch_kwai_chrome_page",
        lambda *_: (CANONICAL, _metadata(media_url="https://media.example.invalid/clip.mp4")),
    )
    assert await kwai_media.extract_kwai_video_page(SHORT) is None
    assert requested == [SHORT, CANONICAL]


@pytest.mark.asyncio
@pytest.mark.parametrize(("entry", "location"), [
    (SHORT, "https://example.invalid/page"),
    (SHORT, "http://www.kwai.com/@gabyvalence/video/5200118832330956026"),
    (CANONICAL, "/@gabyvalence/video/5200118832330956000"),
])
async def test_untrusted_redirect_stops_before_other_fetch_paths(monkeypatch, entry, location):
    from unittest.mock import Mock

    requested = _mock_pages(monkeypatch, {entry: (302, "", location)})
    chrome = Mock()
    profile = Mock()
    monkeypatch.setattr(kwai_media, "_fetch_kwai_chrome_page", chrome)
    monkeypatch.setattr(kwai_media, "_fetch_kwai_firefox_page", profile)
    assert await kwai_media.extract_kwai_video_page(entry, firefox_profile="/unused/test") is None
    assert requested == [entry]
    chrome.assert_not_called()
    profile.assert_not_called()


def test_chrome_fetch_checks_each_redirect_before_requesting_it(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from curl_cffi import requests

    get = Mock(side_effect=[
        SimpleNamespace(status_code=302, headers={"Location": CANONICAL}),
        SimpleNamespace(status_code=302, headers={"Location": "https://example.invalid/page"}),
    ])
    monkeypatch.setattr(requests, "get", get)
    assert kwai_media._fetch_kwai_chrome_page(SHORT) is None
    assert [call.args[0] for call in get.call_args_list] == [SHORT, CANONICAL]
    assert all(call.kwargs["allow_redirects"] is False for call in get.call_args_list)


@pytest.mark.asyncio
async def test_shop_share_uses_outer_post_id_instead_of_product_media(monkeypatch):
    from urllib.parse import urlencode

    ident = CANONICAL.rsplit("/", 1)[-1]
    shop = "https://m-shop.kwai.com/krn-web/detail?" + urlencode([
        ("share_item_type", "goods_video_distribute"),
        ("share_item_info", ident),
        ("authorKwaiId", "gabyvalence"),
        ("photoId", "5200118832330956000"),
        ("photoId", ident),
    ])
    requested = _mock_pages(monkeypatch, {
        SHORT: (302, "", shop),
        shop: (200, "shop landing page", None),
        CANONICAL: (200, _metadata(), None),
    })
    result = await kwai_media.extract_kwai_video_page(SHORT)
    assert result["page_url"] == CANONICAL
    assert result["media_url"] == CDN
    assert requested == [SHORT, shop, CANONICAL]
