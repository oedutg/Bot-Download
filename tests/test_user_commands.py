from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import handlers
from handlers import media_download, user
from services.stats import chart


class DummyMessage:
    def __init__(self, user_id=1, chat_type="private"):
        self.from_user = SimpleNamespace(
            id=user_id,
            full_name="Tester",
            username="tester",
            language_code="uk",
        )
        self.chat = SimpleNamespace(id=100, type=chat_type)
        self.text = "payload"
        self.caption = None
        self.message_id = 10
        self.business_connection_id = None
        self._replies = []
        self.reply = AsyncMock(side_effect=self._collect_reply)
        self.answer = AsyncMock(side_effect=self._collect_reply)
        self.answer_photo = AsyncMock(side_effect=self._collect_reply)

    def _collect_reply(self, *args, **kwargs):
        self._replies.append((args, kwargs))


class DummyCallbackMessage:
    def __init__(self):
        self.chat = SimpleNamespace(id=100, type="private")
        self.answer_photo = AsyncMock()
        self.edit_media = AsyncMock()
        self.edit_text = AsyncMock()
        self.edit_reply_markup = AsyncMock()
        self.delete = AsyncMock()


class DummyCallback:
    def __init__(self, data="stats:Week:total"):
        self.data = data
        self.message = DummyCallbackMessage()
        self.from_user = SimpleNamespace(
            id=1,
            full_name="Tester",
            username="tester",
            language_code="uk",
            is_bot=False,
        )
        self.answer = AsyncMock()


@pytest.mark.asyncio
async def test_update_info_adds_new_user(monkeypatch):
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
    )

    monkeypatch.setattr(user, "db", fake_db)

    message = DummyMessage(user_id=42)
    await user.update_info(message)

    fake_db.upsert_chat.assert_awaited_once()
    _, kwargs = fake_db.upsert_chat.await_args
    assert kwargs["user_id"] == 42
    assert kwargs["user_name"] == "Tester"
    assert kwargs["user_username"] == "tester"
    assert kwargs["chat_type"] == "private"
    assert kwargs["status"] == "active"


@pytest.mark.asyncio
async def test_send_welcome(monkeypatch):
    monkeypatch.setattr(user.db, "get_language", AsyncMock(return_value="pt"))
    fake_send_analytics = AsyncMock()
    fake_update_info = AsyncMock()

    monkeypatch.setattr(user, "send_analytics", fake_send_analytics)
    monkeypatch.setattr(user, "update_info", fake_update_info)

    message = DummyMessage()
    await user.send_welcome(message)

    fake_send_analytics.assert_awaited_once()
    message.reply.assert_awaited_once()
    fake_update_info.assert_not_awaited()
    args, kwargs = message.reply.await_args
    assert "Envie um link" in args[0]
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "help_menu:help"


@pytest.mark.asyncio
async def test_send_welcome_deeplink_skips_default_welcome(monkeypatch):
    fake_send_analytics = AsyncMock()
    fake_update_info = AsyncMock()
    fake_process_deeplink = AsyncMock(return_value=True)

    monkeypatch.setattr(user, "send_analytics", fake_send_analytics)
    monkeypatch.setattr(user, "update_info", fake_update_info)
    monkeypatch.setattr(user, "_extract_start_payload", lambda _text: "album_token")
    monkeypatch.setattr(user, "_process_inline_album_deeplink", fake_process_deeplink)

    message = DummyMessage()
    message.text = "/start album_token"
    await user.send_welcome(message)

    fake_send_analytics.assert_awaited_once()
    fake_update_info.assert_awaited_once_with(message)
    fake_process_deeplink.assert_awaited_once_with(message, "album_token")
    message.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_welcome_replays_pending_request_in_private_context(monkeypatch):
    monkeypatch.setattr(user.db, "get_language", AsyncMock(return_value="pt"))
    fake_send_analytics = AsyncMock()
    fake_update_info = AsyncMock()
    fake_process_pending = AsyncMock()
    fake_bot = SimpleNamespace(delete_message=AsyncMock())

    monkeypatch.setattr(user, "send_analytics", fake_send_analytics)
    monkeypatch.setattr(user, "update_info", fake_update_info)
    monkeypatch.setattr(user, "bot", fake_bot)
    monkeypatch.setattr(user, "_process_pending_message", fake_process_pending)
    monkeypatch.setattr(
        user,
        "pop_pending",
        lambda _user_id: SimpleNamespace(
            service="youtube",
            url="https://youtu.be/demo",
            notice_chat_id=-100,
            notice_message_id=555,
        ),
    )

    message = DummyMessage()
    message.text = "/start"
    await user.send_welcome(message)

    fake_bot.delete_message.assert_awaited_once_with(-100, 555)
    fake_process_pending.assert_awaited_once()
    replayed_message = fake_process_pending.await_args.args[0]
    assert replayed_message.chat.id == message.chat.id
    assert replayed_message.chat.type == message.chat.type
    assert replayed_message.text == "https://youtu.be/demo"


@pytest.mark.asyncio
async def test_settings_menu_private(monkeypatch):
    fake_send_analytics = AsyncMock()
    fake_db = SimpleNamespace(
        user_settings=AsyncMock(return_value={"captions": "off"})
    )
    monkeypatch.setattr(user, "send_analytics", fake_send_analytics)
    monkeypatch.setattr(user, "db", fake_db)
    monkeypatch.setattr(user.kb, "return_settings_keyboard", lambda: "keyboard")

    message = DummyMessage(chat_type="private")
    await user.settings_menu(message)

    fake_send_analytics.assert_awaited_once()
    message.reply.assert_awaited_once()


@pytest.mark.asyncio
async def test_settings_menu_group(monkeypatch):
    fake_send_analytics = AsyncMock()
    fake_db = SimpleNamespace(user_settings=AsyncMock())
    monkeypatch.setattr(user, "send_analytics", fake_send_analytics)
    monkeypatch.setattr(user, "db", fake_db)

    message = DummyMessage(chat_type="group")
    await user.settings_menu(message)

    message.reply.assert_awaited_once()
    fake_db.user_settings.assert_not_called()


@pytest.mark.asyncio
async def test_stats_command_sends_photo(monkeypatch):
    monkeypatch.setattr(user.db, "get_language", AsyncMock(return_value="pt"))
    monkeypatch.setattr(user, "_render_stats", AsyncMock(return_value=(b"chart", "<b>Caption</b>")))
    monkeypatch.setattr(user.kb, "stats_keyboard", lambda period, mode, lang: ("keyboard", period, mode, lang))

    message = DummyMessage()
    await user.stats_command(message)

    message.answer_photo.assert_awaited_once()
    _, kwargs = message.answer_photo.await_args
    assert kwargs["caption"] == "<b>Caption</b>"
    assert kwargs["reply_markup"] == ("keyboard", "Week", "total", "pt")


@pytest.mark.asyncio
async def test_switch_stats_edits_existing_message(monkeypatch):
    monkeypatch.setattr(chart.db, "get_language", AsyncMock(return_value="pt"))
    monkeypatch.setattr(chart, "_render_stats", AsyncMock(return_value=(b"chart", "<b>Caption</b>")))
    monkeypatch.setattr(user.kb, "stats_keyboard", lambda period, mode, lang: ("keyboard", period, mode, lang))

    call = DummyCallback("stats:Month:split")
    await user.switch_stats(call)

    call.message.edit_media.assert_awaited_once()
    _, kwargs = call.message.edit_media.await_args
    assert kwargs["reply_markup"] == ("keyboard", "Month", "split", "pt")
    media = kwargs["media"]
    assert media.caption == "<b>Caption</b>"
    call.answer.assert_awaited_once_with()
    call.message.answer_photo.assert_not_awaited()
    call.message.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_stats_falls_back_when_edit_media_fails(monkeypatch):
    monkeypatch.setattr(chart.db, "get_language", AsyncMock(return_value="pt"))
    class FakeTelegramError(Exception):
        pass

    monkeypatch.setattr(chart, "TelegramBadRequest", FakeTelegramError)
    monkeypatch.setattr(chart, "TelegramAPIError", FakeTelegramError)
    monkeypatch.setattr(chart, "_render_stats", AsyncMock(return_value=(b"chart", "<b>Caption</b>")))
    monkeypatch.setattr(user.kb, "stats_keyboard", lambda period, mode, lang: ("keyboard", period, mode, lang))

    call = DummyCallback("stats:Year:total")
    call.message.edit_media.side_effect = FakeTelegramError("broken")

    await user.switch_stats(call)

    call.message.answer_photo.assert_awaited_once()
    call.message.delete.assert_awaited_once()
    call.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_switch_period_uses_total_mode(monkeypatch):
    monkeypatch.setattr(chart.db, "get_language", AsyncMock(return_value="pt"))
    monkeypatch.setattr(chart, "_render_stats", AsyncMock(return_value=(b"chart", "<b>Caption</b>")))
    monkeypatch.setattr(user.kb, "stats_keyboard", lambda period, mode, lang: ("keyboard", period, mode, lang))

    call = DummyCallback("date_Month")
    await user.switch_period(call)

    _, kwargs = call.message.edit_media.await_args
    assert kwargs["reply_markup"] == ("keyboard", "Month", "total", "pt")


@pytest.mark.asyncio
async def test_open_setting_rejects_invalid_callback_payload(monkeypatch):
    call = DummyCallback("settings:captions:extra")

    await user.open_setting(call)

    call.answer.assert_awaited_once()
    _, kwargs = call.answer.await_args
    assert kwargs["show_alert"] is True
    call.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_change_setting_rejects_invalid_callback_payload(monkeypatch):
    call = DummyCallback("setting:captions")
    fake_db = SimpleNamespace(set_user_setting=AsyncMock(), get_user_setting=AsyncMock())
    monkeypatch.setattr(user, "db", fake_db)

    await user.change_setting(call)

    call.answer.assert_awaited_once()
    _, kwargs = call.answer.await_args
    assert kwargs["show_alert"] is True
    fake_db.set_user_setting.assert_not_awaited()
    call.message.edit_reply_markup.assert_not_awaited()


@pytest.mark.asyncio
async def test_change_setting_group_non_admin_is_denied(monkeypatch):
    call = DummyCallback("setting:captions:on")
    call.message.chat = SimpleNamespace(id=-100500, type="supergroup")
    fake_db = SimpleNamespace(set_user_setting=AsyncMock(), get_user_setting=AsyncMock())
    monkeypatch.setattr(user, "db", fake_db)
    monkeypatch.setattr(user, "_is_group_admin", AsyncMock(return_value=False))

    await user.change_setting(call)

    call.answer.assert_awaited_once_with(user.bm.settings_admin_only(lang="pt"), show_alert=True)
    fake_db.set_user_setting.assert_not_awaited()
    call.message.edit_reply_markup.assert_not_awaited()


@pytest.mark.asyncio
async def test_change_setting_group_admin_targets_chat(monkeypatch):
    call = DummyCallback("setting:captions:on")
    call.message.chat = SimpleNamespace(id=-100500, type="supergroup")
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
        set_user_setting=AsyncMock(),
        get_user_setting=AsyncMock(return_value="on"),
    )
    monkeypatch.setattr(user, "db", fake_db)
    monkeypatch.setattr(user, "_is_group_admin", AsyncMock(return_value=True))

    await user.change_setting(call)

    fake_db.set_user_setting.assert_awaited_once_with(user_id=-100500, field="captions", value="on")
    call.message.edit_reply_markup.assert_awaited_once()


@pytest.mark.asyncio
async def test_change_setting_handles_invalid_db_setting_value(monkeypatch):
    call = DummyCallback("setting:captions:on")
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
        set_user_setting=AsyncMock(side_effect=ValueError("bad value")),
        get_user_setting=AsyncMock(),
    )
    monkeypatch.setattr(user, "db", fake_db)

    await user.change_setting(call)

    call.answer.assert_awaited_once()
    _, kwargs = call.answer.await_args
    assert kwargs["show_alert"] is True
    call.message.edit_reply_markup.assert_not_awaited()


@pytest.mark.asyncio
async def test_change_setting_ensures_entities_and_updates_keyboard(monkeypatch):
    call = DummyCallback("setting:captions:on")
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
        set_user_setting=AsyncMock(),
        get_user_setting=AsyncMock(return_value="on"),
    )
    monkeypatch.setattr(user, "db", fake_db)

    await user.change_setting(call)

    assert fake_db.upsert_chat.await_count == 1
    fake_db.set_user_setting.assert_awaited_once_with(user_id=1, field="captions", value="on")
    fake_db.get_user_setting.assert_awaited_once_with(user_id=1, field="captions")
    call.message.edit_reply_markup.assert_awaited_once()
    call.answer.assert_awaited()


@pytest.mark.asyncio
async def test_change_setting_treats_message_not_modified_as_success(monkeypatch):
    class FakeTelegramBadRequest(Exception):
        pass

    call = DummyCallback("setting:captions:on")
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
        set_user_setting=AsyncMock(),
        get_user_setting=AsyncMock(return_value="on"),
    )
    monkeypatch.setattr(user, "db", fake_db)
    monkeypatch.setattr(user, "TelegramBadRequest", FakeTelegramBadRequest)
    call.message.edit_reply_markup.side_effect = FakeTelegramBadRequest("Bad Request: message is not modified")

    await user.change_setting(call)

    call.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_change_setting_handles_unexpected_db_error(monkeypatch):
    call = DummyCallback("setting:captions:on")
    fake_db = SimpleNamespace(
        upsert_chat=AsyncMock(),
        set_user_setting=AsyncMock(side_effect=RuntimeError("db down")),
        get_user_setting=AsyncMock(),
    )
    monkeypatch.setattr(user, "db", fake_db)

    await user.change_setting(call)

    call.message.edit_reply_markup.assert_not_awaited()
    call.answer.assert_awaited_once()
    _, kwargs = call.answer.await_args
    assert kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_process_pending_message_dispatches_soundcloud(monkeypatch):
    message = DummyMessage()
    message.text = "https://soundcloud.com/artist/track"
    process_soundcloud_url = AsyncMock()

    monkeypatch.setattr(handlers.soundcloud, "process_soundcloud_url", process_soundcloud_url)

    await user._process_pending_message(message)

    process_soundcloud_url.assert_awaited_once_with(message, url="https://soundcloud.com/artist/track")


@pytest.mark.asyncio
async def test_process_pending_message_dispatches_pinterest(monkeypatch):
    message = DummyMessage()
    message.text = "https://pin.it/demo123"
    process_pinterest_url = AsyncMock()

    monkeypatch.setattr(handlers.pinterest, "process_pinterest_url", process_pinterest_url)

    await user._process_pending_message(message)

    process_pinterest_url.assert_awaited_once_with(message, url="https://pin.it/demo123")


@pytest.mark.asyncio
async def test_process_pending_message_dispatches_threads(monkeypatch):
    message = SimpleNamespace(text="https://www.threads.com/@demo/post/Abc_123", caption=None)
    process_threads_url = AsyncMock()
    monkeypatch.setattr(handlers.threads, "process_threads_url", process_threads_url)

    await user._process_pending_message(message)

    process_threads_url.assert_awaited_once_with(message, url="https://www.threads.com/@demo/post/Abc_123")


@pytest.mark.asyncio
async def test_process_pending_message_dispatches_youtube_music(monkeypatch):
    message = DummyMessage()
    message.text = "https://music.youtube.com/watch?v=abc123"
    download_music = AsyncMock()
    download_video = AsyncMock()

    monkeypatch.setattr(handlers.youtube, "download_music", download_music)
    monkeypatch.setattr(handlers.youtube, "download_video", download_video)

    await user._process_pending_message(message)

    download_music.assert_awaited_once_with(message, direct_url="https://music.youtube.com/watch?v=abc123")
    download_video.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_pending_message_dispatches_spotify(monkeypatch):
    message = DummyMessage()
    message.text = "https://open.spotify.com/track/abc123?si=demo"
    process_spotify_url = AsyncMock()

    monkeypatch.setattr(handlers.spotify, "process_spotify_url", process_spotify_url)

    await user._process_pending_message(message)

    process_spotify_url.assert_awaited_once_with(
        message, url="https://open.spotify.com/track/abc123"
    )


@pytest.mark.asyncio
async def test_process_batch_links_dispatches_each_supported_link(monkeypatch):
    monkeypatch.setattr(media_download.db, "get_language", AsyncMock(return_value="pt"))
    message = DummyMessage()
    message.text = "https://youtu.be/demo and https://pin.it/demo123"
    status = SimpleNamespace()
    message.answer = AsyncMock(return_value=status)
    edit = AsyncMock()
    monkeypatch.setattr(media_download, "safe_edit_text", edit)
    monkeypatch.setattr(media_download, "safe_delete_message", AsyncMock())
    monkeypatch.setattr(media_download, "_BATCH_STATUS_DELETE_DELAY", 0)
    youtube = SimpleNamespace(service="youtube", deliver=AsyncMock())
    pinterest = SimpleNamespace(service="pinterest", deliver=AsyncMock())
    monkeypatch.setattr(media_download, "_resolve_batch_concurrency", lambda: 1)
    monkeypatch.setattr(media_download, "send_analytics", AsyncMock())
    monkeypatch.setattr(media_download, "update_info", AsyncMock())

    await user.process_batch_links(message, batch_items=[youtube, pinterest], batch_total=2)

    youtube.deliver.assert_awaited_once_with({})
    pinterest.deliver.assert_awaited_once_with({})
    message.answer.assert_awaited_once()
    assert '<tg-emoji emoji-id="6323328338123293863">' in message.answer.await_args.args[0]
    edit.assert_awaited_once()
    assert edit.await_args.args[0] is status
    assert '<tg-emoji emoji-id="5866355487255039002">' in edit.await_args.args[1]
    assert edit.await_args.kwargs["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_process_batch_links_can_run_parallel_when_load_is_low(monkeypatch):
    monkeypatch.setattr(media_download.db, "get_language", AsyncMock(return_value="pt"))
    message = DummyMessage()
    message.text = "https://youtu.be/demo and https://pin.it/demo123"
    status = SimpleNamespace()
    message.answer = AsyncMock(return_value=status)
    edit = AsyncMock()
    monkeypatch.setattr(media_download, "safe_edit_text", edit)
    monkeypatch.setattr(media_download, "safe_delete_message", AsyncMock())
    monkeypatch.setattr(media_download, "_BATCH_STATUS_DELETE_DELAY", 0)
    youtube = SimpleNamespace(service="youtube", deliver=AsyncMock())
    pinterest = SimpleNamespace(service="pinterest", deliver=AsyncMock())
    monkeypatch.setattr(media_download, "_resolve_batch_concurrency", lambda: 2)
    monkeypatch.setattr(media_download, "send_analytics", AsyncMock())
    monkeypatch.setattr(media_download, "update_info", AsyncMock())

    await user.process_batch_links(message, batch_items=[youtube, pinterest], batch_total=2)

    youtube.deliver.assert_awaited_once_with({})
    pinterest.deliver.assert_awaited_once_with({})
    message.answer.assert_awaited_once()
    assert '<tg-emoji emoji-id="6323328338123293863">' in message.answer.await_args.args[0]
    edit.assert_awaited_once()
    assert edit.await_args.args[0] is status
    assert '<tg-emoji emoji-id="5866355487255039002">' in edit.await_args.args[1]
    assert edit.await_args.kwargs["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_help_command_shows_help_categories(monkeypatch):
    monkeypatch.setattr(user.db, "get_language", AsyncMock(return_value="pt"))
    message = DummyMessage()

    await user.send_help(message)

    message.reply.assert_awaited_once()
    args, kwargs = message.reply.await_args
    assert "Central de ajuda" in args[0]
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "help_menu:downloads"
    assert kwargs["parse_mode"] == "HTML"
