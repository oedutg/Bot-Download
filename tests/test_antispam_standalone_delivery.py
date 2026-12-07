"""Ensure download delivery never depends on a link message still existing.

This is a stdlib-only static guard so it runs even if optional platform
dependencies cannot be installed in CI.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

DOWNLOAD_MODULES = (
    "handlers/instagram.py",
    "handlers/facebook.py",
    "handlers/universal.py",
    "handlers/youtube.py",
    "handlers/tiktok.py",
    "handlers/twitter.py",
    "handlers/threads.py",
    "handlers/pinterest.py",
    "handlers/spotify.py",
    "handlers/deezer.py",
    "handlers/soundcloud.py",
    "handlers/mediafire.py",
    "handlers/mega.py",
    "handlers/google_drive.py",
    "handlers/xvideos.py",
    "handlers/xvideos_actions.py",
    "handlers/pornhub.py",
    "handlers/eporner.py",
    "handlers/music.py",
    "handlers/media_download.py",
    "handlers/telegram_ui_utils.py",
    "services/media/delivery.py",
    "services/media/orchestration.py",
    # The onboarding middleware runs before the download handlers. It also
    # must not reply to a link that a moderation bot may have removed.
    "middlewares/private_chat_guard.py",
)


def is_incoming_message(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "message"
    if isinstance(node, ast.Attribute):
        return node.attr == "message"
    return False


class TestStandaloneDeliveryAfterLinkDeletion(unittest.TestCase):
    def test_all_source_replies_use_methods_protected_by_deleted_reply_middleware(self):
        # The old ban on reply shortcuts predated a shared session middleware.
        # Audit every shortcut or explicit reference against its send allowlist.
        middleware = ast.parse(
            (ROOT / "services/runtime/telegram_deleted_reply.py").read_text(encoding="utf-8")
        )
        supported = next(
            ast.literal_eval(node.value.args[0])
            for node in middleware.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_REPLYABLE_SEND_METHODS" for t in node.targets)
        )

        def telegram_method(name):
            suffix = name.partition("_")[2]
            return "Send" + ("".join(piece.capitalize() for piece in suffix.split("_")) or "Message")

        for name in DOWNLOAD_MODULES:
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("api.telegram.org/bot", source, f"{name} bypasses the shared Telegram session")
            tree = ast.parse(source, filename=name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and is_incoming_message(node.value):
                    if node.attr == "reply" or (
                        node.attr.startswith("reply_") and node.attr != "reply_to_message"
                    ):
                        self.assertIn(telegram_method(node.attr), supported, f"{name}:{node.lineno}")
                if isinstance(node, ast.Call) and any(
                    kw.arg in {"reply_parameters", "reply_to_message_id"} for kw in node.keywords
                ):
                    self.assertIsInstance(node.func, ast.Attribute, f"{name}:{node.lineno}")
                    self.assertTrue(node.func.attr.startswith(("answer", "reply", "send_")), f"{name}:{node.lineno}")
                    self.assertIn(telegram_method(node.func.attr), supported, f"{name}:{node.lineno}")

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
        # A reference may be mentioned solely to strip a legacy caller's kwargs.
        # The runtime tests also verify that the outbound method omits it.
        tree = ast.parse(code)
        uses = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == "reply_parameters"
        ]
        drops = [
            node.args[0] for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "pop" and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "kwargs" and node.args
        ]
        self.assertTrue(all(node in drops for node in uses))


if __name__ == "__main__":
    unittest.main()
