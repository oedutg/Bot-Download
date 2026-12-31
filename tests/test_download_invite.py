from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import types
from aiogram.methods import AnswerGuestQuery, EditMessageMedia, SendAudio, SendDocument, SendMediaGroup, SendPhoto, SendVideo
from services.runtime import download_invite as invite
from services.runtime import channel_subscription_coordination as coordination
from services.runtime.pending_requests import PendingRequest


@pytest.fixture
def bot():
    return SimpleNamespace(me=AsyncMock(return_value=SimpleNamespace(username="ExampleBot")))


@pytest.mark.asyncio
@pytest.mark.parametrize("method,field", [(SendVideo, "video"), (SendPhoto, "photo"), (SendAudio, "audio"), (SendDocument, "document")])
async def test_direct_cached_or_uploaded_media_keeps_original_keyboard(bot, method, field):
    existing = types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(text="File", callback_data="file:abc")]])
    req = method(chat_id=-10042, reply_markup=existing, **{field: "file-id"})
    transport = AsyncMock(return_value="sent")
    with invite.download_delivery(-10042, "pt"):
        assert await invite.DownloadInviteSessionMiddleware()(transport, bot, req) == "sent"
    new = transport.await_args.args[1]
    assert new.reply_markup.inline_keyboard[0] == existing.inline_keyboard[0]
    assert new.reply_markup.inline_keyboard[-1][0].url == "https://t.me/ExampleBot?startgroup=true"
    assert "Adicionar" in new.reply_markup.inline_keyboard[-1][0].text
    assert len(req.reply_markup.inline_keyboard) == 1


@pytest.mark.asyncio
async def test_scope_excludes_cache_and_unrelated_media(bot):
    transport = AsyncMock()
    middleware = invite.DownloadInviteSessionMiddleware()
    req = SendPhoto(chat_id=123, photo="photo")
    await middleware(transport, bot, req)
    with invite.download_delivery(-10042):
        await middleware(transport, bot, req)
    assert all(c.args[1].reply_markup is None for c in transport.await_args_list)
    bot.me.assert_not_awaited()


@pytest.mark.asyncio
async def test_album_does_not_get_button_or_extra_message(bot):
    media = [types.InputMediaPhoto(media="x"), types.InputMediaPhoto(media="y")]
    request = SendMediaGroup(chat_id=-10042, media=media, message_thread_id=7)
    transport = AsyncMock(return_value=["album"])
    with invite.download_delivery(-10042, "es"):
        assert await invite.DownloadInviteSessionMiddleware()(transport, bot, request) == ["album"]
    transport.assert_awaited_once_with(bot, request)
    bot.me.assert_not_awaited()


@pytest.mark.asyncio
async def test_inline_and_guest_media_preserve_links(bot):
    result = types.InlineQueryResultCachedPhoto(id="pic", photo_file_id="abc")
    article = types.InlineQueryResultArticle(id="help", title="help", input_message_content=types.InputTextMessageContent(message_text="help"))
    decorated = await invite.invite_inline_results(bot, [result, article], locale="it")
    assert decorated[1] is article
    assert "Aggiungi" in decorated[0].reply_markup.inline_keyboard[0][0].text
    assert len((await invite.invite_inline_results(bot, decorated))[0].reply_markup.inline_keyboard) == 1
    transport = AsyncMock()
    mw = invite.DownloadInviteSessionMiddleware()
    await mw(transport, bot, AnswerGuestQuery(guest_query_id="guest", result=result))
    assert transport.await_args.args[1].result.reply_markup.inline_keyboard[0][0].url.endswith("startgroup=true")
    await mw(transport, bot, EditMessageMedia(inline_message_id="inline", media=types.InputMediaPhoto(media="abc")))
    assert transport.await_args.args[1].reply_markup.inline_keyboard[0][0].url.endswith("startgroup=true")


@pytest.mark.asyncio
async def test_update_context_scoped_to_requested_link(bot):
    msg = types.Message(message_id=1, date=datetime.now(timezone.utc), chat=types.Chat(id=-10042, type="supergroup"), text="https://www.youtube.com/watch?v=abcdefghijk", from_user=types.User(id=123, first_name="User", is_bot=False))
    event = types.Update(update_id=1, message=msg)
    transport = AsyncMock()
    async def handler(event, data):
        await invite.DownloadInviteSessionMiddleware()(transport, bot, SendVideo(chat_id=-10042, video="cache-id"))
    await invite.DownloadInviteContextMiddleware()(handler, event, {})
    assert transport.await_args.args[1].reply_markup is not None
    assert invite._scope.get() is None
    await invite.DownloadInviteContextMiddleware()(handler, event.model_copy(update={"message": msg.model_copy(update={"text":"/stats"})}), {})
    assert transport.await_args.args[1].reply_markup is None


@pytest.mark.asyncio
async def test_channel_join_resumes_original_group_without_dm(monkeypatch):
    from handlers import media_download
    user = types.User(id=123, first_name="User", is_bot=False, language_code="pt")
    pending = PendingRequest(service="youtube", url="https://www.youtube.com/watch?v=abcdefghijk", notice_chat_id=-10042, notice_message_id=2, source_chat_id=-10042, source_message_id=1)
    bot = SimpleNamespace(send_chat_action=AsyncMock(side_effect=RuntimeError("DM unavailable")))
    # Message.as_ merely records the bot reference; the delivery is mocked.
    process = AsyncMock()
    monkeypatch.setattr(media_download, "_process_pending_message", process)
    monkeypatch.setattr(coordination, "get_pending", lambda _: pending)
    monkeypatch.setattr(coordination, "pop_pending", lambda _: None)
    assert await coordination.resume_pending_request(bot, user, pending) == "resumed"
    bot.send_chat_action.assert_not_awaited()
    assert process.await_args.args[0].chat.id == -10042
