"""Handle individual public story links in the normal download routing flow."""

from pathlib import Path
from tempfile import TemporaryDirectory

from aiogram import F, Router, types

import messages as bm
from app_context import bot, db
from config import MAX_FILE_SIZE, OUTPUT_DIR
from handlers.commands import is_banned
from handlers.request_dedupe import claim_message_request
from handlers.utils import (
    get_bot_url, get_message_text, handle_download_error, handle_video_too_large,
    load_user_settings, maybe_delete_user_message, react_to_message, remove_file,
    safe_delete_message, safe_edit_text,
)
from i18n import get_locale, t
from services.links.telegram_story import STORY_URL, extract_story_url, parse_story_url
from services.logger import logger
from services.media.video_metadata import build_video_send_kwargs
from services.platforms.telegram_story import (
    StoryNotConfigured, StoryTemporarilyUnavailable, StoryTooLarge, StoryUnavailable,
    DownloadedStory, download_story,
)

router = Router(name=__name__)
logging = logger.bind(service="telegram_story")


async def _reply_story(
    message: types.Message, story: DownloadedStory, caption: str,
    markup: types.InlineKeyboardMarkup | None, *, as_document: bool,
) -> types.Message:
    media = types.FSInputFile(story.path)
    kwargs = {
        "caption": caption, "parse_mode": "HTML", "reply_markup": markup,
        "allow_sending_without_reply": True,
    }
    if as_document:
        return await message.reply_document(
            document=media, disable_content_type_detection=True, **kwargs,
        )
    if story.kind == "photo":
        return await message.reply_photo(photo=media, **kwargs)
    video_kwargs, thumbnail_path = await build_video_send_kwargs(str(story.path))
    try:
        return await message.reply_video(video=media, **kwargs, **video_kwargs)
    finally:
        await remove_file(thumbnail_path)


@router.message(
    F.chat.type.in_({"private", "group", "supergroup"}),
    ~F.is_automatic_forward,
    F.text.regexp(STORY_URL, mode="search") | F.caption.regexp(STORY_URL, mode="search"),
)
async def process_telegram_story(message: types.Message, *, direct_url: str | None = None) -> None:
    url = extract_story_url(direct_url or get_message_text(message))
    if not message.from_user or not url:
        return
    if await is_banned(message.from_user.id, message.chat.id):
        return
    lease = await claim_message_request(message, service="telegram_story", url=url)
    if lease is None:
        return

    status = None
    try:
        await react_to_message(message, "👾")
        logging.info("Telegram story request accepted")
        settings = await load_user_settings(db, message)
        lang = get_locale()
        try:
            status = await message.answer(
                bm.downloading_video_status(lang=lang, platform="Telegram Story"),
                parse_mode="HTML",
            )
        except Exception:
            # Progress is best-effort; don't block a valid download.
            logging.debug("Could not send Telegram story progress message")
        output = Path(OUTPUT_DIR)
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="telegram-story-", dir=output) as temporary:
            story = await download_story(url, Path(temporary), MAX_FILE_SIZE)
            bot_url = await get_bot_url(bot)
            username, _story_id = parse_story_url(url)
            attribution = t("telegram_story.attribution", username="@" + username)
            body = attribution
            if settings.get("captions", "on") == "on" and story.caption:
                body += "\n\n" + story.caption
            # Keep source attribution and bot footer even when the original
            # author's optional caption is disabled in the user's settings.
            caption = bm.captions("on", body, bot_url)
            markup = None
            if settings.get("url_button") == "on":
                markup = types.InlineKeyboardMarkup(inline_keyboard=[
                    [types.InlineKeyboardButton(text="🔗 URL", url=url)]
                ])
            await safe_edit_text(
                status, bm.uploading_status(lang=lang, platform="Telegram Story"), parse_mode="HTML",
            )
            await _reply_story(
                message, story, caption, markup,
                as_document=settings.get("as_document") == "on",
            )
        lease.mark_success()
        await react_to_message(message, "👍")
        logging.info("Telegram story delivered")
        await maybe_delete_user_message(message, settings.get("delete_message"))
    except StoryTooLarge:
        await handle_video_too_large(message, method="reply", allow_sending_without_reply=True)
    except (StoryNotConfigured, StoryUnavailable, StoryTemporarilyUnavailable) as error:
        if isinstance(error, StoryNotConfigured):
            key = "telegram_story.not_configured"
        elif isinstance(error, StoryUnavailable):
            key = "telegram_story.unavailable"
        else:
            key = "telegram_story.temporary"
        await handle_download_error(message, text=t(key), method="reply", allow_sending_without_reply=True)
    except Exception as error:
        # Protect MTProto session credentials; no raw exception data or URL.
        logging.warning("Telegram story delivery failed: %s", type(error).__name__)
        await handle_download_error(message, platform="Telegram Stories", method="reply", allow_sending_without_reply=True)
    finally:
        lease.finish()
        await safe_delete_message(status)
