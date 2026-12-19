"""Dedicated Telegram router for public VK videos and clips."""
from __future__ import annotations

import html
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from aiogram import Router, types
from aiogram.enums import ChatAction, ParseMode
from aiogram.filters import Filter
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import messages as bm
from app_context import bot, db
from config import MAX_FILE_SIZE, OUTPUT_DIR
from handlers import commands as cmd_mod
from handlers.request_dedupe import claim_message_request
from handlers.utils import (
    get_bot_url, get_message_text, handle_download_error, handle_video_too_large,
    load_user_settings, maybe_delete_user_message, react_to_message, safe_delete_message,
    safe_edit_text, send_chat_action_if_needed, should_skip_duplicate_business_message,
    with_message_logging,
)
from services.logger import logger
from services.platforms.vk_media import VKError, download_vk, extract_vk_url, resolve_vk_url

router = Router(name="vk_handler")
logging = logger.bind(service="vk")


class VKLink(Filter):
    async def __call__(self, message: types.Message) -> bool:
        text = get_message_text(message) or ""
        return not text.lstrip().startswith("/") and bool(extract_vk_url(text))


def _dimension(data, key):
    value = data.get(key)
    return int(value) if isinstance(value, (int, float)) and 0 < value <= 100000 else None


@router.message(VKLink())
@router.business_message(VKLink())
@with_message_logging("vk", "message")
async def process_vk_link(message: types.Message, direct_url: str | None = None) -> None:
    user = message.from_user
    source = extract_vk_url(direct_url or get_message_text(message))
    if not user or not source or await cmd_mod.is_banned(user.id, message.chat.id):
        return
    if await should_skip_duplicate_business_message(message, bot, service_name="VK", logger=logging):
        return
    lease = await claim_message_request(message, service="vk", url=source)
    if lease is None:
        return

    business_id = getattr(message, "business_connection_id", None)
    status = None
    lang = None
    try:
        settings = await load_user_settings(db, message)
        lang = settings.get("language") or await db.get_language(user.id)
        await react_to_message(message, "👾", business_id=business_id)
        await send_chat_action_if_needed(bot, message.chat.id, ChatAction.UPLOAD_VIDEO, business_id)
        if business_id is None:
            status = await message.answer(bm.downloading_video_status(lang=lang))
        url = await resolve_vk_url(source)
        root = Path(OUTPUT_DIR)
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="vk-", dir=root) as work:
            file, info = await download_vk(url, Path(work), MAX_FILE_SIZE)
            await safe_edit_text(status, bm.uploading_status(lang=lang))
            title = re.sub(r"\s+", " ", str(info.get("title") or ""))[:300]
            caption = bm.captions(settings.get("captions", "on"), html.escape(title), await get_bot_url(bot))
            markup = None
            if settings.get("url_button", "on") == "on":
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔗 URL", url=url)]])
            send = dict(
                caption=caption or None, parse_mode=ParseMode.HTML, reply_markup=markup,
                allow_sending_without_reply=True,
            )
            if settings.get("as_document") == "on":
                sent = await message.answer_document(document=FSInputFile(file, filename="vk.mp4"), **send)
            else:
                sent = await message.answer_video(
                    video=FSInputFile(file, filename="vk.mp4"), supports_streaming=True,
                    width=_dimension(info, "width"), height=_dimension(info, "height"),
                    duration=_dimension(info, "duration"), **send,
                )
            if sent:
                lease.mark_success()
                await maybe_delete_user_message(message, settings.get("delete_message"))
    except VKError as exc:
        logging.warning("VK download failed: reason=%s", str(exc))
        if str(exc) == "size":
            await handle_video_too_large(message, business_id=business_id, lang=lang)
        else:
            await handle_download_error(message, business_id=business_id, lang=lang)
    except Exception as exc:
        logging.warning("VK request failed: type=%s", type(exc).__name__)
        await handle_download_error(message, business_id=business_id, lang=lang)
    finally:
        try:
            await safe_delete_message(status)
        finally:
            lease.finish()
