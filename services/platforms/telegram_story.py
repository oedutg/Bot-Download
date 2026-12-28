"""Resolve public, unprotected Telegram stories with a dedicated MTProto session."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import RPCError
from telethon.sessions import StringSession
from telethon.tl import functions, types

from services.links.telegram_story import parse_story_url


class StoryUnavailable(Exception):
    """Expired, removed, inaccessible, protected, or unsupported story."""


class StoryNotConfigured(Exception):
    """No usable authorized MTProto user session."""


class StoryTooLarge(Exception):
    """Story is over the configured upload limit."""


class StoryTemporarilyUnavailable(Exception):
    """Timeout, flood wait, or transient Telegram error."""


@dataclass(frozen=True, slots=True)
class DownloadedStory:
    kind: str
    path: Path
    caption: str


# One operation at a time per process keeps a shared session and its flood
# limits from being overwhelmed by parallel group/batch requests.
_session_lock = asyncio.Lock()


def _client() -> TelegramClient:
    api_id = os.getenv("TELEGRAM_STORIES_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_STORIES_API_HASH", "").strip()
    session = os.getenv("TELEGRAM_STORIES_SESSION", "").strip()
    if not (api_id.isdecimal() and int(api_id) > 0 and api_hash and session):
        raise StoryNotConfigured
    try:
        return TelegramClient(
            StringSession(session), int(api_id), api_hash,
            receive_updates=False, connection_retries=1, request_retries=1,
            flood_sleep_threshold=0, timeout=10,
        )
    except (TypeError, ValueError, OverflowError):
        raise StoryNotConfigured from None


async def _download_with_client(
    client: TelegramClient, username: str, story_id: int, directory: Path, max_bytes: int,
) -> DownloadedStory:
    me = await client.get_me()
    if me is None or getattr(me, "bot", False):
        raise StoryNotConfigured
    entity = await client.get_entity(username)
    if getattr(entity, "noforwards", False):
        raise StoryUnavailable
    peer = await client.get_input_entity(entity)
    result = await client(functions.stories.GetStoriesByIDRequest(peer=peer, id=[story_id]))
    item = next(
        (story for story in result.stories if isinstance(story, types.StoryItem) and story.id == story_id),
        None,
    )
    # Fail closed before fetching bytes. Never serve private, close-friends,
    # contact-only or no-forwards stories using the service account's access.
    if (
        item is None or not item.public or item.min or item.noforwards
        or item.close_friends or item.contacts or item.selected_contacts
    ):
        raise StoryUnavailable

    media = item.media
    if getattr(media, "ttl_seconds", None):
        raise StoryUnavailable
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        kind, extension = "photo", ".jpg"
    elif (
        isinstance(media, types.MessageMediaDocument)
        and isinstance(media.document, types.Document)
        and media.document.mime_type == "video/mp4"
        and any(isinstance(attr, types.DocumentAttributeVideo) for attr in media.document.attributes)
        and not media.voice and not media.round
    ):
        if media.document.size > max_bytes:
            raise StoryTooLarge
        kind, extension = "video", ".mp4"
    else:
        raise StoryUnavailable

    # Never fetch or reconstruct any separate story soundtrack, and do not
    # cache story files: visibility and forwarding permissions can change.
    def check_size(current: int, total: int | None) -> None:
        if current > max_bytes or (total is not None and total > max_bytes):
            raise StoryTooLarge

    target = directory / ("story" + extension)
    path = await client.download_media(media, file=str(target), progress_callback=check_size)
    if not isinstance(path, str) or Path(path).resolve() != target.resolve() or not target.is_file():
        raise StoryUnavailable
    size = target.stat().st_size
    if size > max_bytes:
        raise StoryTooLarge
    if not size:
        raise StoryUnavailable
    return DownloadedStory(kind, target, item.caption or "")


async def download_story(url: str, directory: Path, max_bytes: int) -> DownloadedStory:
    target = parse_story_url(url)
    if target is None:
        raise StoryUnavailable
    # Timeout includes waiting for the session; do not keep bot requests queued
    # indefinitely or retry flood-wait errors against Telegram.
    try:
        async with asyncio.timeout(90):
            async with _session_lock:
                client = _client()
                try:
                    await client.connect()
                    return await _download_with_client(client, *target, directory, max_bytes)
                finally:
                    await client.disconnect()
    except (StoryNotConfigured, StoryUnavailable, StoryTooLarge):
        raise
    except RPCError as error:
        if type(error).__name__ in {
            "ChannelPrivateError", "UsernameInvalidError", "UsernameNotOccupiedError",
            "MsgIdInvalidError", "StoryIdInvalidError", "PeerIdInvalidError",
        }:
            raise StoryUnavailable from None
        if type(error).__name__ in {"AuthKeyUnregisteredError", "SessionRevokedError", "UserDeactivatedError"}:
            raise StoryNotConfigured from None
        raise StoryTemporarilyUnavailable from None
    except ValueError:
        # Telethon raises ValueError for unresolvable public usernames.
        raise StoryUnavailable from None
    except (TimeoutError, OSError):
        raise StoryTemporarilyUnavailable from None
