"""Keep broadcasts out of download handlers; joining the information channel is the access gate.

Retain the legacy class name for local deployments and middleware registration.
"""
from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import Message

# Legacy compatibility for callers that clear this cache on startup/tests.
_can_dm_cache: dict[int, tuple[float, bool]] = {}


class PrivateChatGuardMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and (
            event.chat.type == ChatType.CHANNEL
            or getattr(event, "is_automatic_forward", False) is True
        ):
            return None
        return await handler(event, data)
