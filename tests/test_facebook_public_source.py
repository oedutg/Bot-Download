import json
from unittest.mock import AsyncMock

import pytest

from services.platforms import facebook_media, facebook_public, universal_extractor

POST = "https://www.facebook.com/example/posts/pfbidRequest123/"
REEL = "https://www.facebook.com/reel/87654/"
IMG = "https://scontent.example.fbcdn.net/p.jpg"
MP4 = "https://video.example.fbcdn.net/r.mp4"


def album():
    return {
        "id": "54321", "url": POST, "message": "Complete post text",
        "media": [
            {"type": "photo", "id": "111", "url": IMG},
            {"type": "photo", "id": "222", "url": IMG},
            {"type": "video", "id": "87654", "url": IMG, "video_url": MP4},
            {"type": "video", "id": "98765", "url": IMG, "video_url": None},
        ],
        "link_preview": {"url": "https://unrelated.example", "thumbnail_url": IMG},
    }


def test_matching_post_mixed_album_uses_video_file_not_thumbnail_and_preserves_caption():
    result = facebook_public.parse_public_post(album(), POST)
    assert [(v.kind, v.urls) for v in result.items] == [
        ("photo", (IMG,)), ("photo", (IMG,)), ("video", (MP4,)),
    ]
    assert result.expected == 4
    assert result.caption == "Complete post text"


def test_unrelated_post_is_rejected():
    assert facebook_public.parse_public_post(album(), POST.replace("Request", "Wrong")) is None


def test_direct_photo_uses_exact_id_and_does_not_inherit_album_caption():
    result = facebook_public.parse_public_post(album(), "https://www.facebook.com/photo/?fbid=222")
    assert len(result.items) == 1 and not result.caption
    assert facebook_public.parse_public_post(album(), "https://www.facebook.com/photo/?fbid=333") is None


@pytest.mark.parametrize("clip", [REEL, "https://www.facebook.com/watch/?v=87654"])
def test_reels_and_videos_match_id_and_keep_original_caption(clip):
    data = {"id": "87654", "url": REEL, "caption": "Original reel caption",
            "video": {"hd_url": MP4, "duration": 20.5}}
    result = facebook_public.parse_public_post(data, clip)
    assert [v.urls for v in result.items] == [(MP4,)]
    assert result.caption == data["caption"]
    assert result.items[0].duration == 20
    data["id"] = "98765"
    assert facebook_public.parse_public_post(data, clip) is None


@pytest.mark.parametrize("bad", [
    "https://private.example/p.jpg",
    "https://fakefbcdn.net/p.jpg",
    "http://scontent.example.fbcdn.net/p.jpg",
    "https://scontent.example.fbcdn.net@127.0.0.1/p.jpg",
    "https://scontent.example.fbcdn.net:444/p.jpg",
])
def test_cdn_allowlist(bad):
    assert not facebook_public._cdn(bad)


def test_does_not_submit_group_links_or_tracking():
    assert facebook_public._target("https://www.facebook.com/groups/123/posts/456/") is None
    assert facebook_public._target(POST + "?mibextid=private")[-1] == POST


@pytest.mark.asyncio
async def test_enabled_public_route_never_uses_browser_or_falls_through(monkeypatch, tmp_path):
    monkeypatch.setenv("FACEBOOK_PUBLIC_SOURCE", "igramapi")
    public = AsyncMock(return_value=None)
    gallery = AsyncMock()
    yt = AsyncMock()
    monkeypatch.setattr(facebook_public, "download_public_post", public)
    monkeypatch.setattr(universal_extractor, "_download_with_gallery_dl", gallery)
    monkeypatch.setattr(universal_extractor, "_download_with_ytdlp", yt)
    assert await facebook_media.download_facebook_media(
        POST, output_dir=str(tmp_path), post_id="id", facebook_browser_profile="never-use",
    ) is None
    public.assert_awaited_once_with(POST, str(tmp_path), "id", None)
    yt.assert_not_called()
    gallery.assert_not_called()


@pytest.mark.asyncio
async def test_entry_point_streams_album_without_cookies(tmp_path, monkeypatch):
    class Content:
        def __init__(self, raw):
            self.raw = raw

        async def readexactly(self, n):
            first, self.raw = self.raw[:n], self.raw[n:]
            return first

        async def iter_chunked(self, n):
            for i in range(0, len(self.raw), n):
                yield self.raw[i:i + n]

    class Response:
        status = 200

        def __init__(self, raw, mime):
            self.content_type = mime
            self.content_length = len(raw)
            self.content = Content(raw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class Session:
        def __init__(self, **options):
            assert isinstance(options["cookie_jar"], facebook_public.aiohttp.DummyCookieJar)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def get(self, target, *, allow_redirects, headers=None, params=None):
            assert not allow_redirects
            if target == f"{facebook_public._API}/posts":
                assert params == {"url": POST}
                assert headers["Authorization"] == "Bearer sample-token"
                return Response(json.dumps(album()).encode(), "application/json")
            assert headers is None and params is None
            if target == IMG:
                return Response(b"\xff\xd8\xff" + b"p" * 50, "image/jpeg")
            assert target == MP4
            return Response(b"\0\0\0\x20ftyp" + b"v" * 50, "video/mp4")

    monkeypatch.setenv("FACEBOOK_PUBLIC_SOURCE", "igramapi")
    monkeypatch.setenv("IGRAMAPI_API_KEY", "sample-token")
    monkeypatch.setattr(facebook_public.aiohttp, "ClientSession", Session)
    result = await facebook_media.download_facebook_media(POST + "?tracking=no",
                                                         output_dir=str(tmp_path))
    assert result.facebook_expected == 4
    assert result.description == "Complete post text"
    assert [x.type for x in result.media_list] == ["photo", "photo", "video"]
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".jpg", ".jpg", ".mp4"]


@pytest.mark.asyncio
async def test_handler_sends_partial_notice_and_full_caption_file():
    from handlers.facebook import send_public_facebook_details
    from types import SimpleNamespace

    message = SimpleNamespace(answer=AsyncMock(), answer_document=AsyncMock())
    result = SimpleNamespace(
        facebook_public=True, facebook_expected=7,
        media_list=[None] * 5, description="á" * 1982,
    )
    await send_public_facebook_details(message, result, "on", "pt")
    assert "5 de 7" in message.answer.await_args.args[0]
    file = message.answer_document.await_args.args[0]
    assert file.filename == "caption.txt"
    assert file.data.decode() == result.description
