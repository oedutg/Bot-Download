"""Shared delivery for the two dedicated Telegram routers."""
from __future__ import annotations

import asyncio
import html
import re
import sqlite3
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
from middlewares.group_adult_guard import in_group, preference
from services.logger import logger
from services.platforms.adult_site_media import SiteError, download, extract, normalize


def _source(site, message):
    text = get_message_text(message) or ""
    if text.lstrip().startswith("/"):
        return None
    url = extract(site, text)
    if url:
        return url
    for field in ("entities", "caption_entities"):
        for entity in getattr(message, field, None) or ():
            url = normalize(site, getattr(entity, "url", None) or "")
            if url:
                return url
    return None



async def _video_send_metadata(file, info):
    import json
    from handlers.utils import get_bot_avatar_thumbnail

    data = {
        "width": info.get("width"),
        "height": info.get("height"),
        "duration": info.get("duration"),
    }

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries",
            "stream=width,height:format=duration",
            "-of", "json", str(file),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=20
        )

        if proc.returncode == 0:
            parsed = json.loads(stdout)
            streams = parsed.get("streams") or [{}]
            data["width"] = streams[0].get("width") or data["width"]
            data["height"] = streams[0].get("height") or data["height"]
            data["duration"] = (
                parsed.get("format", {}).get("duration")
                or data["duration"]
            )

    except (OSError, TimeoutError, ValueError, TypeError):
        pass
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()

    result = {}
    for key, value in data.items():
        try:
            number = int(float(value))
            if number > 0:
                result[key] = number
        except (ValueError, TypeError, OverflowError):
            pass

    preview = file.parent / "preview.jpg"
    proc = None

    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-ss", "2",
            "-i", str(file),
            "-frames:v", "1",
            "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
            "-q:v", "5",
            str(preview),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=20)

        if (
            proc.returncode == 0
            and preview.is_file()
            and 0 < preview.stat().st_size < 200_000
        ):
            result["thumbnail"] = FSInputFile(preview)
            result["cover"] = FSInputFile(preview)

    except (OSError, TimeoutError):
        pass
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()

    result["has_spoiler"] = True

    return result


def build_router(site: str, label: str) -> Router:
    router = Router(name=f"{site}_handler")
    logging = logger.bind(service=site)

    class SingleVideoLink(Filter):
        async def __call__(self, message: types.Message):
            source = _source(site, message)
            return {"source": source} if source else False

    @router.message(SingleVideoLink())
    @router.business_message(SingleVideoLink())
    @with_message_logging(site, "message")
    async def process(message: types.Message, source: str) -> None:
        user = message.from_user
        source = normalize(site, source)
        if not user or not source:
            return
        # The update middleware issues the moderation notice. Recheck policy
        # here so the dedicated route also fails closed if called separately.
        if in_group(message):
            try:
                if not await asyncio.to_thread(preference, message.chat.id):
                    return
            except sqlite3.Error:
                return
        if await cmd_mod.is_banned(user.id, message.chat.id):
            return
        if await should_skip_duplicate_business_message(message, bot, service_name=label, logger=logging):
            return
        lease = await claim_message_request(message, service=site, url=source)
        if lease is None:
            return
        business_id = getattr(message, "business_connection_id", None)
        status = lang = None
        try:
            settings = await load_user_settings(db, message)
            lang = settings.get("language") or await db.get_language(user.id)
            await react_to_message(message, "👾", business_id=business_id)
            await send_chat_action_if_needed(bot, message.chat.id, ChatAction.UPLOAD_VIDEO, business_id)
            if business_id is None:
                status = await message.answer(bm.downloading_video_status(lang=lang, platform=label))
            root = Path(OUTPUT_DIR)
            root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=f"{site}-", dir=root) as work:
                file, info = await download(site, source, Path(work), MAX_FILE_SIZE)
                await safe_edit_text(status, bm.uploading_status(lang=lang, platform=label))
                title = re.sub(r"\s+", " ", str(info.get("title") or ""))[:300]
                caption = bm.captions(settings.get("captions", "on"), html.escape(title), await get_bot_url(bot))
                markup = None
                if settings.get("url_button", "on") == "on":
                    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔗 URL", url=source)]])
                send = dict(caption=caption or None, parse_mode=ParseMode.HTML, reply_markup=markup,
                            allow_sending_without_reply=True)
                upload = FSInputFile(file, filename=f"{site}.mp4")
                if settings.get("as_document") == "on":
                    sent = await message.reply_document(document=upload, **send)
                else:
                    sent = await message.reply_video(video=upload, supports_streaming=True, **await _video_send_metadata(file, info), **send)
                if sent:
                    lease.mark_success()
                    await maybe_delete_user_message(message, settings.get("delete_message"))
        except SiteError as exc:
            logging.warning("Dedicated download failed: reason=%s", str(exc))
            if str(exc) == "size":
                await handle_video_too_large(message, business_id=business_id, lang=lang)
            else:
                await handle_download_error(message, business_id=business_id, lang=lang, platform=label)
        except Exception as exc:
            logging.warning("Dedicated request failed: type=%s", type(exc).__name__)
            await handle_download_error(message, business_id=business_id, lang=lang, platform=label)
        finally:
            try:
                await safe_delete_message(status)
            finally:
                lease.finish()

    return router
