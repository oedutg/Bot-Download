import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import instagram, instagram_inline
from handlers.deps import HandlerDependencies
from services.inline.album_links import get_inline_album_request
from services.inline.video_requests import create_inline_video_request
from services.platforms import instagram_media as service

SETTINGS = {"captions": "on", "delete_message": "off", "info_buttons": "off",
            "url_button": "off", "audio_button": "off"}
URL = "https://www.instagram.com/p/abc123"


def data(*items):
    return service.InstagramVideo("abc123", "caption", "author", list(items))


def media(kind, url, thumb=None):
    return service.InstagramMedia(url=url, type=kind, thumb=thumb)


def test_strip_instagram_url_strips_tracking():
    assert instagram.strip_instagram_url(URL + "?x=1#fragment") == URL


@pytest.fixture
def fallback(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_SAVEINSTA_ENABLED", "0")
    monkeypatch.setenv("INSTAGRAM_PARTH_ENABLED", "0")
    monkeypatch.setattr(service, "PUBLIC_COBALT_INSTANCES", [])
    monkeypatch.setattr(service, "_run_ytdlp", Mock(return_value=None))
    monkeypatch.setattr(service, "_run_gallery_dl", Mock(return_value=None))
    client = AsyncMock()
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr(service.httpx, "AsyncClient", Mock(return_value=context))
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,kinds", [
    ({"status": "tunnel", "url": "https://cdn.invalid/v.mp4"}, ["video"]),
    ({"status": "picker", "picker": [{"url": "https://cdn.invalid/a.jpg", "type": "photo"},
     {"url": "https://cdn.invalid/b.mp4", "type": "video"}]}, ["photo", "video"]),
])
async def test_cobalt_downloads_tunnel_and_picker(monkeypatch, tmp_path, fallback, payload, kinds):
    fetch = AsyncMock(return_value=payload)
    monkeypatch.setattr(service, "fetch_cobalt_data", fetch)
    fallback.get.return_value = SimpleNamespace(status_code=200, headers={}, content=b"test-media")
    result = await service.fetch_instagram_media(URL, output_dir=str(tmp_path))
    assert [item.type for item in result.media_list] == kinds
    assert all(Path(item.url).read_bytes() == b"test-media" for item in result.media_list)
    assert fetch.await_args.args[2]["downloadMode"] == "auto"
    assert fetch.await_args.kwargs["source"] == "instagram"
    service._run_ytdlp.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {"status": "error"}, {"status": "picker", "picker": []}])
async def test_failed_cobalt_uses_other_extractors(monkeypatch, tmp_path, fallback, payload):
    monkeypatch.setattr(service, "fetch_cobalt_data", AsyncMock(return_value=payload))
    assert await service.fetch_instagram_media(URL, output_dir=str(tmp_path)) is None
    service._run_ytdlp.assert_called_once()
    service._run_gallery_dl.assert_called_once()


@pytest.mark.asyncio
async def test_cobalt_download_error_does_not_create_media(monkeypatch, tmp_path, fallback):
    fallback.get.side_effect = RuntimeError("failed download")
    assert await service._download_cobalt_payload({"status": "tunnel", "url": "https://cdn.invalid/v.mp4"},
                                                 "abc", str(tmp_path)) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_saveinsta_success_survives_metadata_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("INSTAGRAM_SAVEINSTA_ENABLED", "1")
    download = Mock(return_value=[{"url": str(tmp_path / "a.jpg"), "type": "photo"}])
    monkeypatch.setattr(service, "download_saveinsta", download)
    monkeypatch.setattr(service, "fetch_post_metadata", Mock(side_effect=RuntimeError("unavailable")))
    cobalt = AsyncMock()
    monkeypatch.setattr(service, "fetch_cobalt_data", cobalt)
    result = await service.fetch_instagram_media(URL, str(tmp_path))
    assert result.media_list[0].type == "photo"
    assert result.author == "instagram_user"
    cobalt.assert_not_awaited()


@pytest.fixture
def message(monkeypatch):
    monkeypatch.setattr(instagram, "should_skip_duplicate_business_message", AsyncMock(return_value=False))
    lease = Mock()
    monkeypatch.setattr(instagram, "claim_message_request", AsyncMock(return_value=lease))
    for key in ("react_to_message", "safe_edit_text", "safe_delete_message", "maybe_delete_user_message", "send_analytics"):
        monkeypatch.setattr(instagram, key, AsyncMock())
    monkeypatch.setattr(instagram, "load_user_settings", AsyncMock(return_value=SETTINGS))
    monkeypatch.setattr(instagram, "get_bot_url", AsyncMock(return_value="https://t.me/maxloadbot"))
    monkeypatch.setattr(instagram.db, "get_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(instagram, "handle_download_error", AsyncMock())
    return SimpleNamespace(from_user=SimpleNamespace(id=1), chat=SimpleNamespace(id=10, type="private"),
                           message_id=20, answer=AsyncMock(), reply_photo=AsyncMock(),
                           reply_video=AsyncMock(), reply_media_group=AsyncMock()), lease


@pytest.mark.asyncio
async def test_instagram_media_group_uses_cached_file_ids(monkeypatch, message):
    msg, lease = message
    manifest = json.dumps({"version": 1, "items": [
        {"kind": "photo", "file_id": "cached-photo-id"}, {"kind": "video", "file_id": "cached-video-id"}]})
    cache = {"caption": json.dumps({"version": 1, "description": "caption"}), "album": manifest}
    monkeypatch.setattr(instagram.db, "get_file_id", AsyncMock(side_effect=lambda k: next(
        (value for kind, value in cache.items() if k == instagram._cache_key(URL, kind)), None)))
    fetch = AsyncMock()
    monkeypatch.setattr(instagram, "fetch_instagram_media", fetch)
    msg.reply_media_group.return_value = [object(), object()]
    await instagram.process_instagram(msg, direct_url=URL)
    fetch.assert_not_awaited()
    group = msg.reply_media_group.await_args.kwargs["media"]
    assert [item.media for item in group] == ["cached-photo-id", "cached-video-id"]
    lease.mark_success.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("count,batches", [(2, [2]), (11, [9, 2]), (13, [10, 3])])
async def test_instagram_media_group_sends_all_items_with_single_caption(monkeypatch, message, count, batches):
    msg, lease = message
    items = [media("photo", f"https://cdn.invalid/{i}.jpg") for i in range(count)]
    monkeypatch.setattr(instagram, "fetch_instagram_media", AsyncMock(return_value=data(*items)))
    async def send_group(media, **kwargs):
        return [SimpleNamespace(video=None, photo=[SimpleNamespace(file_id=f"photo-{i}")]) for i in range(len(media))]
    msg.reply_media_group.side_effect = send_group
    await instagram.process_instagram(msg, direct_url=URL)
    groups = [call.kwargs["media"] for call in msg.reply_media_group.await_args_list]
    assert [len(group) for group in groups] == batches
    assert sum(bool(item.caption) for group in groups for item in group) == 1
    lease.mark_success.assert_called_once()
    instagram.handle_download_error.assert_not_awaited()


@pytest.fixture
def inline_deps():
    return HandlerDependencies(bot=SimpleNamespace(), db=SimpleNamespace(
        get_language=AsyncMock(return_value="en"), user_settings=AsyncMock(return_value=SETTINGS),
        get_file_id=AsyncMock(return_value="cached-photo-id"), add_file=AsyncMock()), send_analytics=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("items,preview", [
    ([media("video", "https://cdn.invalid/1.mp4"), media("video", "https://cdn.invalid/2.mp4")], None),
    ([media("video", "https://cdn.invalid/1.mp4", "https://cdn.invalid/1.jpg"), media("video", "https://cdn.invalid/2.mp4")], "https://cdn.invalid/1.jpg"),
    ([media("video", "https://cdn.invalid/1.mp4", "https://cdn.invalid/1.jpg"), media("photo", "https://cdn.invalid/2.jpg")], "https://cdn.invalid/1.jpg"),
])
async def test_inline_instagram_query_album_preview_and_deeplink(monkeypatch, inline_deps, items, preview):
    query = SimpleNamespace(from_user=SimpleNamespace(id=42), chat_type="inline", query=URL, answer=AsyncMock())
    monkeypatch.setattr(instagram_inline, "fetch_instagram_media", AsyncMock(return_value=data(*items)))
    answer = AsyncMock()
    await instagram_inline.handle_instagram_inline_query(query, deps=inline_deps, channel_id=None,
        get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"), safe_answer_inline_query_fn=answer)
    result = answer.await_args.args[1][0]
    assert result.thumbnail_url == (preview or instagram_inline.get_inline_service_icon("instagram"))
    token = result.reply_markup.inline_keyboard[0][0].url.split("?start=album_")[1]
    request = get_inline_album_request(token)
    assert request.service == "instagram" and request.url == URL


@pytest.mark.asyncio
async def test_inline_instagram_query_returns_send_button_for_single_photo(monkeypatch, inline_deps):
    query = SimpleNamespace(from_user=SimpleNamespace(id=42), chat_type="inline", query=URL, answer=AsyncMock())
    monkeypatch.setattr(instagram_inline, "fetch_instagram_media", AsyncMock(return_value=data(media("photo", "https://cdn.invalid/photo.jpg"))))
    answer = AsyncMock()
    await instagram_inline.handle_instagram_inline_query(query, deps=inline_deps, channel_id=None,
        get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"), safe_answer_inline_query_fn=answer)
    result = answer.await_args.args[1][0]
    assert result.title == "Instagram Photo"
    assert result.reply_markup.inline_keyboard[0][0].text == "Send photo inline"
    assert result.thumbnail_url == "https://cdn.invalid/photo.jpg"


@pytest.mark.asyncio
async def test_chosen_inline_instagram_result_edits_cached_photo(monkeypatch, inline_deps):
    token = create_inline_video_request("instagram", URL, 42, SETTINGS)
    monkeypatch.setattr(instagram_inline, "fetch_instagram_media", AsyncMock(return_value=data(media("photo", "https://cdn.invalid/photo.jpg"))))
    edit = AsyncMock(return_value=True)
    await instagram_inline.send_inline_instagram_media(token=token, inline_message_id="inline-photo", actor_name="User",
        actor_user_id=42, request_event_id="event", duplicate_handler="chosen", deps=inline_deps, channel_id=None,
        max_file_size=100000, get_bot_url_fn=AsyncMock(return_value="https://t.me/maxloadbot"),
        safe_edit_inline_media_fn=edit, safe_edit_inline_text_fn=AsyncMock(return_value=True))
    assert edit.await_args.args[2].media == "cached-photo-id"
