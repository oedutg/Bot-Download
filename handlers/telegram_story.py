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
    load_user_settings, maybe_delete_user_message,
)
from i18n import t
from services.links.telegram_story import STORY_URL, extract_story_url
from services.logger import logger
from services.media.delivery import send_cached_media_entries
from services.platforms.telegram_story import (
    StoryNotConfigured, StoryTemporarilyUnavailable, StoryTooLarge, StoryUnavailable,
    download_story,
)

router = Router(name=__name__)
logging = logger.bind(service="telegram_story")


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

    try:
        settings = await load_user_settings(db, message)
        output = Path(OUTPUT_DIR)
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="telegram-story-", dir=output) as temporary:
            story = await download_story(url, Path(temporary), MAX_FILE_SIZE)
            bot_url = await get_bot_url(bot)
            caption = bm.captions(settings.get("captions", "on"), story.caption, bot_url)
            markup = None
            if settings.get("url_button") == "on":
                markup = types.InlineKeyboardMarkup(inline_keyboard=[
                    [types.InlineKeyboardButton(text="🔗 URL", url=url)]
                ])
            await send_cached_media_entries(
                message, [{"kind": story.kind, "path": story.path, "cached": True}],
                db_service=db, caption=caption, reply_markup=markup,
                as_document=settings.get("as_document") == "on",
            )
        lease.mark_success()
        await maybe_delete_user_message(message, settings.get("delete_message"))
    except StoryTooLarge:
        await handle_video_too_large(message)
    except (StoryNotConfigured, StoryUnavailable, StoryTemporarilyUnavailable) as error:
        if isinstance(error, StoryNotConfigured):
            key = "telegram_story.not_configured"
        elif isinstance(error, StoryUnavailable):
            key = "telegram_story.unavailable"
        else:
            key = "telegram_story.temporary"
        await handle_download_error(message, text=t(key))
    except Exception as error:
        # Protect MTProto session credentials; no raw exception data or URL.
        logging.warning("Telegram story delivery failed: %s", type(error).__name__)
        await handle_download_error(message, platform="Telegram Stories")
    finally:
        lease.finish()
