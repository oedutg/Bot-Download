from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import types as aiogram_types
from telethon.tl import types

from handlers import telegram_story as handler
from handlers import media_download
from services.links.detection import detect_supported_service, extract_supported_link, extract_supported_links
from services.links.telegram_story import extract_story_url
from services.platforms import telegram_story as service

URL = "https://t.me/Example/s/42"
CANONICAL = "https://t.me/example/s/42"
NOW = datetime.now(timezone.utc)


@pytest.mark.parametrize("url", [
    URL,
    "https://telegram.me/example/s/42?single",
    "https://telegram.dog/EXAMPLE/s/42/#fragment",
    "Veja (" + URL + ").",
])
def test_story_permalinks_are_canonical_and_detected(url):
    assert extract_story_url(url) == CANONICAL
    assert detect_supported_service(url) == "telegram_story"
    assert extract_supported_link(url) == ("telegram_story", CANONICAL)


@pytest.mark.parametrize("url", [
    "https://t.me/example",
    "https://t.me/example/42",
    "https://t.me/s/example/42",
    "https://t.me/c/123/s/42",
    "https://t.me/+private",
    "https://t.me/example/s/live",
    "https://t.me/example/s/0",
    "https://t.me/example/s/2147483648",
    "https://t.me/example/s/42abc",
    "https://t.me/example/s/42/extra",
    "https://t.me.evil.example/example/s/42",
])
def test_does_not_parse_unrelated_or_invalid_links(url):
    assert extract_story_url(url) is None


def test_mixed_batch_canonicalization_deduplicates_story_links():
    assert extract_supported_links(
        f"{URL} https://youtu.be/example https://telegram.me/example/s/42?tracking=1"
    ) == [("telegram_story", CANONICAL), ("youtube", "https://youtu.be/example")]


def _photo():
    return types.MessageMediaPhoto(photo=types.Photo(
        id=1, access_hash=2, file_reference=b"test", date=NOW,
        sizes=[], dc_id=1,
    ))


def _video(size=100):
    return types.MessageMediaDocument(document=types.Document(
        id=2, access_hash=3, file_reference=b"test", date=NOW,
        mime_type="video/mp4", size=size, dc_id=1,
        attributes=[types.DocumentAttributeVideo(duration=2, w=1080, h=1920)],
    ), video=True)


def _story(media=None, **flags):
    return types.StoryItem(
        id=42, date=NOW, expire_date=NOW, media=media or _photo(),
        caption="Hello <&>", **({"public": True} | flags),
    )


def _mock_client(story):
    client = AsyncMock()
    client.get_me.return_value = SimpleNamespace(bot=False)
    client.get_entity.return_value = SimpleNamespace(noforwards=False)
    client.get_input_entity.return_value = types.InputPeerUser(1, 2)
    client.return_value = SimpleNamespace(stories=[story])

    async def save(media, *, file, progress_callback):
        progress_callback(4, 4)
        Path(file).write_bytes(b"test")
        return file

    client.download_media.side_effect = save
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(("media", "kind", "extension"), [
    (_photo(), "photo", ".jpg"), (_video(), "video", ".mp4"),
])
async def test_downloads_only_requested_photo_or_video(tmp_path, media, kind, extension):
    client = _mock_client(_story(media))
    result = await service._download_with_client(client, "example", 42, tmp_path, 1000)
    assert (result.kind, result.path.suffix, result.caption) == (kind, extension, "Hello <&>")
    assert result.path.read_bytes() == b"test"
    request = client.await_args.args[0]
    assert request.id == [42]
    client.download_media.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("flags", [
    {"public": False}, {"public": None}, {"noforwards": True},
    {"contacts": True}, {"close_friends": True}, {"selected_contacts": True},
    {"min": True},
])
async def test_privacy_flags_are_checked_before_fetching_media(tmp_path, flags):
    client = _mock_client(_story(**flags))
    with pytest.raises(service.StoryUnavailable):
        await service._download_with_client(client, "example", 42, tmp_path, 1000)
    client.download_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejects_protected_channel_and_missing_story(tmp_path):
    client = _mock_client(_story())
    client.get_entity.return_value = SimpleNamespace(noforwards=True)
    with pytest.raises(service.StoryUnavailable):
        await service._download_with_client(client, "example", 42, tmp_path, 1000)
    client.assert_not_awaited()
    client = _mock_client(types.StoryItemDeleted(id=42))
    with pytest.raises(service.StoryUnavailable):
        await service._download_with_client(client, "example", 42, tmp_path, 1000)
    client.download_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejects_large_video_before_download_and_photo_on_progress(tmp_path):
    client = _mock_client(_story(_video(size=9999)))
    with pytest.raises(service.StoryTooLarge):
        await service._download_with_client(client, "example", 42, tmp_path, 1000)
    client.download_media.assert_not_awaited()
    client = _mock_client(_story())
    with pytest.raises(service.StoryTooLarge):
        await service._download_with_client(client, "example", 42, tmp_path, 2)


@pytest.mark.asyncio
async def test_session_is_optional_and_never_signs_in(monkeypatch, tmp_path):
    for var in ("TELEGRAM_STORIES_API_ID", "TELEGRAM_STORIES_API_HASH", "TELEGRAM_STORIES_SESSION"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(service.StoryNotConfigured):
        await service.download_story(URL, tmp_path, 1000)
    client = _mock_client(_story())
    client.get_me.return_value = None
    monkeypatch.setattr(service, "_client", lambda: client)
    with pytest.raises(service.StoryNotConfigured):
        await service.download_story(URL, tmp_path, 1000)
    client.connect.assert_awaited_once()
    client.disconnect.assert_awaited_once()
    client.start.assert_not_awaited()
    client.download_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_download_disconnects_and_cleans_up(monkeypatch, tmp_path):
    client = _mock_client(_story())
    monkeypatch.setattr(service, "_client", lambda: client)
    result = await service.download_story(URL, tmp_path, 1000)
    assert result.path.is_file()
    client.disconnect.assert_awaited_once()


def _configure_handler(monkeypatch, tmp_path):
    message = SimpleNamespace(
        text=URL, from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(id=1), answer=AsyncMock(),
        reply_document=AsyncMock(), reply_video=AsyncMock(), reply_photo=AsyncMock(),
    )
    lease = Mock()
    monkeypatch.setattr(handler, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(handler, "is_banned", AsyncMock(return_value=False))
    monkeypatch.setattr(handler, "claim_message_request", AsyncMock(return_value=lease))
    monkeypatch.setattr(handler, "load_user_settings", AsyncMock(return_value={
        "captions": "on", "as_document": "on", "url_button": "on", "delete_message": "on",
    }))
    monkeypatch.setattr(handler, "get_bot_url", AsyncMock(return_value="https://t.me/TestBot"))
    monkeypatch.setattr(handler, "maybe_delete_user_message", AsyncMock())
    monkeypatch.setattr(handler, "react_to_message", AsyncMock())
    monkeypatch.setattr(handler, "safe_edit_text", AsyncMock())
    monkeypatch.setattr(handler, "safe_delete_message", AsyncMock())
    monkeypatch.setattr(handler, "build_video_send_kwargs", AsyncMock(return_value=({"supports_streaming": True}, None)))
    monkeypatch.setattr(handler, "handle_download_error", AsyncMock())
    monkeypatch.setattr(handler, "handle_video_too_large", AsyncMock())
    return message, lease


@pytest.mark.asyncio
async def test_handler_respects_settings_and_does_not_persist_media(monkeypatch, tmp_path):
    message, lease = _configure_handler(monkeypatch, tmp_path)

    async def download(url, directory, max_bytes):
        path = directory / "story.mp4"
        path.write_bytes(b"test")
        return service.DownloadedStory("video", path, "Story text < &")

    monkeypatch.setattr(handler, "download_story", AsyncMock(side_effect=download))
    await handler.process_telegram_story(message)
    message.reply_document.assert_awaited_once()
    kwargs = message.reply_document.await_args.kwargs
    assert str(kwargs["document"].path).endswith("story.mp4")
    assert kwargs["allow_sending_without_reply"] is True
    assert kwargs["disable_content_type_detection"] is True
    assert "Story from: @example" in kwargs["caption"]
    assert [call.args[1] for call in handler.react_to_message.await_args_list] == ["👾", "👍"]
    assert kwargs["reply_markup"].inline_keyboard[0][0].url == CANONICAL
    assert "Story text &lt; &amp;" in kwargs["caption"]
    handler.maybe_delete_user_message.assert_awaited_once_with(message, "on")
    lease.mark_success.assert_called_once()
    lease.finish.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    service.StoryUnavailable, service.StoryNotConfigured, service.StoryTemporarilyUnavailable,
    service.StoryTooLarge,
])
async def test_handler_rejects_without_deletion_and_cleans_temp_files(monkeypatch, tmp_path, error):
    message, lease = _configure_handler(monkeypatch, tmp_path)
    monkeypatch.setattr(handler, "download_story", AsyncMock(side_effect=error))
    await handler.process_telegram_story(message)
    if error is service.StoryTooLarge:
        handler.handle_video_too_large.assert_awaited_once()
    else:
        handler.handle_download_error.assert_awaited_once()
    message.reply_document.assert_not_awaited()
    message.reply_video.assert_not_awaited()
    message.reply_photo.assert_not_awaited()
    handler.maybe_delete_user_message.assert_not_awaited()
    lease.mark_success.assert_not_called()
    handler.safe_delete_message.assert_awaited_once_with(message.answer.return_value)
    lease.finish.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize(("chat_type", "forwarded", "accepted"), [
    ("private", False, True), ("group", False, True), ("supergroup", False, True),
    ("supergroup", True, False), ("channel", False, False),
])
async def test_route_chat_types_and_caption(chat_type, forwarded, accepted):
    message = aiogram_types.Message(
        message_id=1, date=NOW, chat=aiogram_types.Chat(id=1, type=chat_type),
        caption=URL, is_automatic_forward=forwarded,
    )
    matched, _ = await handler.router.message.handlers[0].check(message)
    assert matched is accepted


@pytest.mark.asyncio
async def test_pending_link_uses_dedicated_handler(monkeypatch):
    callback = AsyncMock()
    monkeypatch.setattr(handler, "process_telegram_story", callback)
    message = SimpleNamespace(text=URL)
    await media_download._process_pending_message(message)
    callback.assert_awaited_once_with(message, direct_url=CANONICAL)


@pytest.mark.asyncio
async def test_mixed_batch_uses_dedicated_router():
    from handlers.batch_routes import resolve_batch
    from app_context import bot

    message = aiogram_types.Message(
        message_id=1, date=NOW,
        chat=aiogram_types.Chat(id=1, type="private"),
        from_user=aiogram_types.User(id=1, is_bot=False, first_name="Test"),
        text=URL + "\nhttps://youtu.be/example",
    )
    items, total = await resolve_batch(message, {"bot": bot}, limit=6)
    assert total == 2
    assert items[0].router is handler.router
    assert items[0].service == "telegram_story"
    assert items[1].service == "youtube"

@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "language", "label"), [
    ("photo", "pt", "Story de: @example"),
    ("video", "es", "Historia de: @example"),
])
async def test_native_reply_attribution_when_original_caption_disabled(
    monkeypatch, tmp_path, kind, language, label,
):
    from i18n import reset_locale, set_locale
    message, lease = _configure_handler(monkeypatch, tmp_path)
    handler.load_user_settings.return_value = {
        "captions": "off", "as_document": "off", "url_button": "off",
    }

    async def download(url, directory, max_bytes):
        path = directory / ("story.jpg" if kind == "photo" else "story.mp4")
        path.write_bytes(b"test")
        return service.DownloadedStory(kind, path, "Original creator caption")

    monkeypatch.setattr(handler, "download_story", AsyncMock(side_effect=download))
    token = set_locale(language)
    try:
        await handler.process_telegram_story(message)
    finally:
        reset_locale(token)
    sender = message.reply_photo if kind == "photo" else message.reply_video
    sender.assert_awaited_once()
    kwargs = sender.await_args.kwargs
    assert label in kwargs["caption"]
    assert "Original creator caption" not in kwargs["caption"]
    assert kwargs["allow_sending_without_reply"] is True
    if kind == "video":
        assert kwargs["supports_streaming"] is True
    assert [call.args[1] for call in handler.react_to_message.await_args_list] == ["👾", "👍"]
    assert "Telegram Story:" in message.answer.await_args.args[0]
    assert "Telegram Story:" in handler.safe_edit_text.await_args.args[1]
    handler.safe_delete_message.assert_awaited_once_with(message.answer.return_value)
    lease.mark_success.assert_called_once()
    assert not list(tmp_path.iterdir())
