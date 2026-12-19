import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import twitter, twitter_inline
from handlers.deps import HandlerDependencies
from services.inline.album_links import get_inline_album_request
from services.inline.video_requests import create_inline_video_request
from services.platforms import twitter_media as service

URL = "https://x.com/user/status/123456"
SETTINGS = {"captions": "on", "delete_message": "off", "info_buttons": "off",
            "url_button": "off", "audio_button": "off"}


def item(kind, url, thumb=None):
    return service.TwitterMediaItem(url=url, type=kind, thumb=thumb)


def result(*items):
    return service.TwitterMediaResult("123456", "caption", "author", 1, 2, 3, list(items))


@pytest.mark.parametrize("url,expected", [(URL, "123456"), ("https://twitter.com/user/status/7?x=1", "7"), ("https://t.co/abc123", None), ("not a link", None)])
def test_extract_tweet_id(url, expected):
    assert service._extract_tweet_id(url) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("media_payload", [
    {"all": [{"type": "photo", "url": "https://cdn.invalid/a.jpg"}, {"type": "video", "url": "https://cdn.invalid/b.mp4"}]},
    {"photos": [{"type": "photo", "url": "https://cdn.invalid/a.jpg"}], "videos": [{"type": "video", "url": "https://cdn.invalid/b.mp4"}]},
])
async def test_fxtwitter_downloads_all_media_into_request_directory(monkeypatch, tmp_path, media_payload):
    response = AsyncMock()
    response.status = 200
    response.json.return_value = {"tweet": {"text": "caption", "media": media_payload}}
    request = AsyncMock()
    request.__aenter__.return_value = response
    session = Mock()
    session.get.return_value = request
    client = AsyncMock()
    client.__aenter__.return_value = session
    monkeypatch.setattr(service.aiohttp, "ClientSession", Mock(return_value=client))
    async def spawn(*args, **kwargs):
        assert args[0] == "curl"
        Path(args[-1]).write_bytes(b"media")
        return SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"")), returncode=0)
    monkeypatch.setattr(service.asyncio, "create_subprocess_exec", AsyncMock(side_effect=spawn))
    monkeypatch.setattr(service, "_get_video_metadata", AsyncMock(return_value={"width": 720, "height": 1280, "duration": 10}))
    monkeypatch.setattr(service, "_generate_thumbnail", AsyncMock(return_value=None))
    output = await service.download_twitter_media(URL, str(tmp_path))
    assert {i.type for i in output.media_list} == {"photo", "video"}
    assert all(Path(i.url).parent == tmp_path and Path(i.url).read_bytes() == b"media" for i in output.media_list)
    assert output.description == "caption"


@pytest.mark.asyncio
async def test_short_link_is_passed_to_ytdlp_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_fetch_fxtwitter_data", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "firefox_cookie_args", lambda *a: [])
    spawn = AsyncMock(return_value=SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"")), returncode=1))
    monkeypatch.setattr(service.asyncio, "create_subprocess_exec", spawn)
    assert await service.download_twitter_media("https://t.co/abc123", str(tmp_path)) is None
    assert spawn.await_args.args[-1] == "https://t.co/abc123"


@pytest.fixture
def message(monkeypatch, tmp_path):
    lease = Mock()
    monkeypatch.setattr(twitter, "claim_message_request", AsyncMock(return_value=lease))
    monkeypatch.setattr(twitter, "should_skip_duplicate_business_message", AsyncMock(return_value=False))
    for key in ("react_to_message", "safe_edit_text", "safe_delete_message", "maybe_delete_user_message", "handle_download_error"):
        monkeypatch.setattr(twitter, key, AsyncMock())
    monkeypatch.setattr(twitter, "load_user_settings", AsyncMock(return_value=SETTINGS))
    monkeypatch.setattr(twitter, "get_bot_url", AsyncMock(return_value="https://t.me/maxloadbot"))
    monkeypatch.setattr(twitter.db, "get_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(twitter, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(twitter.asyncio, "sleep", AsyncMock())
    msg = SimpleNamespace(from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=10, type="private"),
                           message_id=20, text=URL, caption=None, reply=AsyncMock(),
                           reply_photo=AsyncMock(), reply_video=AsyncMock(), reply_media_group=AsyncMock())
    return msg, lease


@pytest.mark.asyncio
async def test_reply_media_uses_cached_file_id_for_single_video(monkeypatch, message):
    msg, lease = message
    monkeypatch.setattr(twitter.db, "get_file_id", AsyncMock(return_value=json.dumps({
        "kind": "video", "file_id": "cached-video-id", "description": "caption"})))
    download = AsyncMock()
    monkeypatch.setattr(twitter, "download_twitter_media", download)
    msg.reply_video.return_value = SimpleNamespace(video=SimpleNamespace(file_id="cached-video-id"))
    await twitter.handle_twitter_message(msg)
    download.assert_not_awaited()
    assert msg.reply_video.await_args.kwargs["video"] == "cached-video-id"
    lease.mark_success.assert_called_once()


@pytest.mark.asyncio
async def test_reply_media_reports_failure_and_releases_lease(monkeypatch, message):
    msg, lease = message
    monkeypatch.setattr(twitter, "download_twitter_media", AsyncMock(side_effect=RuntimeError("boom")))
    await twitter.handle_twitter_message(msg)
    twitter.handle_download_error.assert_awaited_once()
    lease.mark_success.assert_not_called()
    lease.finish.assert_called_once()


@pytest.mark.asyncio
async def test_reply_media_uses_unique_directory_and_cleans_it(monkeypatch, message, tmp_path):
    msg, lease = message
    paths = []
    async def download(url, output_dir):
        directory = Path(output_dir)
        paths.append(directory)
        path = directory / "video.mp4"
        path.write_bytes(b"media")
        return result(item("video", str(path)))
    monkeypatch.setattr(twitter, "download_twitter_media", AsyncMock(side_effect=download))
    msg.reply_video.return_value = SimpleNamespace(video=SimpleNamespace(file_id="sent"))
    await twitter.handle_twitter_message(msg)
    await twitter.handle_twitter_message(msg)
    assert len(set(paths)) == 2 and all(p.parent == tmp_path and not p.exists() for p in paths)
    assert lease.mark_success.call_count == 2
    assert twitter.db.add_file.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("count,batches", [(2, [2]), (11, [9, 2])])
async def test_twitter_media_groups_preserve_order_and_caption(monkeypatch, message, count, batches):
    msg, lease = message
    photos = [item("photo", f"https://cdn.invalid/{i}.jpg") for i in range(count)]
    monkeypatch.setattr(twitter, "download_twitter_media", AsyncMock(return_value=result(*photos)))
    await twitter.handle_twitter_message(msg)
    groups = [call.kwargs["media"] for call in msg.reply_media_group.await_args_list]
    assert [len(group) for group in groups] == batches
    assert sum(bool(i.caption) for group in groups for i in group) == 1
    assert [i.media.url for group in groups for i in group] == [i.url for i in photos]
    lease.mark_success.assert_called_once()


@pytest.fixture
def deps():
    return HandlerDependencies(bot=SimpleNamespace(), db=SimpleNamespace(
        get_language=AsyncMock(return_value="en"), user_settings=AsyncMock(return_value=SETTINGS),
        get_file_id=AsyncMock(return_value="cached-photo-id"), add_file=AsyncMock()), send_analytics=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("items,expected_preview", [
    ([item("video", "https://cdn.invalid/a.mp4"), item("video", "https://cdn.invalid/b.mp4")], None),
    ([item("video", "https://cdn.invalid/a.mp4", "https://cdn.invalid/a.jpg"), item("photo", "https://cdn.invalid/b.jpg")], "https://cdn.invalid/a.jpg"),
    ([item("photo", "https://cdn.invalid/a.jpg"), item("photo", "https://cdn.invalid/b.jpg")], "https://cdn.invalid/a.jpg"),
])
async def test_inline_twitter_album_preview_and_deeplink(monkeypatch, deps, items, expected_preview):
    query = SimpleNamespace(from_user=SimpleNamespace(id=42), chat_type="inline", query=URL, answer=AsyncMock())
    monkeypatch.setattr(twitter_inline, "download_twitter_media", AsyncMock(return_value=result(*items)))
    answer = AsyncMock()
    await twitter_inline.handle_twitter_inline_query(query, deps=deps, twitter_link_regex=twitter._TWITTER_LINK_REGEX,
        channel_id=None, get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"), safe_answer_inline_query_fn=answer)
    inline_result = answer.await_args.args[1][0]
    assert inline_result.thumbnail_url == (expected_preview or twitter_inline.get_inline_service_icon("twitter"))
    token = inline_result.reply_markup.inline_keyboard[0][0].url.split("?start=album_")[1]
    request = get_inline_album_request(token)
    assert request.service == "twitter" and request.url == URL


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,thumb", [("video", "https://cdn.invalid/a.jpg"), ("photo", None)])
async def test_inline_twitter_single_media_skips_album_request(monkeypatch, deps, kind, thumb):
    query = SimpleNamespace(from_user=SimpleNamespace(id=42), chat_type="inline", query=URL, answer=AsyncMock())
    url = "https://cdn.invalid/a.jpg" if kind == "photo" else "https://cdn.invalid/a.mp4"
    monkeypatch.setattr(twitter_inline, "download_twitter_media", AsyncMock(return_value=result(item(kind, url, thumb))))
    album = Mock()
    monkeypatch.setattr(twitter_inline, "create_inline_album_request", album)
    answer = AsyncMock()
    await twitter_inline.handle_twitter_inline_query(query, deps=deps, twitter_link_regex=twitter._TWITTER_LINK_REGEX,
        channel_id=None, get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"), safe_answer_inline_query_fn=answer)
    inline_result = answer.await_args.args[1][0]
    assert inline_result.id.startswith("twitter_inline:")
    assert inline_result.thumbnail_url == (thumb or url)
    album.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, result()])
async def test_inline_twitter_offers_open_in_bot_without_downloaded_media(monkeypatch, deps, payload):
    query = SimpleNamespace(from_user=SimpleNamespace(id=42), chat_type="inline", query=URL, answer=AsyncMock())
    monkeypatch.setattr(twitter_inline, "download_twitter_media", AsyncMock(return_value=payload))
    answer = AsyncMock()
    await twitter_inline.handle_twitter_inline_query(query, deps=deps, twitter_link_regex=twitter._TWITTER_LINK_REGEX,
        channel_id=None, get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"), safe_answer_inline_query_fn=answer)
    inline_result = answer.await_args.args[1][0]
    assert "X / Twitter Post" == inline_result.title
    assert "?start=album_" in inline_result.reply_markup.inline_keyboard[0][0].url


@pytest.mark.asyncio
async def test_chosen_inline_twitter_result_edits_cached_photo(monkeypatch, deps):
    token = create_inline_video_request("twitter", URL, 42, SETTINGS)
    monkeypatch.setattr(twitter_inline, "download_twitter_media", AsyncMock(return_value=result(item("photo", "https://cdn.invalid/photo.jpg"))))
    edit = AsyncMock(return_value=True)
    await twitter_inline.send_inline_twitter_media(token=token, inline_message_id="inline-photo", actor_name="User",
        actor_user_id=42, request_event_id="event", duplicate_handler="chosen", deps=deps, channel_id=None,
        max_file_size=100000, get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"),
        safe_edit_inline_media_fn=edit, safe_edit_inline_text_fn=AsyncMock(return_value=True))
    assert edit.await_args.args[2].media == "cached-photo-id"
