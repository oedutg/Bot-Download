from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import main as main_module


@pytest.mark.asyncio
async def test_main_closes_resources_when_init_fails(monkeypatch):
    monkeypatch.setattr(main_module.bot, "get_me", AsyncMock(return_value=SimpleNamespace(username="TestBot")))
    monkeypatch.setattr(main_module.bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(main_module.db, "init_db", AsyncMock(side_effect=RuntimeError("boom")))
    monkeypatch.setattr(main_module, "start_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "stop_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "shutdown_download_queue", AsyncMock())
    monkeypatch.setattr(main_module, "close_http_session", AsyncMock())
    monkeypatch.setattr(main_module.session, "close", AsyncMock())
    monkeypatch.setattr(main_module, "set_app_context", lambda **_kwargs: None)

    with pytest.raises(RuntimeError, match="boom"):
        await main_module.main()

    main_module.start_analytics_workers.assert_not_awaited()
    main_module.stop_analytics_workers.assert_not_awaited()
    main_module.shutdown_download_queue.assert_awaited_once()
    main_module.close_http_session.assert_awaited_once()
    main_module.session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_main_applies_webhook_backpressure_settings(monkeypatch):
    monkeypatch.setattr(main_module.bot, "get_me", AsyncMock(return_value=SimpleNamespace(username="TestBot")))
    monkeypatch.setattr(main_module.bot, "set_my_commands", AsyncMock())
    monkeypatch.setattr(main_module.bot, "set_webhook", AsyncMock())
    monkeypatch.setattr(main_module.bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(main_module.db, "init_db", AsyncMock())
    monkeypatch.setattr(main_module, "start_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "stop_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "shutdown_download_queue", AsyncMock())
    monkeypatch.setattr(main_module, "close_http_session", AsyncMock())
    monkeypatch.setattr(main_module.session, "close", AsyncMock())
    monkeypatch.setattr(main_module, "set_app_context", lambda **_kwargs: None)
    monkeypatch.setattr(main_module, "crontab", Mock())
    monkeypatch.setattr(main_module.dp, "include_router", Mock())
    monkeypatch.setattr(main_module.dp.message, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp.callback_query, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp.inline_query, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp, "resolve_used_update_types", Mock(return_value=["message", "callback_query"]))
    for observer in (main_module.dp.update, main_module.dp.business_message,
                     main_module.dp.my_chat_member, main_module.dp.chat_member):
        monkeypatch.setattr(observer, "outer_middleware", Mock())
    monkeypatch.setattr(main_module, "SimpleRequestHandler", Mock())
    monkeypatch.setattr(main_module, "setup_application", Mock())
    runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock())
    monkeypatch.setattr(main_module.web, "AppRunner", Mock(return_value=runner))
    site = SimpleNamespace(start=AsyncMock(side_effect=RuntimeError("stop-webhook")))
    monkeypatch.setattr(main_module.web, "TCPSite", Mock(return_value=site))

    with pytest.raises(RuntimeError, match="stop-webhook"):
        await main_module.main()

    main_module.bot.set_webhook.assert_awaited_once_with(
        url=f"{main_module.WEBHOOK_URL.rstrip('/')}{main_module.WEBHOOK_PATH}",
        secret_token=main_module.WEBHOOK_SECRET,
        allowed_updates=["message", "callback_query"],
        max_connections=200,
        drop_pending_updates=False,
    )
    runner.cleanup.assert_awaited_once()
    main_module.bot.delete_webhook.assert_awaited_once()


@pytest.mark.asyncio
async def test_main_registers_one_shared_middleware_instance_per_class(monkeypatch):
    import middlewares

    monkeypatch.setattr(main_module.bot, "get_me", AsyncMock(return_value=SimpleNamespace(username="TestBot")))
    monkeypatch.setattr(main_module.bot, "set_my_commands", AsyncMock())
    monkeypatch.setattr(main_module.bot, "set_webhook", AsyncMock())
    monkeypatch.setattr(main_module.bot, "delete_webhook", AsyncMock())
    monkeypatch.setattr(main_module.db, "init_db", AsyncMock())
    monkeypatch.setattr(main_module, "start_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "stop_analytics_workers", AsyncMock())
    monkeypatch.setattr(main_module, "shutdown_download_queue", AsyncMock())
    monkeypatch.setattr(main_module, "close_http_session", AsyncMock())
    monkeypatch.setattr(main_module.session, "close", AsyncMock())
    monkeypatch.setattr(main_module, "set_app_context", lambda **_kwargs: None)
    monkeypatch.setattr(main_module, "crontab", Mock())
    monkeypatch.setattr(main_module.dp, "include_router", Mock())
    monkeypatch.setattr(main_module.dp.message, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp.callback_query, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp.inline_query, "outer_middleware", Mock())
    monkeypatch.setattr(main_module.dp, "resolve_used_update_types", Mock(return_value=["message"]))
    for observer in (main_module.dp.update, main_module.dp.business_message,
                     main_module.dp.my_chat_member, main_module.dp.chat_member):
        monkeypatch.setattr(observer, "outer_middleware", Mock())
    monkeypatch.setattr(main_module, "SimpleRequestHandler", Mock())
    monkeypatch.setattr(main_module, "setup_application", Mock())
    runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock())
    monkeypatch.setattr(main_module.web, "AppRunner", Mock(return_value=runner))
    site = SimpleNamespace(start=AsyncMock(side_effect=RuntimeError("stop-webhook")))
    monkeypatch.setattr(main_module.web, "TCPSite", Mock(return_value=site))

    with pytest.raises(RuntimeError, match="stop-webhook"):
        await main_module.main()

    message_instances = [call.args[0] for call in main_module.dp.message.outer_middleware.call_args_list]
    callback_instances = [call.args[0] for call in main_module.dp.callback_query.outer_middleware.call_args_list]
    inline_instances = [call.args[0] for call in main_module.dp.inline_query.outer_middleware.call_args_list]

    assert len(message_instances) == len(middlewares.__all__)
    assert len(callback_instances) == len(middlewares.__all__)
    assert len(inline_instances) == len(middlewares.__all__)
    for middleware_cls, message_mw, callback_mw, inline_mw in zip(
        middlewares.__all__, message_instances, callback_instances, inline_instances
    ):
        assert isinstance(message_mw, getattr(middlewares, middleware_cls))
        assert message_mw is callback_mw
        assert message_mw is inline_mw
