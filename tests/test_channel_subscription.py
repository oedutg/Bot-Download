from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetChatMember
from aiogram.types import CallbackQuery, Chat, InlineQuery, Message, User

from middlewares import channel_subscription as sub
from services.runtime import channel_subscription_coordination as coordination
from services.runtime import channel_subscription_notices as notices
from services.runtime import pending_requests


@pytest.fixture
def gate(monkeypatch):
    gate = sub.ChannelSubscriptionMiddleware()
    gate._cache = {}
    gate._resuming = set()
    monkeypatch.setattr(gate, "_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(notices, "remember_notice", Mock(return_value=True))
    return gate


@pytest.fixture
def user():
    return User(id=321, first_name="Tester", is_bot=False)


def message(user, chat_type="private", text="https://www.youtube.com/watch?v=abcdefghijk"):
    return Message(message_id=123, chat=Chat(id=user.id if chat_type=="private" else -100321,
                   type=chat_type), from_user=user, date=datetime.now(), text=text)


def callback(user, data=sub.VERIFY_CALLBACK):
    return CallbackQuery(id="callback", from_user=user, chat_instance="chat", data=data, message=message(user))


def error():
    return TelegramBadRequest(method=GetChatMember(chat_id="@example", user_id=321), message="test")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,restricted,expected", [
    ("creator", False, True), ("administrator", False, True), ("member", False, True),
    ("restricted", True, True), ("restricted", False, False), ("left", False, False), ("kicked", False, False),
])
async def test_membership_cache_and_fresh_query(gate, status, restricted, expected):
    bot = NS(get_chat_member=AsyncMock(return_value=NS(status=status, is_member=restricted)))
    assert await gate._is_member(bot, 321) == expected
    assert await gate._is_member(bot, 321) == expected
    assert bot.get_chat_member.await_count == 1
    bot.get_chat_member.return_value = NS(status="left" if expected else "member")
    assert await gate._is_member(bot, 321, fresh=True) != expected
    assert bot.get_chat_member.await_count == 2


@pytest.mark.asyncio
async def test_api_error_not_cached(gate):
    bot = NS(get_chat_member=AsyncMock(side_effect=error()))
    assert await gate._is_member(bot, 321) is None
    assert 321 not in gate._cache


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no-user", "bot", "no-bot", "admin", "group-text", "member", "api-failure", "channel"])
async def test_dispatch_bypass(gate, user, monkeypatch, case):
    handler = AsyncMock(return_value="handled")
    bot = NS()
    event = message(user)
    data = {"bot": bot}
    member = AsyncMock(return_value=True)
    monkeypatch.setattr(gate, "_is_member", member)
    if case == "no-user":
        event = NS()
    elif case == "bot":
        event = message(user.model_copy(update={"is_bot": True}))
    elif case == "no-bot":
        data = {}
    elif case == "admin":
        monkeypatch.setattr(sub.config, "ADMIN_ID", user.id)
    elif case == "group-text":
        event = message(user, "supergroup", "hello")
    elif case == "api-failure":
        member.return_value = None
    elif case == "channel":
        event = message(user, "channel")
    assert await gate(handler, event, data) == (None if case == "channel" else "handled")
    if case not in {"member", "api-failure"}:
        member.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_type", ["private", "supergroup"])
async def test_unsubscribed_download_preserves_pending_request(gate, user, monkeypatch, chat_type):
    handler = AsyncMock()
    event = message(user, chat_type)
    notify = AsyncMock(return_value=(event.chat.id, 789))
    monkeypatch.setattr(gate, "_notify", notify)
    monkeypatch.setattr(gate, "_is_member", AsyncMock(return_value=False))
    save = Mock()
    monkeypatch.setattr(pending_requests, "set_pending", save)
    assert await gate(handler, event, {"bot": NS()}) is None
    handler.assert_not_awaited()
    request = save.call_args.args[1]
    assert request.url == event.text
    assert request.source_chat_id == event.chat.id
    assert request.source_message_id == 123
    assert request.notice_message_id == 789


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [False, True, "denied"])
async def test_group_notice_prefers_private_and_has_group_fallback(gate, user, fallback):
    msg = message(user, "supergroup")
    notice = NS(chat=NS(id=user.id if fallback else msg.chat.id), message_id=789)
    bot = NS(send_message=AsyncMock(return_value=notice))
    if fallback:
        bot.send_message.side_effect = [error(), error(), notice] if fallback == "denied" else [error(), notice]
    result = await gate._notify(msg, bot, user, "en")
    params = bot.send_message.call_args_list[0].kwargs
    assert params["ephemeral_message_parameters"].receiver_user_id == user.id
    if fallback is True:
        assert bot.send_message.call_args.kwargs["chat_id"] == user.id
    if fallback == "denied":
        assert bot.send_message.call_args.kwargs["chat_id"] == msg.chat.id
    assert result == (notice.chat.id, 789)
    count = bot.send_message.await_count
    assert await gate._notify(msg, bot, user, "en") == result
    assert bot.send_message.await_count == count


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["api-failed", "not-member", "resuming", "new-member", "pending", "resume-error"])
async def test_verify_and_resume(gate, user, monkeypatch, state):
    event = NS(answer=AsyncMock(), id="callback")
    bot = NS()
    monkeypatch.setattr(gate, "_is_member", AsyncMock(return_value=None if state == "api-failed" else state != "not-member"))
    if state == "resuming":
        gate._resuming.add(user.id)
    pending = NS(service="youtube") if state in {"pending", "resume-error"} else None
    monkeypatch.setattr(pending_requests, "get_pending", Mock(return_value=pending))
    resume = AsyncMock(side_effect=ValueError("test") if state == "resume-error" else None)
    welcome = AsyncMock()
    send = AsyncMock()
    monkeypatch.setattr(gate, "_resume_after_verify", resume)
    monkeypatch.setattr(gate, "_welcome_after_verify", welcome)
    monkeypatch.setattr(gate, "_send_in_context", send)
    await gate._verify(event, bot, user, "en")
    event.answer.assert_awaited_once()
    if state in {"api-failed", "not-member"}:
        assert event.answer.call_args.kwargs["show_alert"]
    assert resume.await_count == int(state in {"pending", "resume-error"})
    assert welcome.await_count == int(state == "new-member")
    assert send.await_count == int(state == "resume-error")
    assert (user.id in gate._resuming) == (state == "resuming")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["invalid", "ok"])
async def test_resume_feedback(gate, user, monkeypatch, result):
    monkeypatch.setattr(coordination, "resume_pending_request", AsyncMock(return_value=result))
    send = AsyncMock()
    monkeypatch.setattr(gate, "_send_in_context", send)
    bot = NS(get_me=AsyncMock(return_value=NS(username="TestBot")))
    await gate._resume_after_verify(NS(), bot, user, "en", NS())
    assert send.await_count == int(result != "ok")
    bot.get_me.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["verify", "callback", "inline"])
async def test_callback_and_inline_dispatch(gate, user, monkeypatch, kind):
    handler = AsyncMock()
    verify = AsyncMock()
    notify = AsyncMock()
    monkeypatch.setattr(gate, "_verify", verify)
    monkeypatch.setattr(gate, "_notify", notify)
    monkeypatch.setattr(gate, "_is_member", AsyncMock(return_value=False))
    if kind == "inline":
        evt = InlineQuery(id="inline", from_user=user, query="test", offset="")
        answer = AsyncMock()
        monkeypatch.setattr(InlineQuery, "answer", answer)
    else:
        evt = callback(user, sub.VERIFY_CALLBACK if kind == "verify" else "other")
        answer = AsyncMock()
        monkeypatch.setattr(CallbackQuery, "answer", answer)
    await gate(handler, evt, {"bot": NS()})
    handler.assert_not_awaited()
    assert verify.await_count == int(kind == "verify")
    assert notify.await_count == int(kind == "callback")
    assert answer.await_count == int(kind != "verify")
    if kind == "inline":
        assert answer.call_args.kwargs["results"] == []
        assert answer.call_args.kwargs["button"].start_parameter == "channel_sub"
