from html import escape
import sqlite3
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from aiogram.types import InlineKeyboardMarkup

from middlewares import group_adult_guard as guard


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "DB", tmp_path / "settings.sqlite3")
    monkeypatch.setattr(guard, "_recent", {})
    monkeypatch.setattr(guard, "_authors", {})
    monkeypatch.setattr(guard, "group_locale", AsyncMock(return_value="en"))


@pytest.mark.parametrize("url,blocked", [
    ("https://www.xvideos.com/example", True), ("PORNhub.com", True),
    ("https://sub.eporner.com/", True), ("xnxx.com.", True),
    ("https://xvideos.com.evil.invalid/", False),
    ("https://example.invalid/xvideos.com", False),
    ("https://xvideos.com@example.invalid/", False),
    ("https://[broken", False), ("https://www.youtube.com/", False),
])
def test_domain_boundary(url, blocked):
    assert guard.adult_host(url) == blocked


def message(chat_type="supergroup", text="https://www.xvideos.com/example", **kwargs):
    params = dict(chat=NS(id=-100, type=chat_type, title="<Group>"), message_id=12, text=text,
                  from_user=NS(id=7, username="test_user", full_name="<User>", is_bot=False))
    params.update(kwargs)
    return NS(**params)


@pytest.mark.parametrize("field", ["message", "edited_message", "business_message", "edited_business_message"])
def test_group_links_in_text_and_entities(field):
    assert guard.should_block(NS(**{field: message()}))
    hidden = message(text="link", entities=[NS(url="https://eporner.com/example")])
    assert guard.should_block(NS(**{field: hidden}))
    caption = message(text=None, caption="example xvideos.com")
    assert guard.should_block(NS(**{field: caption}))
    assert not guard.should_block(NS(**{field: message("private")}))


def test_settings_default_values_are_per_group():
    assert guard.preference(-100) is False
    assert guard.preference(-100, True) is True
    assert guard.preference(-200) is False
    assert guard.preference(-100, False) is False


@pytest.mark.parametrize("locale", ["pt", "en", "es-MX", "de", "ar", "it", "fr"])
def test_translated_notices_and_settings(locale):
    w = guard.strings(locale)
    assert set(w) == set(guard._KEYS)
    assert guard.INFO_URL in guard.notice_text(locale, True)
    assert escape(w["delete_error"]) in guard.notice_text(locale, False)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[])
    assert guard.settings_keyboard(keyboard, "private", locale) is keyboard
    group = guard.settings_keyboard(keyboard, "group", locale)
    assert group.inline_keyboard[-1][0].callback_data == "gadult:open"


def callback(action, chat_type="supergroup"):
    msg = message(chat_type)
    msg.edit_text = AsyncMock()
    return NS(data="gadult:" + action, message=msg,
              from_user=NS(id=7, language_code="en"), answer=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("role,action,allowed", [
    ("creator", "on", True), ("administrator", "on", False),
    ("administrator", "off", True), ("creator", "off", True),
    ("member", "open", False), ("administrator", "open", True),
    ("creator", "open", True),
])
async def test_only_owner_enables_admins_can_disable(role, action, allowed):
    cb = callback(action)
    if action == "off":
        guard.preference(-100, True)
    bot = NS(get_chat_member=AsyncMock(return_value=NS(status=role)))
    await guard.configure(bot, cb)
    assert bool(cb.message.edit_text.await_count) == allowed
    if not allowed:
        assert cb.answer.await_args.kwargs["show_alert"] is True
    if action == "on":
        assert guard.preference(-100) == allowed
    if action == "off":
        assert not guard.preference(-100)
    if action == "open" and allowed:
        rows = cb.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        assert (rows[0][0].callback_data == "gadult:on") == (role == "creator")


@pytest.mark.asyncio
async def test_configuration_failures_are_reported(monkeypatch):
    cb = callback("open", "private")
    bot = NS(get_chat_member=AsyncMock())
    await guard.configure(bot, cb)
    bot.get_chat_member.assert_not_awaited()
    cb = callback("open")
    bot.get_chat_member.side_effect = RuntimeError("unavailable")
    await guard.configure(bot, cb)
    assert cb.answer.await_args.args[0] == guard.strings("en")["verify"]
    bot.get_chat_member.side_effect = None
    bot.get_chat_member.return_value = NS(status="creator")
    monkeypatch.setattr(guard, "preference", lambda *a: (_ for _ in ()).throw(sqlite3.Error("busy")))
    await guard.configure(bot, cb)
    assert cb.answer.await_args.args[0] == guard.strings("en")["db_error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["open", "on", "unknown"])
async def test_settings_edit_failure_or_invalid_action(action):
    cb = callback(action)
    cb.message.edit_text.side_effect = RuntimeError("message unavailable")
    bot = NS(get_chat_member=AsyncMock(return_value=NS(status="creator")))
    await guard.configure(bot, cb)
    assert cb.answer.await_count == 1
    if action == "unknown":
        cb.message.edit_text.assert_not_awaited()
    else:
        assert cb.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.parametrize("actor,chat,expected", [
    (NS(id=1, username="abc", full_name="<Name>", is_bot=False), None, "https://t.me/abc"),
    (NS(id=2, username="invalid name", full_name="User", is_bot=False), None, "tg://user?id=2"),
    (None, NS(id=-5, username="channel", title="Channel", type="channel"), "https://t.me/channel"),
    (None, NS(id=-5, username=None, title="Group", type="group"), None),
    (NS(id=3, is_bot=True), None, None), (None, None, None),
])
def test_notice_sender_escapes_names_and_preserves_identity(actor, chat, expected):
    text, markup = guard.moderation_sender(NS(from_user=actor, sender_chat=chat), "en")
    assert "<Name>" not in text
    assert (markup.inline_keyboard[0][0].url if markup else None) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("deleted", [True, False])
async def test_moderation_deletes_and_notifies_only_sender_admins(deleted):
    msg = message(is_topic_message=True, message_thread_id=44)
    admins = [NS(status="creator", user=NS(id=10, is_bot=False)),
              NS(status="administrator", user=NS(id=11, is_bot=False)),
              NS(status="administrator", user=NS(id=10, is_bot=False)),
              NS(status="administrator", user=NS(id=12, is_bot=True))]
    bot = NS(delete_message=AsyncMock(return_value=deleted), send_message=AsyncMock(),
             get_chat_administrators=AsyncMock(return_value=admins))
    await guard.moderate(bot, msg)
    bot.delete_message.assert_awaited_once_with(-100, 12)
    calls = bot.send_message.await_args_list
    assert [c.args[0] for c in calls] == [-100, 10, 11]
    assert calls[0].kwargs["ephemeral_message_parameters"].receiver_user_id == 7
    assert calls[0].kwargs["message_thread_id"] == 44
    assert "&lt;User&gt;" in calls[1].args[1]
    assert "&lt;Group&gt;" in calls[1].args[1]
    assert (escape(guard.strings("en")["delete_error"]) in calls[0].args[1]) == (not deleted)
    await guard.moderate(bot, msg)
    assert bot.send_message.await_count == 3


@pytest.mark.asyncio
async def test_moderation_failures_do_not_send_public_fallback():
    bot = NS(delete_message=AsyncMock(side_effect=RuntimeError()), send_message=AsyncMock(side_effect=RuntimeError()),
             get_chat_administrators=AsyncMock(side_effect=RuntimeError()))
    await guard.moderate(bot, message())
    assert bot.send_message.await_count == 1
    assert bot.send_message.await_args.kwargs["ephemeral_message_parameters"].receiver_user_id == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("approved,chat_type,passes", [(False, "group", False), (True, "group", True), (False, "private", True)])
async def test_guard_stops_download_before_handler(monkeypatch, approved, chat_type, passes):
    guard.preference(-100, approved)
    moderate = AsyncMock()
    monkeypatch.setattr(guard, "moderate", moderate)
    handler = AsyncMock(return_value="success")
    await guard.GroupAdultGuard()(handler, NS(message=message(chat_type)), {"bot": NS()})
    assert bool(handler.await_count) == passes
    assert bool(moderate.await_count) == (not passes)


@pytest.mark.asyncio
async def test_guard_fails_closed_on_db_error_and_blocks_callback(monkeypatch):
    cb = callback("open")
    cb.data = "xv:download"
    monkeypatch.setattr(guard, "preference", lambda *a: (_ for _ in ()).throw(sqlite3.Error()))
    handler = AsyncMock()
    await guard.GroupAdultGuard()(handler, NS(callback_query=cb), {"bot": NS()})
    handler.assert_not_awaited()
    assert cb.answer.await_args.kwargs["show_alert"] is True
