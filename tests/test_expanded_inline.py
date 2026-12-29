from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import types

from handlers import expanded_inline as handler
from handlers import guest
from services.inline import public_media, video_requests
from services.inline.public_media import (
    PrivateDeliveryRequired,
    PublicMedia,
    PublicMediaUnavailable,
)


@pytest.mark.parametrize(("url", "service"), [
    ("https://t.me/PublicUser/s/42", "telegram_story"),
    ("https://bsky.app/profile/example.bsky.social/post/abc123", "bluesky"),
    ("https://vk.com/video-123_456", "vk"),
    ("https://k.kwai.com/p/abc123", "kwai"),
    ("https://www.facebook.com/reel/12345/", "facebook"),
    ("https://clips.twitch.tv/ExampleClip", "twitch"),
    ("https://www.linkedin.com/feed/update/urn:li:activity:12345/", "linkedin"),
    ("https://www.reddit.com/r/example/comments/abc123/test/", "reddit"),
    ("https://www.mediafire.com/file/abc123/sample.zip/file", "mediafire"),
    ("https://mega.nz/file/abc123#key123", "mega"),
    ("https://drive.google.com/file/d/abc123456789/view", "google_drive"),
    ("https://open.spotify.com/track/abc123", "spotify"),
])
def test_new_links_match_guest_and_inline(url, service):
    assert public_media.detect_extended_link(url)[0] == service
    assert guest._extract_guest_link(url)[0] == service


@pytest.mark.parametrize("url", [
    "https://example.com/video.mp4", "https://facebook.com.evil.test/reel/123",
    "https://t.me/example/42", "https://mega.nz/file/abc123",
    "https://drive.google.com/folder/abc123", "https://user@mediafire.com/file/abc/a.zip",
    "https://www.facebook.com/example", "https://xvideos.com/video123/example",
])
def test_private_unknown_or_invalid_links_are_not_expanded(url):
    assert public_media.detect_extended_link(url) is None


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(video_requests, "_loaded", True)
    monkeypatch.setattr(video_requests, "_requests", {})
    monkeypatch.setattr(video_requests, "save_bucket", lambda *args: None)
    monkeypatch.setattr(handler, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(handler, "CHANNEL_ID", "-100123")
    monkeypatch.setattr(handler, "db", SimpleNamespace(
        status=AsyncMock(return_value="active"), get_language=AsyncMock(return_value="es"),
        user_settings=AsyncMock(return_value={"captions": "on", "url_button": "off"}),
    ))
    monkeypatch.setattr(handler, "get_bot_url", AsyncMock(return_value="https://t.me/MyBot"))
    monkeypatch.setattr(handler, "safe_edit_inline_text", AsyncMock(return_value=True))
    monkeypatch.setattr(handler, "safe_edit_inline_media", AsyncMock(return_value=True))
    class Queue:
        async def submit(self, fn, **kwargs):
            return await fn()
    monkeypatch.setattr(handler, "get_download_queue", lambda: Queue())
    return tmp_path


def send_args(token, owner=12):
    return {"token": token, "inline_message_id": "inline123", "actor_name": "Test",
            "actor_user_id": owner, "request_event_id": "r1", "duplicate_handler": "guest"}


@pytest.mark.asyncio
async def test_query_is_fast_personal_and_guest_routes_same_sender(runtime, monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(handler, "safe_answer_inline_query", answer)
    query = SimpleNamespace(query="https://t.me/publicuser/s/42",
                            from_user=SimpleNamespace(id=12, language_code="es"))
    download = AsyncMock()
    monkeypatch.setattr(handler, "download_public_media", download)
    await handler.extended_inline_query(query)
    result = answer.await_args.args[1][0]
    assert result.id.startswith(handler.RESULT_PREFIX)
    assert answer.await_args.kwargs == {"cache_time": 0, "is_personal": True}
    assert "descargar" in result.description
    assert guest._guest_request_from_result_id(result.id) == ("expanded", result.id.removeprefix(handler.RESULT_PREFIX))
    download.assert_not_awaited()


@pytest.mark.asyncio
async def test_guest_new_sender_dispatch(monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(handler, "send_extended_inline", sender)
    msg = SimpleNamespace(from_user=SimpleNamespace(id=12, full_name="Test"), guest_query_id="guest")
    await guest._start_guest_auto_download(service="expanded", token="tok", inline_message_id="id", message=msg)
    assert sender.await_args.kwargs["actor_user_id"] == 12
    assert sender.await_args.kwargs["duplicate_handler"] == "guest"


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "method", "media_attr"), [
    ("photo", "send_photo", "photo"), ("video", "send_video", "video"),
    ("document", "send_document", "document"),
])
async def test_delivery_uploads_then_edits_file_id_and_cleans(runtime, monkeypatch, kind, method, media_attr):
    async def download(service, url, directory, max_bytes):
        p = directory / "fixture.bin"
        p.write_bytes(b"synthetic fixture")
        return PublicMedia(kind, p, "Synthetic test", "@publicuser")
    monkeypatch.setattr(handler, "download_public_media", download)
    monkeypatch.setattr(handler, "build_video_send_kwargs", AsyncMock(return_value=({}, None)))
    file = SimpleNamespace(file_id="fixture-id")
    sent = SimpleNamespace(message_id=321, **{media_attr: [file] if kind == "photo" else file})
    fake_bot = SimpleNamespace(**{method: AsyncMock(return_value=sent)}, delete_message=AsyncMock())
    monkeypatch.setattr(handler, "bot", fake_bot)
    token = video_requests.create_inline_video_request("telegram_story", "https://t.me/publicuser/s/42", 12, {"language": "pt"})
    await handler.send_extended_inline(**send_args(token))
    getattr(fake_bot, method).assert_awaited_once()
    edited = handler.safe_edit_inline_media.await_args.args[2]
    assert edited.media == "fixture-id"
    assert "Story de: @publicuser" in edited.caption
    fake_bot.delete_message.assert_awaited_once_with(chat_id="-100123", message_id=321)
    assert video_requests.get_inline_video_request(token).state == "completed"
    assert not list(runtime.iterdir())
    await handler.send_extended_inline(**send_args(token))
    getattr(fake_bot, method).assert_awaited_once()


@pytest.mark.asyncio
async def test_denied_owner_cannot_start(runtime, monkeypatch):
    token = video_requests.create_inline_video_request("telegram_story", "https://t.me/publicuser/s/42", 12, {"language": "pt"})
    download = AsyncMock()
    monkeypatch.setattr(handler, "download_public_media", download)
    with pytest.raises(PermissionError):
        await handler.send_extended_inline(**send_args(token, owner=99))
    download.assert_not_awaited()
    assert video_requests.get_inline_video_request(token).state == "pending"


@pytest.mark.asyncio
async def test_story_failure_releases_request_without_upload(runtime, monkeypatch):
    from services.platforms.telegram_story import StoryUnavailable
    monkeypatch.setattr(handler, "download_public_media", AsyncMock(side_effect=StoryUnavailable))
    upload = AsyncMock()
    monkeypatch.setattr(handler, "_deliver_media", upload)
    token = video_requests.create_inline_video_request("telegram_story", "https://t.me/publicuser/s/42", 12, {"language": "pt"})
    await handler.send_extended_inline(**send_args(token))
    upload.assert_not_awaited()
    assert video_requests.get_inline_video_request(token).state == "pending"
    assert handler.safe_edit_inline_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data == handler.CALLBACK_PREFIX + token


@pytest.mark.asyncio
async def test_album_falls_back_without_sending_partial_media(runtime, monkeypatch):
    monkeypatch.setattr(handler, "download_public_media", AsyncMock(side_effect=PrivateDeliveryRequired))
    monkeypatch.setattr(handler, "create_inline_album_request", lambda *args: "abc")
    token = video_requests.create_inline_video_request("bluesky", "https://bsky.app/profile/example.bsky.social/post/123", 12, {"language": "pt"})
    await handler.send_extended_inline(**send_args(token))
    assert handler.safe_edit_inline_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url.endswith("?start=album_abc")
    handler.safe_edit_inline_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_reddit_rejects_private_or_nsfw(monkeypatch, tmp_path):
    from services.platforms import reddit_json
    fetch = AsyncMock(return_value={"status": "ok", "post": {"over_18": True, "subreddit_type": "public"}})
    monkeypatch.setattr(reddit_json, "fetch_reddit_post", fetch)
    with pytest.raises(PublicMediaUnavailable):
        await public_media.download_public_media("reddit", "https://reddit.com/r/example/comments/abc/test", tmp_path, 100)
    assert fetch.await_args.kwargs == {"public_only": True}


@pytest.mark.asyncio
async def test_download_rejects_external_path(monkeypatch, tmp_path):
    outside = tmp_path / "outside"
    outside.write_bytes(b"fixture")
    root = tmp_path / "inside"
    root.mkdir()
    monkeypatch.setattr(public_media, "download_mediafire", AsyncMock(return_value=outside))
    with pytest.raises(PublicMediaUnavailable):
        await public_media.download_public_media("mediafire", "https://www.mediafire.com/file/abc/test.zip/file", root, 100)


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", ["existing-audio", None])
async def test_spotify_only_uses_existing_file_id_or_private_route(runtime, monkeypatch, cached):
    handler.db.get_file_id = AsyncMock(return_value=cached)
    monkeypatch.setattr(handler, "create_inline_album_request", lambda *args: "abc")
    answer = AsyncMock()
    monkeypatch.setattr(handler, "safe_answer_inline_query", answer)
    query = SimpleNamespace(query="https://open.spotify.com/track/abc123",
                            from_user=SimpleNamespace(id=12, language_code="en"))
    await handler.extended_inline_query(query)
    result = answer.await_args.args[1][0]
    if cached:
        assert isinstance(result, types.InlineQueryResultCachedAudio)
        assert result.audio_file_id == cached
    else:
        assert result.reply_markup.inline_keyboard[0][0].url.endswith("?start=album_abc")


@pytest.mark.asyncio
async def test_guest_uses_one_result_without_downloading_before_answer(runtime, monkeypatch):
    class GuestMessage:
        from_user=SimpleNamespace(id=12, language_code="es", full_name="Test")
        chat=SimpleNamespace(type="group")
        async def answer_guest_query(self, *, result):
            self.result = result
            return SimpleNamespace(inline_message_id="test")
    message=GuestMessage()
    scheduled=[]
    monkeypatch.setattr(guest, "_schedule_guest_auto_download", lambda **kwargs: scheduled.append(kwargs))
    adapter=guest.GuestInlineQueryAdapter(
        message=message, query="https://t.me/publicuser/s/42",
        lang="es", bot_url="https://t.me/MyBot", service_name="Telegram Story",
    )
    async def answer(query, results, **kwargs):
        await query.answer(results, **kwargs)
    monkeypatch.setattr(handler, "safe_answer_inline_query", answer)
    assert await guest._dispatch_existing_inline_handler("telegram_story", adapter)
    assert message.result.id.startswith(handler.RESULT_PREFIX)
    assert len(scheduled) == 1
    assert scheduled[0]["inline_message_id"] == "test"


def test_extended_router_registered_before_deezer_catchall():
    import handlers
    from handlers import deezer
    assert handlers.router.sub_routers.index(handler.router) < handlers.router.sub_routers.index(deezer.router)


@pytest.mark.asyncio
async def test_reddit_public_fetch_passes_no_authenticated_profile(monkeypatch):
    from services.platforms import reddit_json
    thread = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(reddit_json, "_thread_complete", thread)
    await reddit_json.fetch_reddit_post("https://www.reddit.com/r/example/comments/abc/title", None, public_only=True)
    assert thread.await_args.args[1:] == ("https://www.reddit.com/r/example/comments/abc/title", None, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("service,url", [
    ("telegram_story", "https://t.me/publicuser/s/42"),
    ("facebook", "https://www.facebook.com/reel/123"),
    ("kwai", "https://www.kwai.com/@test/video/9876543210"),
    ("vk", "https://vk.com/video-123_456"),
    ("twitch", "https://clips.twitch.tv/ExampleClip"),
    ("linkedin", "https://www.linkedin.com/feed/update/urn:li:activity:12345/"),
    ("mediafire", "https://www.mediafire.com/file/abc/test.zip/file"),
    ("mega", "https://mega.nz/file/abc#key"),
    ("google_drive", "https://drive.google.com/file/d/abcdefghijk/view"),
])
async def test_public_adapter_calls_expected_service_without_real_media(monkeypatch, tmp_path, service, url):
    f = tmp_path / "fixture.bin"
    f.write_bytes(b"synthetic media")
    item = SimpleNamespace(type="video", url=str(f))
    result = SimpleNamespace(media_list=[item], description="synthetic")
    doc = AsyncMock(return_value=f)
    if service == "telegram_story":
        stub = AsyncMock(return_value=SimpleNamespace(kind="video", path=f, caption="synthetic"))
        monkeypatch.setattr(public_media, "download_story", stub)
    elif service == "facebook":
        stub = AsyncMock(return_value=result)
        monkeypatch.setattr(public_media.facebook_media, "download_facebook_media", stub)
    elif service == "kwai":
        stub = AsyncMock(return_value=result)
        monkeypatch.setattr(public_media, "download_kwai_media", stub)
    elif service == "vk":
        monkeypatch.setattr(public_media.vk_media, "resolve_vk_url", AsyncMock(return_value=url))
        stub = AsyncMock(return_value=(f, {"title": "synthetic"}))
        monkeypatch.setattr(public_media.vk_media, "download_vk", stub)
    elif service == "twitch":
        stub = AsyncMock(return_value=PublicMedia("video", f))
        monkeypatch.setattr(public_media, "_public_video", stub)
    elif service == "linkedin":
        stub = AsyncMock(return_value=PublicMedia("photo", f))
        monkeypatch.setattr(public_media, "_linkedin", stub)
    else:
        stub = doc
        function = "download_google_drive" if service == "google_drive" else "download_" + service
        monkeypatch.setattr(public_media, function, stub)
    out = await public_media.download_public_media(service, url, tmp_path, 100)
    stub.assert_awaited_once()
    assert out.path == f
    if service == "facebook":
        assert stub.await_args.kwargs["facebook_browser_profile"] is None
    if service == "mega":
        assert stub.await_args.args[0].endswith("#key")
    if service == "google_drive":
        assert stub.await_args.args[0] == "abcdefghijk"
