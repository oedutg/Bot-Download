"""One fast inline result and a shared single-media delivery path for public links."""
from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from aiogram import Router, types

import messages as bm
from app_context import bot, db
from config import CHANNEL_ID, MAX_FILE_SIZE, OUTPUT_DIR
from handlers.inline_utils import (
    build_start_deeplink_url,
    register_inline_send_handlers,
    safe_answer_inline_query,
)
from handlers.utils import (
    get_bot_url,
    remove_file,
    safe_edit_inline_media,
    safe_edit_inline_text,
)
from i18n import normalize_locale, reset_locale, set_locale, t
from services.download.queue import (
    QueueBackpressureError,
    QueueRateLimitError,
    get_download_queue,
)
from services.inline.album_links import create_inline_album_request
from services.inline.public_media import (
    PRIVATE_SERVICES,
    SERVICE_NAMES,
    PrivateDeliveryRequired,
    PublicMedia,
    detect_extended_link,
    download_public_media,
)
from services.inline.service_icons import get_inline_service_icon
from services.inline.video_requests import (
    claim_inline_video_request_for_send,
    complete_inline_video_request,
    create_inline_video_request,
    get_inline_video_request,
    reset_inline_video_request,
)
from services.logger import logger
from services.media.delivery import build_audio_cache_key
from services.media.video_metadata import build_video_send_kwargs
from services.platforms.spotify_media import parse_spotify_url, strip_spotify_url
from services.platforms.telegram_story import (
    StoryNotConfigured,
    StoryTemporarilyUnavailable,
    StoryTooLarge,
    StoryUnavailable,
)

router = Router(name="expanded_inline")
log = logger.bind(service="expanded_inline")
RESULT_PREFIX = "expanded_inline:"
CALLBACK_PREFIX = "inline:expanded:"
PRIVATE_FALLBACK = {"bluesky", "facebook", "linkedin", "reddit", "spotify"}
_running_tasks: set[asyncio.Task] = set()


async def _allowed(user_id: int) -> bool:
    try:
        return await db.status(user_id) not in {"ban", "restricted"}
    except Exception:  # noqa: BLE001 - fail closed if storage is unavailable
        return False


def _button(text: str, *, callback: str | None = None, url: str | None = None):
    return types.InlineKeyboardMarkup(inline_keyboard=[[
        types.InlineKeyboardButton(text=text, callback_data=callback, url=url),
    ]])


async def _private_markup(user_id: int, service: str, url: str, lang: str):
    bot_url = await get_bot_url(bot)
    if service in PRIVATE_FALLBACK:
        token = create_inline_album_request(user_id, service, url)
        bot_url = build_start_deeplink_url(bot_url, "album_" + token)
    return _button(bm.guest_open_private_button(lang=lang), url=bot_url)


async def _extended_filter(query: types.InlineQuery):
    detected = detect_extended_link(query.query)
    return {"detected": detected} if detected else False


@router.inline_query(_extended_filter)
async def extended_inline_query(query: types.InlineQuery, detected=None):
    detected = detected or detect_extended_link(query.query)
    if not detected:
        return await safe_answer_inline_query(query, [], cache_time=0, is_personal=True)
    service, url = detected
    user = query.from_user
    if not await _allowed(user.id):
        return await safe_answer_inline_query(query, [], cache_time=0, is_personal=True)
    lang = normalize_locale(await db.get_language(user.id) or user.language_code)
    name = SERVICE_NAMES[service]
    if service == "spotify" and (parse_spotify_url(url) or ("", ""))[0] == "track":
        # Reuse only audio already present in the bot's existing cache.
        # Do not start another external music lookup in either public mode.
        cached = await db.get_file_id(build_audio_cache_key(strip_spotify_url(url)))
        if cached:
            result = types.InlineQueryResultCachedAudio(
                id="expanded-cached-audio", audio_file_id=cached,
                caption=bm.captions("off", None, await get_bot_url(bot)), parse_mode="HTML",
            )
            return await safe_answer_inline_query(query, [result], cache_time=0, is_personal=True)
    if service in PRIVATE_SERVICES:
        result_id = "expanded-private"
        markup = await _private_markup(user.id, service, url, lang)
        text = t("expanded_inline.private", lang, platform=name)
    else:
        settings = dict(await db.user_settings(user.id) or {})
        settings["language"] = lang
        token = create_inline_video_request(service, url, user.id, settings)
        result_id = RESULT_PREFIX + token
        markup = _button(t("expanded_inline.download", lang), callback=CALLBACK_PREFIX + token)
        text = t("expanded_inline.ready", lang, platform=name)
    result = types.InlineQueryResultArticle(
        id=result_id, title=name, description=text, thumbnail_url=get_inline_service_icon(service),
        input_message_content=types.InputTextMessageContent(
            message_text=text, link_preview_options=types.LinkPreviewOptions(is_disabled=True),
            parse_mode=None,
        ),
        reply_markup=markup,
    )
    await safe_answer_inline_query(query, [result], cache_time=0, is_personal=True)


async def _deliver_media(media: PublicMedia, request, inline_message_id: str, lang: str):
    settings = request.user_settings
    source_url = request.source_url
    markup = _button("🔗 URL", url=source_url) if settings.get("url_button") == "on" else None
    bot_url = await get_bot_url(bot)
    if media.attribution:
        body = t("telegram_story.attribution", lang, username=media.attribution)
        if settings.get("captions", "on") == "on" and media.description:
            body += "\n\n" + media.description
        caption = bm.captions("on", body, bot_url)
    else:
        caption = bm.captions(settings.get("captions", "on"), media.description, bot_url)
    if media.kind == "text":
        if not media.description:
            raise ValueError("empty_text")
        if len(media.description.encode("utf-16-le")) // 2 > 3600:
            raise PrivateDeliveryRequired
        return await safe_edit_inline_text(
            bot, inline_message_id, bm.captions("on", media.description, bot_url, limit=4096),
            reply_markup=markup, parse_mode="HTML",
            link_preview_options=types.LinkPreviewOptions(is_disabled=True),
        )
    if not CHANNEL_ID or media.path is None:
        raise ValueError("cache_channel_unavailable")
    await safe_edit_inline_text(bot, inline_message_id, bm.uploading_status(lang=lang, platform=SERVICE_NAMES[request.service]), parse_mode="HTML")
    kind = media.kind
    if settings.get("as_document") == "on" or kind == "photo" and media.path.stat().st_size > 10 * 1024 * 1024:
        kind = "document"
    kwargs = {"chat_id": CHANNEL_ID}
    sent = None
    thumb = None
    try:
        file = types.FSInputFile(media.path)
        if kind == "photo":
            sent = await bot.send_photo(photo=file, **kwargs)
            edited = types.InputMediaPhoto(media=sent.photo[-1].file_id, caption=caption, parse_mode="HTML")
        elif kind == "video":
            video_kwargs, thumb = await build_video_send_kwargs(str(media.path))
            sent = await bot.send_video(video=file, **video_kwargs, **kwargs)
            edited = types.InputMediaVideo(media=sent.video.file_id, caption=caption, parse_mode="HTML", supports_streaming=True)
        elif kind == "audio":
            sent = await bot.send_audio(audio=file, **kwargs)
            edited = types.InputMediaAudio(media=sent.audio.file_id, caption=caption, parse_mode="HTML")
        else:
            sent = await bot.send_document(document=file, **kwargs)
            edited = types.InputMediaDocument(media=sent.document.file_id, caption=caption, parse_mode="HTML")
        return await safe_edit_inline_media(bot, inline_message_id, edited, reply_markup=markup)
    finally:
        if thumb:
            await remove_file(thumb)
        # Inline edits require a previously uploaded Telegram file_id. Do not
        # retain another cache-channel copy or a persistent file ID for Stories.
        if sent is not None:
            try:
                await bot.delete_message(chat_id=CHANNEL_ID, message_id=sent.message_id)
            except Exception:  # noqa: BLE001 - best-effort cache cleanup
                log.warning("Could not remove temporary inline upload")


async def send_extended_inline(*, token: str, inline_message_id: str, actor_name: str,
                               actor_user_id: int, request_event_id: str, duplicate_handler: str):
    existing = get_inline_video_request(token)
    if not existing or existing.service not in SERVICE_NAMES or existing.service in PRIVATE_SERVICES:
        return
    if not inline_message_id or not await _allowed(actor_user_id):
        return
    request = claim_inline_video_request_for_send(
        token, actor_user_id=actor_user_id, duplicate_handler=duplicate_handler,
    )
    if not request:
        return
    lang = normalize_locale(request.user_settings.get("language"))
    name = SERVICE_NAMES[request.service]

    async def execute():
        locale_token = set_locale(lang)
        try:
            if not await _allowed(actor_user_id):
                return False
            await safe_edit_inline_text(bot, inline_message_id, bm.downloading_video_status(lang=lang, platform=name), parse_mode="HTML")
            if not CHANNEL_ID:
                raise ValueError("cache_channel_unavailable")
            root = Path(OUTPUT_DIR)
            root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix="expanded-inline-", dir=root) as directory:
                async with asyncio.timeout(1000):
                    media = await download_public_media(request.service, request.source_url, Path(directory), MAX_FILE_SIZE)
                    return await _deliver_media(media, request, inline_message_id, lang)
        except PrivateDeliveryRequired:
            return await safe_edit_inline_text(
                bot, inline_message_id, t("expanded_inline.private", lang, platform=name),
                reply_markup=await _private_markup(actor_user_id, request.service, request.source_url, lang),
                parse_mode=None,
            )
        finally:
            reset_locale(locale_token)

    async def run_and_finalize():
        try:
            ok = await get_download_queue().submit(
                execute, priority=10, source="expanded_inline", user_id=actor_user_id,
                request_id=token,
            )
            if ok:
                complete_inline_video_request(token)
            else:
                raise ValueError("delivery_failed")
        except asyncio.CancelledError:
            reset_inline_video_request(token)
            raise
        except Exception as exc:  # noqa: BLE001 - sanitize external failures
            # Avoid logging original URLs or exception details (MEGA links contain
            # decryption keys; Telegram story sessions and cookies are private).
            log.warning("Extended inline failure: service=%s error=%s", request.service, type(exc).__name__)
            reset_inline_video_request(token)
            story_error = (
                "telegram_story.not_configured" if isinstance(exc, StoryNotConfigured)
                else "telegram_story.unavailable" if isinstance(exc, StoryUnavailable)
                else "telegram_story.temporary" if isinstance(exc, StoryTemporarilyUnavailable)
                else None
            )
            text = (t(story_error, lang) if story_error
                    else bm.video_too_large(lang=lang) if isinstance(exc, StoryTooLarge)
                    else bm.timeout_error(lang=lang) if isinstance(exc, asyncio.TimeoutError)
                    else t("expanded_inline.busy", lang) if isinstance(exc, (QueueRateLimitError, QueueBackpressureError))
                    else bm.something_went_wrong(lang=lang))
            await safe_edit_inline_text(
                bot, inline_message_id, text,
                reply_markup=_button(t("expanded_inline.download", lang), callback=CALLBACK_PREFIX + token),
                parse_mode="HTML",
            )
    task = asyncio.create_task(run_and_finalize(), name="expanded-inline-delivery")
    _running_tasks.add(task)
    task.add_done_callback(_running_tasks.discard)
    # The queue may continue after the HTTP callback is cancelled. Keep the
    # request claimed until the tracked delivery finishes to avoid duplicates.
    await asyncio.shield(task)


register_inline_send_handlers(
    router, service="expanded_inline", result_prefix=RESULT_PREFIX, callback_prefix=CALLBACK_PREFIX,
    send_fn=send_extended_inline, missing_inline_message_warning="Expanded inline result has no message id",
)
