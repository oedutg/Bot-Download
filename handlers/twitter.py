import asyncio
import os
import re
import html
import json
from typing import Optional

from aiogram import F, Router, types
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile, InputMediaPhoto, InputMediaVideo, URLInputFile

import keyboards as kb
import messages as bm
from app_context import bot, db, send_analytics
from config import CHANNEL_ID, MAX_FILE_SIZE, OUTPUT_DIR
from handlers.deps import build_handler_dependencies
from handlers.inline_utils import register_inline_send_handlers
from handlers.request_dedupe import claim_message_request
from handlers.twitter_inline import handle_twitter_inline_query, send_inline_twitter_media
from handlers.utils import (
    handle_download_error,
    get_bot_url,
    get_message_text,
    load_user_settings,
    maybe_delete_user_message,
    react_to_message,
    safe_delete_message,
    safe_edit_text,
    should_skip_duplicate_business_message,
    with_message_logging,
)
from services.logger import logger as logging
from services.platforms.twitter_media import download_twitter_media

logging = logging.bind(service="twitter")
_TWITTER_LINK_REGEX = r"(https?://(www\.)?(twitter|x)\.com/\S+|https?://t\.co/\S+)"

router = Router()


async def fetch_twitter_text_post(url: str) -> Optional[str]:
    """Obtém o texto de uma publicação pública do X."""
    import aiohttp
    from urllib.parse import urlparse

    match = re.search(r"/status/(\d+)", url)
    parsed = urlparse(url)

    if match:
        username = parsed.path.strip("/").split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
            api_url = (
                f"https://api.fxtwitter.com/{username}/status/"
                f"{match.group(1)}"
            )

            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        api_url,
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as response:
                        if response.status == 200:
                            data = await response.json()
                            tweet = data.get("tweet") or {}
                            text = tweet.get("text") or ""
                            if text.strip():
                                return text.strip()
            except Exception as exc:
                logging.warning("FxTwitter text failed: %s", exc)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://publish.twitter.com/oembed",
                params={"url": url, "omit_script": "true"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if response.status != 200:
                    return None

                data = await response.json()
                embed_html = data.get("html") or ""

        match = re.search(
            r"<p[^>]*>(.*?)</p>",
            embed_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None

        post_text = re.sub(
            r"<br\s*/?>", "\n", match.group(1),
            flags=re.IGNORECASE,
        )
        post_text = re.sub(r"<[^>]+>", "", post_text)
        return html.unescape(post_text).strip() or None

    except Exception as exc:
        logging.warning("Twitter oEmbed text fallback failed: %s", exc)
        return None


def _twitter_single_cache_key(url: str, user_id: int) -> str | None:
    match = re.search(r"/status/(\d+)", url)
    return f"twitter:message:v1:{user_id}:{match.group(1)}" if match else None


async def _try_cached_twitter(message, url, settings, bot_url, lang):
    key = _twitter_single_cache_key(url, message.from_user.id)
    if not key:
        return False
    raw = await db.get_file_id(key)
    if not raw:
        return False
    try:
        cached = json.loads(raw)
        kind, file_id = cached["kind"], cached["file_id"]
        if kind not in {"photo", "video"} or not isinstance(file_id, str) or not file_id:
            return False
        caption = bm.captions(settings.get("captions", "on"), cached.get("description"), bot_url)
        keyboard = kb.return_video_info_keyboard(None, cached.get("likes"), cached.get("replies"),
                    cached.get("retweets"), None, url, settings, lang=lang, has_video=kind == "video",
                    platform="twitter")
        send = message.reply_video if kind == "video" else message.reply_photo
        kwargs = {kind: file_id, "caption": caption, "parse_mode": ParseMode.HTML,
                  "reply_markup": keyboard, "allow_sending_without_reply": True}
        if kind == "video":
            kwargs["supports_streaming"] = True
        sent = await send(**kwargs)
        return bool(sent and getattr(sent, kind, None))
    except (ValueError, TypeError, KeyError, AttributeError, TelegramBadRequest):
        return False


@router.message(
    F.text.regexp(_TWITTER_LINK_REGEX, mode="search") | (F.caption & F.caption.regexp(_TWITTER_LINK_REGEX, mode="search"))
)
@with_message_logging("twitter", "message")
async def handle_twitter_message(message: types.Message, **kwargs):
    business_id = getattr(message, "business_connection_id", None)
    if await should_skip_duplicate_business_message(message, bot, service_name="Twitter", logger=logging):
        return

    text = get_message_text(message)
    match = re.search(_TWITTER_LINK_REGEX, text)
    if not match:
        return

    url = match.group(0)
    user_settings = await load_user_settings(db, message)
    bot_url = await get_bot_url(bot)
    request_lease = None

    status_message = None
    from tempfile import mkdtemp
    from shutil import rmtree
    request_dir = None
    local_files_to_clean = []

    try:
        request_lease = await claim_message_request(message, service="twitter", url=url)
        if request_lease is None:
            return

        await react_to_message(message, "👾", business_id=business_id)

        if business_id:
            await bot.send_chat_action(message.chat.id, ChatAction.RECORD_VIDEO, business_connection_id=business_id)
        else:
            await bot.send_chat_action(message.chat.id, ChatAction.RECORD_VIDEO)

        user_lang = await db.get_language(message.from_user.id)
        status_message = await message.reply(
            bm.downloading_video_status(lang=user_lang, platform='X/Twitter'),
            allow_sending_without_reply=True,
        )

        if await _try_cached_twitter(message, url, user_settings, bot_url, user_lang):
            request_lease.mark_success()
            await safe_delete_message(status_message)
            await maybe_delete_user_message(message, user_settings.get("delete_message"))
            return
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        request_dir = mkdtemp(prefix='twitter-request-', dir=OUTPUT_DIR)
        media_result = await download_twitter_media(url, output_dir=request_dir)
        if not media_result or not media_result.media_list:
            if status_message:
                await safe_delete_message(status_message)

            post_text = await fetch_twitter_text_post(url)
            if post_text:
                reply_markup = kb.return_video_info_keyboard(
                    None,
                    None,
                    None,
                    None,
                    None,
                    url,
                    user_settings,
                    lang=user_lang,
                    has_video=False,
                    platform="twitter",
                )

                text_caption = bm.captions(
                    user_settings.get("captions", "on"),
                    post_text,
                    bot_url,
                    limit=4096,
                )

                await message.reply(
                    text_caption,
                    allow_sending_without_reply=True,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                    reply_markup=reply_markup,
                )
                await react_to_message(message, "👍", business_id=business_id)
                return

            await handle_download_error(message, business_id=business_id)
            await react_to_message(message, "👎", business_id=business_id)
            return

        for item in media_result.media_list:
            if os.path.exists(item.url):
                local_files_to_clean.append(item.url)
            if item.thumb and os.path.exists(item.thumb):
                local_files_to_clean.append(item.thumb)

        await safe_edit_text(status_message, bm.uploading_status(lang=user_lang, platform="X/Twitter"))

        caption = bm.captions(
            user_settings.get("captions", "on"),
            media_result.description,
            bot_url,
        )

        reply_markup = kb.return_video_info_keyboard(
            None,
            media_result.likes,
            media_result.replies,
            media_result.retweets,
            None,
            url,
            user_settings,
        )

        if len(media_result.media_list) == 1:
            item = media_result.media_list[0]
            is_local = os.path.exists(item.url)
            file_input = FSInputFile(item.url) if is_local else URLInputFile(item.url)

            if item.type == "video":
                thumb_input = FSInputFile(item.thumb) if item.thumb and os.path.exists(item.thumb) else None
                sent = await message.reply_video(
                    video=file_input,
                    allow_sending_without_reply=True,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    thumbnail=thumb_input,
                    width=item.width or 1280,
                    height=item.height or 720,
                    duration=item.duration or 0,
                    reply_markup=reply_markup,
                    supports_streaming=True,
                )
            else:
                sent = await message.reply_photo(
                    photo=file_input,
                    allow_sending_without_reply=True,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            cache_key = _twitter_single_cache_key(url, message.from_user.id)
            sent_media = getattr(sent, item.type, None)
            if cache_key and sent_media:
                file_id = sent_media.file_id if item.type == "video" else sent_media[-1].file_id
                await db.add_file(cache_key, json.dumps({
                    "kind": item.type, "file_id": file_id, "description": media_result.description,
                    "likes": media_result.likes, "replies": media_result.replies,
                    "retweets": media_result.retweets,
                }), "twitter_manifest")
        else:
            media_group = []
            for idx, item in enumerate(media_result.media_list):
                is_local = os.path.exists(item.url)
                item_caption = caption if idx == 0 else None

                if item.type == "video":
                    file_input = FSInputFile(item.url) if is_local else URLInputFile(item.url)
                    media_group.append(
                        InputMediaVideo(
                            media=file_input,
                            caption=item_caption,
                            parse_mode=ParseMode.HTML,
                            width=item.width or 1280,
                            height=item.height or 720,
                            duration=item.duration or None,
                            supports_streaming=True,
                        )
                    )
                else:
                    file_input = FSInputFile(item.url) if is_local else URLInputFile(item.url)
                    media_group.append(
                        InputMediaPhoto(
                            media=file_input,
                            caption=item_caption,
                            parse_mode=ParseMode.HTML,
                        )
                    )

            chunks = [media_group[i:i + 10] for i in range(0, len(media_group), 10)]
            if len(chunks) > 1 and len(chunks[-1]) == 1:
                chunks[-1].insert(0, chunks[-2].pop())
            for chunk in chunks:
                await message.reply_media_group(media=chunk, allow_sending_without_reply=True)

        if status_message:
            await safe_delete_message(status_message)
        if request_lease is not None:
            request_lease.mark_success()
        await maybe_delete_user_message(message, user_settings.get("delete_message"))

        await asyncio.sleep(2)
        for fpath in local_files_to_clean:
            try:
                if os.path.exists(fpath):
                    os.remove(fpath)
            except Exception:
                pass

    except Exception as exc:
        logging.exception("Error handling Twitter media: %s", exc)
        if status_message:
            await safe_delete_message(status_message)
        await react_to_message(message, "👎", business_id=business_id)
        await handle_download_error(message, error=exc, business_id=business_id)
    finally:
        try:
            if request_dir is not None:
                rmtree(request_dir, ignore_errors=True)
        finally:
            if request_lease is not None:
                request_lease.finish()


@router.inline_query(F.query.regexp(_TWITTER_LINK_REGEX))
async def twitter_inline_query_handler(query: types.InlineQuery) -> None:
    deps = build_handler_dependencies(bot=bot, db=db, send_analytics=send_analytics)
    await handle_twitter_inline_query(
        query,
        deps=deps,
        twitter_link_regex=_TWITTER_LINK_REGEX,
        channel_id=CHANNEL_ID,
    )


async def _send_inline_twitter_media(
    *,
    token: str,
    inline_message_id: str,
    actor_name: str,
    actor_user_id: int,
    request_event_id: str,
    duplicate_handler: str,
) -> None:
    deps = build_handler_dependencies(bot=bot, db=db, send_analytics=send_analytics)
    await send_inline_twitter_media(
        token=token,
        inline_message_id=inline_message_id,
        actor_name=actor_name,
        actor_user_id=actor_user_id,
        request_event_id=request_event_id,
        duplicate_handler=duplicate_handler,
        deps=deps,
        channel_id=CHANNEL_ID,
        max_file_size=MAX_FILE_SIZE,
    )


chosen_inline_twitter_result, send_inline_twitter_media_callback = (
    register_inline_send_handlers(
        router,
        service="twitter",
        result_prefix="twitter_inline:",
        callback_prefix="inline:twitter:",
        send_fn=_send_inline_twitter_media,
        missing_inline_message_warning=(
            "Chosen inline Twitter result is missing inline_message_id"
        ),
        chosen_flow="twitter_chosen_inline",
        callback_flow="twitter_inline_callback",
        chosen_handler_name="chosen_inline_twitter_result",
        callback_handler_name="send_inline_twitter_media_callback",
    )
)


# Alias for universal downloader compatibility
handle_tweet_links = handle_twitter_message
