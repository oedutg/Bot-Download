"""Regression checks for delivery when a moderation bot removes the source link.

Standalone media/error sends must not attach a reply. Other handlers may
preserve conversational replies through the centrally registered fallback.
Use stdlib fakes so the guard runs without optional platform dependencies.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, replace
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock

ROOT = Path(__file__).resolve().parents[1]


class TelegramBadRequest(Exception):
    pass


@dataclass
class SendVideo:
    chat_id: int = -100123
    message_thread_id: int = 7
    business_connection_id: str = "business"
    video: str = "cached-video"
    caption: str = "caption"
    reply_markup: str = "keyboard"
    reply_parameters: object = 42
    reply_to_message_id: int | None = None

    def model_copy(self, *, update):
        return replace(self, **update)


@dataclass
class EditMessageText(SendVideo):
    pass


def load_fallback():
    path = ROOT / "services/runtime/telegram_deleted_reply.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tree.body = [
        node for node in tree.body
        if not isinstance(node, ast.ImportFrom) or node.module == "__future__"
    ]
    scope = {
        "BaseRequestMiddleware": object,
        "TelegramBadRequest": TelegramBadRequest,
        "logging": Mock(),
    }
    exec(compile(tree, str(path), "exec"), scope)
    return scope["DeletedReplyFallbackMiddleware"]()


class TestStandaloneDeliveryAfterLinkDeletion(unittest.IsolatedAsyncioTestCase):
    def test_fallback_registered_on_bot_session(self):
        code = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("session.middleware(DeletedReplyFallbackMiddleware())", code)
        self.assertIn("Bot(token=bot_token, default=default, session=session)", code)

    def test_shared_media_sender_does_not_attach_deleted_message_id(self):
        code = (ROOT / "services/media/delivery.py").read_text(encoding="utf-8")
        self.assertNotIn('"reply_to_message_id"', code)
        self.assertIn("message.answer_media_group(**send_kwargs)", code)
        self.assertIn("message.answer_video(", code)
        self.assertIn("message.answer_document(", code)

    def test_download_error_messages_are_standalone(self):
        code = (ROOT / "handlers/telegram_ui_utils.py").read_text(encoding="utf-8")
        self.assertIn('method: str = "answer"', code)
        self.assertIn('safe_method = method.replace("reply", "answer"', code)
        tree = ast.parse(code)
        helper = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                      and node.name == "_send_with_reaction")
        for node in ast.walk(helper):
            if isinstance(node, ast.Dict):
                keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
                self.assertFalse(keys & {"reply_parameters", "reply_to_message_id"})

    async def test_missing_reply_retries_once_and_preserves_payload(self):
        middleware = load_fallback()
        bot = object()
        method = SendVideo(reply_to_message_id=12)
        succeeded = object()
        request = AsyncMock(side_effect=[
            TelegramBadRequest("message to be replied not found"), succeeded
        ])
        self.assertIs(await middleware(request, bot, method), succeeded)
        self.assertEqual(request.await_count, 2)
        self.assertEqual(request.await_args_list[0].args, (bot, method))
        retried = request.await_args_list[1].args[1]
        self.assertEqual(retried, replace(method, reply_parameters=None, reply_to_message_id=None))
        self.assertEqual(method.reply_parameters, 42)
        self.assertEqual(method.reply_to_message_id, 12)

    async def test_normal_reply_and_standalone_send_are_not_duplicated(self):
        for method in (SendVideo(), SendVideo(reply_parameters=None)):
            request = AsyncMock(return_value="sent")
            self.assertEqual(await load_fallback()(request, object(), method), "sent")
            request.assert_awaited_once()

    async def test_unrelated_error_and_edits_are_not_retried(self):
        cases = [
            (SendVideo(), "file is too big"),
            (EditMessageText(), "message to be replied not found"),
            (SendVideo(reply_parameters=None), "message to be replied not found"),
        ]
        for method, error in cases:
            request = AsyncMock(side_effect=TelegramBadRequest(error))
            with self.assertRaisesRegex(TelegramBadRequest, error):
                await load_fallback()(request, object(), method)
            request.assert_awaited_once()

    async def test_failed_retry_is_propagated(self):
        request = AsyncMock(side_effect=[
            TelegramBadRequest("message to be replied not found"),
            TelegramBadRequest("chat not found"),
        ])
        with self.assertRaisesRegex(TelegramBadRequest, "chat not found"):
            await load_fallback()(request, object(), SendVideo())
        self.assertEqual(request.await_count, 2)


if __name__ == "__main__":
    unittest.main()
