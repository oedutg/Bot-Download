from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile
import pytest

from services.media import delivery
from services.media.delivery import (
    AUDIO_CACHE_VARIANT,
    build_audio_cache_key,
    build_bot_audio_performer,
    send_audio_with_thumbnail,
    send_cached_media_entries,
)


def test_build_audio_cache_key_uses_metadata_version():
    assert build_audio_cache_key("https://example.com/a") == f"https://example.com/a#{AUDIO_CACHE_VARIANT}"


def test_build_bot_audio_performer_uses_bot_username_from_url():
    assert build_bot_audio_performer("https://t.me/maxloadbot") == "@maxloadbot"
    assert build_bot_audio_performer("t.me/maxloadbot") == "@maxloadbot"
    assert build_bot_audio_performer("@maxloadbot") == "@maxloadbot"


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_adds_bot_avatar_and_performer():
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))
    bot_avatar = object()

    sent = await send_audio_with_thumbnail(
        send_audio,
        audio="file-id",
        title="Song",
        bot_avatar=bot_avatar,
        bot_url="https://t.me/maxloadbot",
    )

    assert sent.audio.file_id == "audio-id"
    assert send_audio.await_args.kwargs["thumbnail"] is bot_avatar
    assert send_audio.await_args.kwargs["performer"] == "@maxloadbot"


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_adds_duration_from_metadata():
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))

    await send_audio_with_thumbnail(
        send_audio,
        audio="file-id",
        bot_url="https://t.me/maxloadbot",
        duration="123.4",
    )

    assert send_audio.await_args.kwargs["duration"] == 123


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_deduplicates_final_performer():
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))

    await send_audio_with_thumbnail(
        send_audio,
        audio="file-id",
        performer="SUDNO, sudno, SUDNO, Sudno, SUDNO",
        bot_url="https://t.me/maxloadbot",
    )

    assert send_audio.await_args.kwargs["performer"] == "SUDNO"


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_probes_duration_from_path(monkeypatch):
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))
    monkeypatch.setattr(delivery, "probe_audio_duration_seconds", AsyncMock(return_value=57))

    await send_audio_with_thumbnail(
        send_audio,
        audio="file-id",
        audio_path="/tmp/audio.mp3",
        bot_url="https://t.me/maxloadbot",
    )

    assert send_audio.await_args.kwargs["duration"] == 57


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_embeds_cover_for_local_audio(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.mp3"
    cover_path = tmp_path / "cover.jpg"
    embedded_path = tmp_path / "embedded.mp3"
    audio_path.write_bytes(b"audio")
    cover_path.write_bytes(b"cover")
    embedded_path.write_bytes(b"embedded")
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))
    monkeypatch.setattr(delivery, "embed_audio_cover", AsyncMock(return_value=str(embedded_path)))

    await send_audio_with_thumbnail(
        send_audio,
        audio=FSInputFile(str(audio_path)),
        audio_path=str(audio_path),
        bot_avatar=FSInputFile(str(cover_path)),
        bot_url="https://t.me/maxloadbot",
    )

    assert send_audio.await_args.kwargs["audio"].path == str(embedded_path)
    assert not embedded_path.exists()


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_can_keep_existing_high_quality_id3_cover(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.mp3"
    cover_path = tmp_path / "cover.jpg"
    audio_path.write_bytes(b"audio")
    cover_path.write_bytes(b"cover")
    send_audio = AsyncMock(return_value=SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")))
    monkeypatch.setattr(delivery, "embed_audio_cover", AsyncMock())

    await send_audio_with_thumbnail(
        send_audio,
        audio=FSInputFile(str(audio_path)),
        audio_path=str(audio_path),
        bot_avatar=FSInputFile(str(cover_path)),
        bot_url="https://t.me/maxloadbot",
        embed_thumbnail=False,
    )

    delivery.embed_audio_cover.assert_not_awaited()
    assert "embed_thumbnail" not in send_audio.await_args.kwargs


@pytest.mark.asyncio
async def test_send_audio_with_thumbnail_retries_without_thumbnail():
    send_audio = AsyncMock(
        side_effect=[
            RuntimeError("bad thumbnail"),
            SimpleNamespace(audio=SimpleNamespace(file_id="audio-id")),
        ]
    )
    bot_avatar = object()

    await send_audio_with_thumbnail(
        send_audio,
        audio="file-id",
        bot_avatar=bot_avatar,
        bot_url="https://t.me/maxloadbot",
    )

    assert send_audio.await_count == 2
    assert send_audio.await_args_list[0].kwargs["thumbnail"] is bot_avatar
    assert "thumbnail" not in send_audio.await_args_list[1].kwargs
    assert send_audio.await_args_list[1].kwargs["performer"] == "@maxloadbot"


@pytest.mark.asyncio
async def test_send_cached_media_entries_replies_only_on_first_batch_and_caches_results(monkeypatch):
    monkeypatch.setattr(
        delivery,
        "build_video_send_kwargs",
        AsyncMock(return_value=({"width": 720, "height": 1280, "supports_streaming": True}, None)),
    )
    message = SimpleNamespace(
        message_id=7,
        answer_media_group=AsyncMock(return_value=[SimpleNamespace(photo=[SimpleNamespace(file_id="sent-photo-id")]), SimpleNamespace(video=SimpleNamespace(file_id="sent-video-id"))]),
        answer_video=AsyncMock(return_value=SimpleNamespace(video=SimpleNamespace(file_id="sent-video-id"))),
        reply_video=AsyncMock(),
        answer_photo=AsyncMock(),
        reply_photo=AsyncMock(),
    )
    db_service = SimpleNamespace(add_file=AsyncMock())
    entries = [
        {
            "kind": "photo",
            "cache_key": "post#0",
            "file_id": None,
            "path": "/tmp/1.jpg",
            "cached": False,
        },
        {
            "kind": "video",
            "cache_key": "post#1",
            "file_id": None,
            "path": "/tmp/2.mp4",
            "cached": False,
        },
    ]

    await send_cached_media_entries(
        message,
        entries,
        db_service=db_service,
        caption="caption",
        reply_markup=None,
    )

    assert "reply_to_message_id" not in message.answer_media_group.await_args.kwargs
    media = message.answer_media_group.await_args.kwargs["media"]
    assert media[1].media.path == "/tmp/2.mp4"
    assert media[1].width == 720
    assert media[1].height == 1280
    assert media[1].supports_streaming is True
    message.answer_video.assert_not_awaited()
    assert db_service.add_file.await_count == 2


@pytest.mark.asyncio
async def test_send_cached_media_entries_supports_url_based_photo_entries(monkeypatch):
    monkeypatch.setattr(
        delivery,
        "build_video_send_kwargs",
        AsyncMock(return_value=({"supports_streaming": True}, None)),
    )
    message = SimpleNamespace(
        message_id=11,
        answer_media_group=AsyncMock(return_value=[SimpleNamespace(photo=[SimpleNamespace(file_id="album-photo-id")]), SimpleNamespace(photo=[SimpleNamespace(file_id="last-photo-id")])]),
        answer_photo=AsyncMock(return_value=SimpleNamespace(photo=[SimpleNamespace(file_id="last-photo-id")])),
        reply_photo=AsyncMock(),
        answer_video=AsyncMock(),
        reply_video=AsyncMock(),
    )
    db_service = SimpleNamespace(add_file=AsyncMock())
    entries = [
        {
            "kind": "photo",
            "cache_key": "album#0",
            "file_id": "cached-photo-id",
            "url": "https://cdn.example.com/1.jpg",
            "cached": True,
        },
        {
            "kind": "photo",
            "cache_key": "album#1",
            "file_id": None,
            "url": "https://cdn.example.com/2.jpg",
            "cached": False,
        },
    ]

    await send_cached_media_entries(
        message,
        entries,
        db_service=db_service,
        caption="caption",
        reply_markup=None,
    )

    assert "reply_to_message_id" not in message.answer_media_group.await_args.kwargs
    assert message.answer_media_group.await_args.kwargs["media"][1].media == "https://cdn.example.com/2.jpg"
    message.answer_photo.assert_not_awaited()
    db_service.add_file.assert_awaited_once_with("album#1", "last-photo-id", "photo")


@pytest.mark.asyncio
async def test_send_cached_media_entries_splits_large_albums_into_multiple_batches(monkeypatch):
    monkeypatch.setattr(
        delivery,
        "build_video_send_kwargs",
        AsyncMock(return_value=({"supports_streaming": True}, None)),
    )
    message = SimpleNamespace(
        message_id=99,
        answer_media_group=AsyncMock(
            side_effect=[
                [SimpleNamespace(photo=[SimpleNamespace(file_id=f"batch1-photo-{index}")]) for index in range(10)],
                [SimpleNamespace(photo=[SimpleNamespace(file_id=f"batch2-photo-{index}")]) for index in range(3)],
            ]
        ),
        answer_photo=AsyncMock(return_value=SimpleNamespace(photo=[SimpleNamespace(file_id="last-photo-id")])),
        reply_photo=AsyncMock(),
        answer_video=AsyncMock(),
        reply_video=AsyncMock(),
    )
    db_service = SimpleNamespace(add_file=AsyncMock())
    entries = [
        {
            "kind": "photo",
            "cache_key": f"album#{index}",
            "file_id": None,
            "path": f"/tmp/{index}.jpg",
            "cached": False,
        }
        for index in range(13)
    ]

    await send_cached_media_entries(
        message,
        entries,
        db_service=db_service,
        caption="caption",
        reply_markup=None,
    )

    assert message.answer_media_group.await_count == 2
    first_batch_kwargs = message.answer_media_group.await_args_list[0].kwargs
    second_batch_kwargs = message.answer_media_group.await_args_list[1].kwargs
    assert "reply_to_message_id" not in first_batch_kwargs
    assert "reply_to_message_id" not in second_batch_kwargs
    assert len(first_batch_kwargs["media"]) == 10
    assert len(second_batch_kwargs["media"]) == 3
    assert second_batch_kwargs["media"][2].media.path == "/tmp/12.jpg"
    message.answer_photo.assert_not_awaited()
    assert db_service.add_file.await_count == 13


@pytest.mark.asyncio
async def test_send_cached_media_entries_probes_all_batch_videos_and_caches_group(monkeypatch):
    probe = AsyncMock(return_value=({"supports_streaming": True}, None))
    monkeypatch.setattr(delivery, "build_video_send_kwargs", probe)
    message = SimpleNamespace(
        message_id=5,
        answer_media_group=AsyncMock(
            return_value=[
                SimpleNamespace(video=SimpleNamespace(file_id="album-video-0")),
                SimpleNamespace(video=SimpleNamespace(file_id="album-video-1")),
                SimpleNamespace(photo=[SimpleNamespace(file_id="last-photo-id")]),
            ]
        ),
        answer_photo=AsyncMock(return_value=SimpleNamespace(photo=[SimpleNamespace(file_id="last-photo-id")])),
        reply_photo=AsyncMock(),
        answer_video=AsyncMock(),
        reply_video=AsyncMock(),
    )
    db_service = SimpleNamespace(add_file=AsyncMock())
    entries = [
        {
            "kind": "video",
            "cache_key": "album#0",
            "file_id": None,
            "path": "/tmp/0.mp4",
            "cached": False,
        },
        {
            "kind": "video",
            "cache_key": "album#1",
            "file_id": None,
            "path": "/tmp/1.mp4",
            "cached": False,
        },
        {
            "kind": "photo",
            "cache_key": "album#2",
            "file_id": None,
            "path": "/tmp/2.jpg",
            "cached": False,
        },
    ]

    await send_cached_media_entries(
        message,
        entries,
        db_service=db_service,
        caption="caption",
        reply_markup=None,
    )

    assert probe.await_count == 2
    assert sorted(call.args[0] for call in probe.await_args_list) == ["/tmp/0.mp4", "/tmp/1.mp4"]
    media = message.answer_media_group.await_args.kwargs["media"]
    assert len(media) == 3
    assert db_service.add_file.await_count == 3
    cached_calls = {call.args[0]: call.args[1] for call in db_service.add_file.await_args_list}
    assert cached_calls == {
        "album#0": "album-video-0",
        "album#1": "album-video-1",
        "album#2": "last-photo-id",
    }


def _make_sender_message():
    return SimpleNamespace(
        answer_video=AsyncMock(
            return_value=SimpleNamespace(
                document=None, video=SimpleNamespace(file_id="video-file-id")
            )
        ),
        answer_document=AsyncMock(
            return_value=SimpleNamespace(
                document=SimpleNamespace(file_id="doc-file-id"), video=None
            )
        ),
    )


@pytest.mark.asyncio
async def test_make_video_or_document_senders_sends_cached_video():
    message = _make_sender_message()
    reply_markup = object()
    send_cached, _send_downloaded, extract_file_id = (
        delivery.make_video_or_document_senders(
            message,
            caption="caption",
            reply_markup_fn=lambda: reply_markup,
            as_document=False,
            cached_log_label="TikTok video",
            cached_log_url="https://www.tiktok.com/@creator/video/123",
        )
    )

    sent = await send_cached("cached-file-id")

    message.answer_video.assert_awaited_once_with(
        video="cached-file-id",
        caption="caption",
        reply_markup=reply_markup,
        parse_mode="HTML",
        allow_sending_without_reply=True,
    )
    message.answer_document.assert_not_awaited()
    assert extract_file_id(sent) == "video-file-id"


@pytest.mark.asyncio
async def test_make_video_or_document_senders_cached_bad_request_returns_none():
    message = _make_sender_message()
    message.answer_video.side_effect = TelegramBadRequest(
        method=SimpleNamespace(__api_method__="sendVideo"),
        message="Telegram server says - Bad Request: wrong file identifier",
    )
    send_cached, _send_downloaded, _extract_file_id = (
        delivery.make_video_or_document_senders(
            message,
            caption=None,
            reply_markup_fn=lambda: None,
            as_document=False,
            cached_log_label="TikTok video",
        )
    )

    assert await send_cached("stale-file-id") is None


@pytest.mark.asyncio
async def test_make_video_or_document_senders_sends_downloaded_document(monkeypatch):
    probe = AsyncMock(return_value=({}, None))
    monkeypatch.setattr(delivery, "build_video_send_kwargs", probe)
    message = _make_sender_message()
    _send_cached, send_downloaded, extract_file_id = (
        delivery.make_video_or_document_senders(
            message,
            caption="caption",
            reply_markup_fn=lambda: None,
            as_document=True,
            cached_log_label="Instagram video",
        )
    )

    sent = await send_downloaded("/tmp/video.mp4")

    probe.assert_not_awaited()
    kwargs = message.answer_document.await_args.kwargs
    assert isinstance(kwargs["document"], FSInputFile)
    assert kwargs["disable_content_type_detection"] is True
    message.answer_video.assert_not_awaited()
    assert extract_file_id(sent) == "doc-file-id"


@pytest.mark.asyncio
async def test_make_video_or_document_senders_sends_downloaded_video(monkeypatch):
    probe = AsyncMock(return_value=({"width": 640, "height": 360}, None))
    monkeypatch.setattr(delivery, "build_video_send_kwargs", probe)
    message = _make_sender_message()
    _send_cached, send_downloaded, _extract_file_id = (
        delivery.make_video_or_document_senders(
            message,
            caption="caption",
            reply_markup_fn=lambda: None,
            as_document=False,
            cached_log_label="YouTube video",
        )
    )

    await send_downloaded("/tmp/video.mp4")

    probe.assert_awaited_once_with("/tmp/video.mp4")
    kwargs = message.answer_video.await_args.kwargs
    assert isinstance(kwargs["video"], FSInputFile)
    assert kwargs["width"] == 640
    assert kwargs["height"] == 360


def test_reply_to_source_kwargs_uses_the_triggering_message():
    assert delivery.reply_to_source_kwargs(SimpleNamespace(message_id=99)) == {
        "reply_to_message_id": 99,
        "allow_sending_without_reply": True,
    }


def test_reply_to_source_kwargs_degrades_when_the_message_id_is_unknown():
    assert delivery.reply_to_source_kwargs(SimpleNamespace()) == {
        "allow_sending_without_reply": True
    }


@pytest.mark.asyncio
async def test_make_video_or_document_senders_replies_to_the_link_message():
    message = _make_sender_message()
    message.message_id = 4242
    send_cached, send_downloaded, _extract_file_id = delivery.make_video_or_document_senders(
        message,
        caption="caption",
        reply_markup_fn=lambda: None,
        as_document=False,
        cached_log_label="YouTube video",
        cached_log_url="https://www.youtube.com/watch?v=abc123",
    )

    await send_cached("cached-file-id")

    kwargs = message.answer_video.await_args.kwargs
    assert kwargs["reply_to_message_id"] == 4242
    # A moderation bot may delete the link message first; the send must survive that.
    assert kwargs["allow_sending_without_reply"] is True
