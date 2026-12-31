"""Append the bot's group invite to successful, user-facing media deliveries.

The update scope limits ordinary sends to the request's destination. Cache
uploads, admin broadcasts and non-download messages are left alone. Inline
media edits/results are already user-facing. Native albums are left untouched
because sendMediaGroup does not support inline keyboards.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re
from urllib.parse import parse_qs, urlsplit

from aiogram import BaseMiddleware, types
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from i18n import get_locale, request_locale, t
from services.logger import get_log_context, logger

_MEDIA_SENDS = frozenset({"SendVideo", "SendPhoto", "SendAudio", "SendDocument", "SendAnimation", "SendVoice", "SendVideoNote"})
_MEDIA_RESULTS = frozenset({"photo", "video", "audio", "document", "voice", "gif", "mpeg4_gif"})
_CALLBACK_PREFIXES = ("audio:", "doc:", "reddit:doc:", "reddit:audio:", "fba:", "fbd:", "xv:", "ph:", "ep:", "audible:")
_URL = re.compile(r"https?://", re.I)


@dataclass
class DeliveryScope:
    chat_id: int
    locale: str | None = None


_scope: ContextVar[DeliveryScope | None] = ContextVar("download_invite_scope", default=None)


@contextmanager
def download_delivery(chat_id: int, locale: str | None = None):
    """Also used when a pending request is resumed outside its original update."""
    old = _scope.get()
    if old and old.chat_id == chat_id:
        yield old
        return
    token = _scope.set(DeliveryScope(chat_id, locale))
    try:
        yield _scope.get()
    finally:
        _scope.reset(token)


class DownloadInviteContextMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        message = getattr(event, "message", None) or getattr(event, "business_message", None)
        callback = getattr(event, "callback_query", None)
        if callback is not None and (callback.data or "").startswith(_CALLBACK_PREFIXES):
            message = callback.message
        elif message is not None:
            text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
            entities = list(getattr(message, "entities", None) or []) + list(getattr(message, "caption_entities", None) or [])
            if not (_URL.search(text) or any(_URL.search(e.url or "") for e in entities if getattr(e, "url", None)) or text.startswith("/start album_")):
                message = None
            elif text.startswith("/") and not text.startswith("/start album_"):
                message = None
        chat = getattr(message, "chat", None)
        if chat is None or chat.type not in {"private", "group", "supergroup"}:
            return await handler(event, data)
        with download_delivery(chat.id):
            return await handler(event, data)


def with_group_invite(markup, username: str, *, locale: str | None = None):
    """Keep all existing buttons and append at most one group invite."""
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username or ""):
        return markup
    if markup is not None and not isinstance(markup, types.InlineKeyboardMarkup):
        return markup
    rows = list(markup.inline_keyboard) if markup is not None else []
    target = f"https://t.me/{username}?startgroup=true"
    for row in rows:
        for button in row:
            try:
                parsed = urlsplit(button.url or "")
                if parsed.netloc.lower() == "t.me" and parsed.path.lower() == f"/{username.lower()}" and "startgroup" in parse_qs(parsed.query, keep_blank_values=True):
                    return markup
            except ValueError:
                continue
    button = types.InlineKeyboardButton(text=t("keyboards.inline_keyboards.start_keyboard.1ead3001", locale), url=target, style="success")
    return types.InlineKeyboardMarkup(inline_keyboard=[*rows, [button]])


async def _username(bot) -> str:
    try:
        # Bot.me() is cached by aiogram; do not hard-code production identity.
        me = await bot.me()
        return me.username if isinstance(me.username, str) else ""
    except Exception:
        logger.debug("Group invite: unable to resolve bot identity")
        return ""


async def invite_inline_results(bot, results, *, locale=None):
    """Decorate only delivered media results, not instructional articles."""
    def eligible(result):
        if getattr(result, "type", None) not in _MEDIA_RESULTS:
            return False
        markup = getattr(result, "reply_markup", None)
        return not any("?start=album_" in (b.url or "") for row in (markup.inline_keyboard if markup else []) for b in row)

    if not any(eligible(r) for r in results):
        return results
    username = await _username(bot)
    if not username:
        return results
    return [r.model_copy(update={"reply_markup": with_group_invite(r.reply_markup, username, locale=locale)})
            if eligible(r) else r for r in results]


class DownloadInviteSessionMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        name = type(method).__name__
        scope = _scope.get()
        is_delivery = scope is not None and str(getattr(method, "chat_id", "")) == str(scope.chat_id)
        locale = (scope.locale if scope else None) or request_locale() or get_locale()
        if name == "AnswerInlineQuery":
            results = await invite_inline_results(bot, method.results, locale=locale)
            return await make_request(bot, method.model_copy(update={"results": results}))
        if name == "AnswerGuestQuery":
            results = await invite_inline_results(bot, [method.result], locale=locale)
            return await make_request(bot, method.model_copy(update={"result": results[0]}))
        if (is_delivery and name in _MEDIA_SENDS) or (name == "EditMessageMedia" and getattr(method, "inline_message_id", None)):
            if name == "EditMessageMedia" and not request_locale():
                user_id = get_log_context().get("user_id")
                if user_id:
                    try:
                        from app_context import db
                        locale = await db.get_language(user_id) or locale
                    except Exception:
                        pass
            username = await _username(bot)
            if username:
                markup = with_group_invite(getattr(method, "reply_markup", None), username, locale=locale)
                method = method.model_copy(update={"reply_markup": markup})
            return await make_request(bot, method)
        return await make_request(bot, method)
