"""Runtime delivery checks for source messages removed by moderation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMediaGroup, SendMessage
from aiogram.types import InputMediaPhoto, ReplyParameters

from handlers import telegram_ui_utils as ui
from services.runtime.telegram_deleted_reply import DeletedReplyFallbackMiddleware


@pytest.mark.asyncio
async def test_album_keeps_replies_to_existing_source():
    method = SendMediaGroup(
        chat_id=-100, media=[InputMediaPhoto(media="first"), InputMediaPhoto(media="second")],
        reply_parameters=ReplyParameters(message_id=12),
    )
    send = AsyncMock(return_value=["sent"])
    bot = object()

    assert await DeletedReplyFallbackMiddleware()(send, bot, method) == ["sent"]
    send.assert_awaited_once_with(bot, method)
    assert method.reply_parameters.message_id == 12


@pytest.mark.asyncio
async def test_deleted_source_retries_album_once_without_changing_topic_or_media():
    method = SendMediaGroup(
        chat_id=-100, message_thread_id=9,
        media=[InputMediaPhoto(media="first", caption="caption"), InputMediaPhoto(media="second")],
        reply_parameters=ReplyParameters(message_id=12),
    )
    send = AsyncMock(side_effect=[
        TelegramBadRequest(method=method, message="Bad Request: message to be replied not found"),
        ["sent"],
    ])
    bot = object()

    assert await DeletedReplyFallbackMiddleware()(send, bot, method) == ["sent"]
    assert send.await_count == 2
    assert send.await_args_list[0].args == (bot, method)
    retry = send.await_args_list[1].args[1]
    assert retry.model_dump(exclude={"reply_parameters"}) == method.model_dump(exclude={"reply_parameters"})
    assert retry.reply_parameters is None
    assert method.reply_parameters.message_id == 12


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_text", "attempts"),
    [("message to be replied not found", 2), ("photo is invalid", 1)],
)
async def test_reply_middleware_propagates_failed_retry_or_unrelated_error(error_text, attempts):
    method = SendMessage(chat_id=-100, text="test", reply_parameters=ReplyParameters(message_id=12))
    error = TelegramBadRequest(method=method, message=error_text)
    send = AsyncMock(side_effect=error)
    with pytest.raises(TelegramBadRequest) as raised:
        await DeletedReplyFallbackMiddleware()(send, object(), method)
    assert raised.value is error
    assert send.await_count == attempts


def _incoming(chat_type, *, answer=None, business_id=None):
    return SimpleNamespace(
        chat=SimpleNamespace(type=chat_type, id=-100),
        from_user=SimpleNamespace(id=42),
        answer=answer or AsyncMock(),
        reply=AsyncMock(),
        business_connection_id=business_id,
    )


@pytest.mark.asyncio
async def test_group_notice_uses_native_ephemeral_without_a_reply_reference():
    message = _incoming(ChatType.SUPERGROUP)
    await ui._send_with_reaction(
        message, "diagnostic", method="reply", reply_to_message_id=12, parse_mode="HTML",
    )

    message.reply.assert_not_awaited()
    message.answer.assert_awaited_once()
    args, kwargs = message.answer.await_args
    assert args == ("diagnostic",)
    assert kwargs["parse_mode"] == "HTML"
    assert kwargs["ephemeral_message_parameters"].receiver_user_id == 42
    assert set(kwargs) == {"parse_mode", "ephemeral_message_parameters"}
    assert SendMessage(chat_id=-100, text=args[0], **kwargs).ephemeral_message_parameters.receiver_user_id == 42


@pytest.mark.asyncio
async def test_rejected_ephemeral_notice_preserves_standalone_compatibility_fallback():
    request = SendMessage(chat_id=-100, text="diagnostic")
    answer = AsyncMock(side_effect=[
        TelegramBadRequest(method=request, message="unsupported"),
        None,
    ])
    message = _incoming(ChatType.GROUP, answer=answer)

    await ui._send_with_reaction(message, "diagnostic", method="reply", reply_to_message_id=12)

    assert answer.await_count == 2
    assert answer.await_args.args == ("diagnostic",)
    assert answer.await_args.kwargs == {}
    message.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_network_error_does_not_duplicate_ephemeral_notice_in_public(monkeypatch):
    request = SendMessage(chat_id=-100, text="diagnostic")
    answer = AsyncMock(side_effect=TelegramNetworkError(method=request, message="private-url-marker"))
    message = _incoming(ChatType.GROUP, answer=answer)
    logged = []
    monkeypatch.setattr(ui.logging, "warning", lambda *args: logged.append(args))

    await ui._send_with_reaction(message, "diagnostic")

    answer.assert_awaited_once()
    assert len(logged) == 1
    assert "private-url-marker" not in str(logged)


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_type,business_id", [(ChatType.PRIVATE, None), (ChatType.GROUP, "business-1")])
async def test_private_and_business_notices_remain_standalone(chat_type, business_id):
    message = _incoming(chat_type, business_id=business_id)
    await ui._send_with_reaction(message, "diagnostic", method="reply", reply_parameters={"message_id": 12})
    message.answer.assert_awaited_once_with("diagnostic")
    message.reply.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("shortcut", ["reply", "reply_photo", "reply_video", "reply_audio", "reply_document", "reply_media_group"])
async def test_real_aiogram_session_retries_all_download_reply_shortcuts(monkeypatch, shortcut):
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

    session = AiohttpSession()
    session.middleware(DeletedReplyFallbackMiddleware())
    bot = Bot(token="123:test", session=session)
    message = Message.model_validate({
        "message_id": 40, "date": 1700000000,
        "chat": {"id": -1001, "type": "supergroup", "title": "Test"},
        "is_topic_message": True, "message_thread_id": 7,
        "business_connection_id": "fixture-business",
    }, context={"bot": bot})

    calls = []

    async def transport(received_bot, method, **kwargs):
        assert received_bot is bot
        calls.append(method)
        if len(calls) == 1:
            raise TelegramBadRequest(method=method, message="Bad Request: message to be replied not found")
        return "delivered"

    monkeypatch.setattr(session, "make_request", transport)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Test", callback_data="test")],
    ])
    kwargs = (
        {"text": "caption", "reply_markup": markup} if shortcut == "reply" else
        {"media": [InputMediaPhoto(media="photo1", caption="caption"), InputMediaPhoto(media="photo2")]}
        if shortcut == "reply_media_group" else
        {shortcut.split("_", 1)[1]: "fixture-file", "caption": "caption", "reply_markup": markup}
    )
    try:
        assert await getattr(message, shortcut)(**kwargs) == "delivered"
    finally:
        await session.close()

    original, retry = calls
    assert original.reply_parameters.message_id == 40
    assert retry.reply_parameters is None
    assert retry.message_thread_id == 7
    assert retry.business_connection_id == "fixture-business"
    assert retry.model_dump(exclude={"reply_parameters"}) == original.model_dump(exclude={"reply_parameters"})


@pytest.mark.asyncio
async def test_music_notice_is_ephemeral_without_a_source_reply():
    from handlers import music

    message = _incoming(ChatType.SUPERGROUP)
    assert await music._send_ephemeral_group_error(message, "No match", 42, "test-callback")
    message.answer.assert_awaited_once()
    args, kwargs = message.answer.await_args
    assert args == ("No match",)
    assert set(kwargs) == {"parse_mode", "ephemeral_message_parameters"}
    assert kwargs["ephemeral_message_parameters"].receiver_user_id == 42
    assert kwargs["ephemeral_message_parameters"].callback_query_id == "test-callback"
    message.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_facebook_cached_album_batches_and_replies_only_on_first_group(monkeypatch):
    from handlers import facebook

    monkeypatch.setattr(facebook.fc, "media_entries", lambda _: [
        {"kind": "photo", "file_id": f"photo-{index}"} for index in range(18)
    ])
    message = SimpleNamespace(
        message_id=12,
        answer_media_group=AsyncMock(side_effect=[list(range(10)), list(range(10, 18))]),
    )
    sent = await facebook._send_cached(
        message, {"description": "original caption"}, None,
        {"captions": "on"}, "https://t.me/examplebot",
    )

    first, second = (call.kwargs for call in message.answer_media_group.await_args_list)
    assert [len(first["media"]), len(second["media"])] == [10, 8]
    assert first["reply_parameters"].message_id == 12
    assert first["reply_parameters"].allow_sending_without_reply is True
    assert "reply_parameters" not in second
    album = first["media"] + second["media"]
    assert [item.media for item in album] == [f"photo-{index}" for index in range(18)]
    assert "original caption" in album[0].caption
    assert all(item.caption is None for item in album[1:])
    assert sent == list(range(18))
