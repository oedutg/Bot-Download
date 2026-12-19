import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from services.platforms import reddit_native as native, reddit_download as adapter, reddit_media as legacy
from services.platforms.reddit_text import text_post, message_chunks

POST = {"id": "abc123", "title": "Title", "author": "test"}
URL = "https://www.reddit.com/r/test/comments/abc123/title/"
SOURCE = {"url": "https://v.redd.it/abc/playlist.mpd", "expects_audio": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("streams,expected", [(["video", "audio"], True), (["video"], False)])
async def test_native_video_download_and_probe(monkeypatch, tmp_path, streams, expected):
    async def run(command, timeout):
        if command[0] != "ffprobe":
            (tmp_path / "reddit_native.mp4").write_bytes(b"video")
            (tmp_path / "reddit_native.part").touch()
            assert "--ignore-config" in command and "--cookies" not in command
            return 0, b"", b""
        return 0, json.dumps({"streams": [{"codec_type": kind} for kind in streams]}).encode(), b""
    monkeypatch.setattr(native, "_run", AsyncMock(side_effect=run))
    result = await native.download_native_video(POST, dict(SOURCE, expects_audio=expected), tmp_path, 100)
    assert result.media_list[0].has_audio is expected
    assert Path(result.media_list[0].url).exists()
    assert not (tmp_path / "reddit_native.part").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("download,probe,content,error", [
    ((1, b"", b"HTTP 403"), None, b"video", "native_video_http_403"),
    ((1, b"", b"impersonate not available"), None, b"video", "native_video_transport_unavailable"),
    ((1, b"", b"error"), None, b"video", "native_video_download_failed"),
    ((0, b"", b""), None, b"", "native_video_missing_or_oversized"),
    ((0, b"", b""), (1, b"", b""), b"video", "native_video_probe_failed"),
    ((0, b"", b""), (0, b"invalid", b""), b"video", "native_video_probe_invalid"),
    ((0, b"", b""), (0, b'{"streams":[{"codec_type":"audio"}]}', b""), b"video", "native_video_no_video_track"),
    ((0, b"", b""), (0, b'{"streams":[{"codec_type":"video"}]}', b""), b"video", "native_video_missing_audio"),
])
async def test_native_video_errors_remove_partial_files(monkeypatch, tmp_path, download, probe, content, error):
    async def run(command, timeout):
        if command[0] == "ffprobe":
            return probe
        (tmp_path / "reddit_native.mp4").write_bytes(content)
        return download
    monkeypatch.setattr(native, "_run", AsyncMock(side_effect=run))
    with pytest.raises(native.RedditVideoError, match=error):
        await native.download_native_video(POST, SOURCE, tmp_path, 100)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_native_video_rejects_external_source(tmp_path):
    with pytest.raises(native.RedditVideoError, match="invalid_source"):
        await native.download_native_video(POST, {"url": "https://external.invalid/video.mp4"}, tmp_path, 100)


@pytest.mark.parametrize("post,expected", [
    ({"title": "Title", "selftext": "Body", "is_self": True}, "Title\n\nBody"),
    ({"title": "Title", "selftext": "Title", "is_self": True}, "Title"),
    ({"title": "Title", "post_hint": "link", "url": "https://article.invalid/page"}, "Title\n\nhttps://article.invalid/page"),
    ({"title": "Title", "post_hint": "link", "url": "https://www.youtube.com/watch?v=abc"}, None),
    ({"title": "Title", "post_hint": "link", "url": "https://example.invalid/video.mp4"}, None),
    ({"title": "Title", "post_hint": "image"}, None),
    ({"title": "Title", "selftext": "[removed]", "is_self": True}, None),
    ({"title": "Title", "removed_by_category": "moderator"}, None),
    ({"is_self": True}, None),
    ({"title": "Title", "url": "https://user@example.invalid/"}, None),
])
def test_text_post_filters_media_and_preserves_article(post, expected):
    result = text_post(post)
    assert (result.text if result else None) == expected


def test_message_chunks_respect_telegram_utf16_limits():
    text = "a" * 4095 + "🎵" + "b" * 4097
    chunks = list(message_chunks(text))
    assert "".join(chunks) == text
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 4096 for chunk in chunks)
    assert len(chunks) == 3


@pytest.fixture
def fake_adapter(monkeypatch, tmp_path):
    path = tmp_path / "media.mp4"
    path.write_bytes(b"video")
    for name in ("download_reddit_gallery", "download_native_video", "download_universal_media"):
        monkeypatch.setattr(adapter, name, AsyncMock(return_value=NS(media_list=[NS(url=str(path), type="video", has_audio=True)])))
    monkeypatch.setattr(adapter, "firefox_profile", lambda _: None)
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("status,post,expected_fn,kind", [
    ("ok", {"url": "https://i.redd.it/example.jpg"}, "download_reddit_gallery", "photo"),
    ("ok", {"secure_media": {"reddit_video": {"dash_url": SOURCE["url"]}}}, "download_native_video", "video"),
    ("ok", {"url": "https://example.invalid/article"}, "download_universal_media", None),
    ("direct", {}, "download_universal_media", "photo"),
])
async def test_adapter_routes_media_by_verified_metadata(monkeypatch, tmp_path, fake_adapter, status, post, expected_fn, kind):
    monkeypatch.setattr(adapter, "fetch_reddit_post", AsyncMock(return_value={"status": status, "post": {**POST, **post}, "canonical": URL}))
    callback = AsyncMock()
    result = await adapter.download_reddit_media(URL, output_dir=str(tmp_path), max_file_size=100, on_kind=callback)
    assert result.media_list[0].url == str(fake_adapter)
    getattr(adapter, expected_fn).assert_awaited_once()
    if kind:
        callback.assert_awaited_once_with(kind, 1)
    else:
        callback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("info", [{"status": "blocked", "http": 403}, {"status": "blocked"}, {"status": "timeout"}, {"status": "failed", "http": 500}])
async def test_adapter_does_not_retry_known_rejection(monkeypatch, tmp_path, fake_adapter, info):
    monkeypatch.setattr(adapter, "fetch_reddit_post", AsyncMock(return_value=info))
    assert await adapter.download_reddit_media(URL, output_dir=str(tmp_path), max_file_size=100) is None
    adapter.download_universal_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_adapter_text_only_and_external_path_rejected(monkeypatch, tmp_path, fake_adapter):
    monkeypatch.setattr(adapter, "fetch_reddit_post", AsyncMock(return_value={"status": "ok", "post": {**POST, "is_self": True}, "canonical": URL}))
    assert (await adapter.download_reddit_media(URL, output_dir=str(tmp_path), max_file_size=100, allow_text=True)).text == "Title"
    monkeypatch.setattr(adapter, "download_universal_media", AsyncMock(return_value=NS(media_list=[NS(url="/etc/passwd", type="photo")])))
    with pytest.raises(ValueError, match="external"):
        await adapter.download_reddit_media(URL, output_dir=str(tmp_path), max_file_size=100)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    [[2, {"title": "Post", "author": "Author"}], [3, "https://i.redd.it/a.jpg", {"extension": "jpg"}], [3, "https://v.redd.it/b.mp4", {"extension": "mp4"}]],
    [{"title": "Post", "author": "Author", "url": "https://i.redd.it/a.jpg"}, {"url": "https://v.redd.it/b.mp4"}],
])
async def test_legacy_gallery_download_metadata(monkeypatch, payload):
    monkeypatch.setattr(legacy, "_resolve_reddit_url", AsyncMock(return_value=URL))
    monkeypatch.setattr(legacy, "firefox_cookie_args", lambda *args: [])
    process = NS(returncode=0, communicate=AsyncMock(return_value=(json.dumps(payload).encode(), b"")))
    monkeypatch.setattr(legacy.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    result = await legacy._fetch_reddit_with_gallery_dl(URL)
    assert result.id == "abc123" and result.author == "Author"
    assert [item.type for item in result.media_list] == ["photo", "video"]


@pytest.mark.asyncio
async def test_legacy_cobalt_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(legacy, "_fetch_reddit_with_gallery_dl", AsyncMock(return_value=None))
    monkeypatch.setattr(legacy, "_resolve_reddit_url", AsyncMock(return_value=URL))
    fetch = AsyncMock(return_value={"status": "tunnel", "url": "https://cdn.invalid/a.mp4"})
    service = legacy.RedditMediaService(str(tmp_path), cobalt_api_url="https://cobalt.invalid",
        cobalt_api_key="test", fetch_cobalt_data_func=fetch, retry_async_operation_func=AsyncMock())
    result = await service.fetch_data(URL)
    assert result.media_list[0].url == "https://cdn.invalid/a.mp4"
