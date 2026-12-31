from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, InlineQuery, Message

import middlewares
from middlewares import antiflood
from middlewares import ban_middleware
from middlewares import private_chat_guard


def _monotonic_sequence(*values: float):
    iterator = iter(values)
    last = values[-1]

    def _next():
        nonlocal iterator
        return next(iterator, last)

    return _next


@pytest.mark.asyncio
async def test_antiflood_blocks_messages_over_limit(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 0.2, 0.4, 0.4, 0.4))

    middleware = antiflood.AntifloodMiddleware(max_messages=2, message_window_seconds=1, cooldown_seconds=2)
    handler = AsyncMock(return_value="handled")
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=7),
        chat=SimpleNamespace(type=ChatType.PRIVATE),
        answer=AsyncMock(),
    )

    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) is None
    assert handler.await_count == 2
    event.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_antiflood_expires_old_timestamps(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 2.0, 2.0, 2.0))

    middleware = antiflood.AntifloodMiddleware(max_messages=1, message_window_seconds=1)
    handler = AsyncMock(return_value="ok")
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        chat=SimpleNamespace(type=ChatType.PRIVATE),
        answer=AsyncMock(),
    )

    assert await middleware(handler, event, {}) == "ok"
    assert await middleware(handler, event, {}) == "ok"
    assert handler.await_count == 2


@pytest.mark.asyncio
async def test_antiflood_tracks_message_limits_per_user_and_chat(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 0.2, 0.4, 0.4))

    middleware = antiflood.AntifloodMiddleware(max_messages=1, message_window_seconds=1, cooldown_seconds=2)
    handler = AsyncMock(return_value="handled")

    first_chat_event = SimpleNamespace(
        from_user=SimpleNamespace(id=21),
        chat=SimpleNamespace(id=-1001, type=ChatType.SUPERGROUP),
        answer=AsyncMock(),
    )
    second_chat_event = SimpleNamespace(
        from_user=SimpleNamespace(id=21),
        chat=SimpleNamespace(id=-1002, type=ChatType.SUPERGROUP),
        answer=AsyncMock(),
    )
    same_first_chat_event = SimpleNamespace(
        from_user=SimpleNamespace(id=21),
        chat=SimpleNamespace(id=-1001, type=ChatType.SUPERGROUP),
        answer=AsyncMock(),
    )

    assert await middleware(handler, first_chat_event, {}) == "handled"
    assert await middleware(handler, second_chat_event, {}) == "handled"
    assert await middleware(handler, same_first_chat_event, {}) is None
    assert handler.await_count == 2
    same_first_chat_event.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_antiflood_blocks_callback_queries_over_limit(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 0.2, 0.4, 0.4, 0.4))

    middleware = antiflood.AntifloodMiddleware(max_callbacks=2, callback_window_seconds=1, cooldown_seconds=2)
    handler = AsyncMock(return_value="handled")
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="tap",
        answer=AsyncMock(),
    )

    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) is None
    assert handler.await_count == 2
    event.answer.assert_awaited_once_with("Too many requests. Please slow down for a few seconds.", show_alert=False)


@pytest.mark.asyncio
async def test_antiflood_blocks_inline_queries_over_limit(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 0.5, 0.8, 0.8, 0.8))

    middleware = antiflood.AntifloodMiddleware(max_inline_queries=2, inline_window_seconds=1, cooldown_seconds=2)
    handler = AsyncMock(return_value="handled")
    event = SimpleNamespace(
        from_user=SimpleNamespace(id=77),
        query="https://youtube.com/watch?v=test",
        answer=AsyncMock(),
    )

    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) == "handled"
    assert await middleware(handler, event, {}) is None
    assert handler.await_count == 2
    event.answer.assert_awaited_once_with([], cache_time=1, is_personal=True)


@pytest.mark.asyncio
async def test_antiflood_prunes_stale_users(monkeypatch):
    monkeypatch.setattr(antiflood.time, "monotonic", _monotonic_sequence(0.0, 10.0, 20.0, 20.0, 20.0, 20.0))

    middleware = antiflood.AntifloodMiddleware(user_ttl_seconds=5, max_tracked_users=10, cleanup_every=1)
    handler = AsyncMock(return_value="ok")

    first = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(type=ChatType.PRIVATE),
        answer=AsyncMock(),
    )
    second = SimpleNamespace(
        from_user=SimpleNamespace(id=2),
        chat=SimpleNamespace(type=ChatType.PRIVATE),
        answer=AsyncMock(),
    )
    third = SimpleNamespace(
        from_user=SimpleNamespace(id=3),
        chat=SimpleNamespace(type=ChatType.PRIVATE),
        answer=AsyncMock(),
    )

    await middleware(handler, first, {})
    await middleware(handler, second, {})
    await middleware(handler, third, {})

    tracked_user_ids = {scope_key.user_id for scope_key in middleware._users}

    assert 1 not in tracked_user_ids
    assert 2 not in tracked_user_ids
    assert 3 in tracked_user_ids


def test_middleware_order_localizes_before_flood_and_flood_before_other_guards():
    names = middlewares.__all__
    assert names.index("LocalizationMiddleware") < names.index("AntifloodMiddleware")
    assert names.index("AntifloodMiddleware") < names.index("UserBannedMiddleware")
    assert names.index("AntifloodMiddleware") < names.index("ChatTrackerMiddleware")


@pytest.mark.asyncio
async def test_ban_middleware_caches_status(monkeypatch):
    status = AsyncMock(return_value="ban")
    monkeypatch.setattr(ban_middleware, "db", SimpleNamespace(status=status))
    monkeypatch.setattr(ban_middleware.time, "monotonic", lambda: 100.0)

    middleware = ban_middleware.UserBannedMiddleware(ttl_seconds=10.0)

    assert await middleware._get_status(1) == "ban"
    assert await middleware._get_status(1) == "ban"
    status.assert_awaited_once()


@pytest.mark.asyncio
async def test_ban_middleware_fails_closed_when_status_lookup_fails(monkeypatch):
    status = AsyncMock(side_effect=RuntimeError("db offline"))
    monkeypatch.setattr(ban_middleware, "db", SimpleNamespace(status=status))
    monkeypatch.setattr(ban_middleware.time, "monotonic", lambda: 200.0)

    middleware = ban_middleware.UserBannedMiddleware()

    assert await middleware._get_status(1) == "active"


@pytest.mark.asyncio
async def test_ban_middleware_blocks_banned_events(monkeypatch):
    middleware = ban_middleware.UserBannedMiddleware()
    monkeypatch.setattr(middleware, "_get_status", AsyncMock(return_value="ban"))

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        chat=SimpleNamespace(type="private"),
        answer=AsyncMock(),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        answer=AsyncMock(),
    )
    inline_query = SimpleNamespace(from_user=SimpleNamespace(id=1))

    result = await middleware.on_pre_process_message(message, {})
    assert result is None
    message.answer.assert_awaited_once()

    result = await middleware.on_pre_process_callback_query(callback, {})
    assert result is None
    callback.answer.assert_awaited_once()

    result = await middleware.on_pre_process_inline_query(inline_query, {})
    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "method_name"),
    [
        (Mock(spec=Message), "on_pre_process_message"),
        (Mock(spec=CallbackQuery), "on_pre_process_callback_query"),
        (Mock(spec=InlineQuery), "on_pre_process_inline_query"),
    ],
)
async def test_ban_middleware_dispatches_by_event_type(monkeypatch, event, method_name):
    middleware = ban_middleware.UserBannedMiddleware()
    handler = AsyncMock(return_value="ok")
    hook = AsyncMock()
    monkeypatch.setattr(middleware, method_name, hook)

    assert await middleware(handler, event, {}) == "ok"
    hook.assert_awaited_once_with(event, {})
    handler.assert_awaited_once_with(event, {})


@pytest.mark.asyncio
async def test_private_chat_guard_passes_through_non_message_events():
    middleware = private_chat_guard.PrivateChatGuardMiddleware()
    handler = AsyncMock(return_value="handled")

    assert await middleware(handler, object(), {}) == "handled"
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_private_chat_guard_allows_private_messages_and_irrelevant_group_messages():
    middleware = private_chat_guard.PrivateChatGuardMiddleware()
    handler = AsyncMock(return_value="ok")

    private_event = Mock(spec=Message)
    private_event.chat = SimpleNamespace(type=ChatType.PRIVATE)
    private_event.from_user = SimpleNamespace(id=1, is_bot=False)
    private_event.text = "https://youtube.com/watch?v=demo"
    private_event.caption = None

    group_event = Mock(spec=Message)
    group_event.chat = SimpleNamespace(type=ChatType.SUPERGROUP)
    group_event.from_user = SimpleNamespace(id=1, is_bot=False)
    group_event.text = "hello there"
    group_event.caption = None

    assert await middleware(handler, private_event, {}) == "ok"
    assert await middleware(handler, group_event, {}) == "ok"
    assert handler.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["https://youtube.com/watch?v=demo", "https://soundcloud.com/artist/track", "https://pin.it/demo123"])
async def test_group_download_never_requires_private_chat(text):
    middleware = private_chat_guard.PrivateChatGuardMiddleware()
    handler = AsyncMock(return_value="handled")
    bot = SimpleNamespace(send_chat_action=AsyncMock(side_effect=RuntimeError("no private chat")))
    event = Mock(spec=Message)
    event.chat = SimpleNamespace(type=ChatType.SUPERGROUP)
    event.from_user = SimpleNamespace(id=8, is_bot=False)
    event.text = text
    event.caption = None
    assert await middleware(handler, event, {"bot": bot}) == "handled"
    bot.send_chat_action.assert_not_awaited()
    handler.assert_awaited_once_with(event, {"bot": bot})


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_type,automatic", [(ChatType.CHANNEL, False), (ChatType.SUPERGROUP, True)])
async def test_channel_broadcasts_still_ignored(chat_type, automatic):
    event = Mock(spec=Message)
    event.chat = SimpleNamespace(type=chat_type)
    event.is_automatic_forward = automatic
    handler = AsyncMock()
    assert await private_chat_guard.PrivateChatGuardMiddleware()(handler, event, {}) is None
    handler.assert_not_awaited()
