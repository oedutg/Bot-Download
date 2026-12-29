"""Allowlisted, public-only adapters for single-result inline/guest delivery."""
from __future__ import annotations

import asyncio
import re
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from services.links.detection import TWITCH_CLIP_URL
from services.links.linkedin import LINKEDIN_URL, resolve_linkedin_url
from services.links.reddit import is_reddit_media_url, normalize_reddit_url
from services.links.telegram_story import extract_story_url, parse_story_url
from services.platforms import bluesky_media, facebook_media, vk_media
from services.platforms.google_drive import download_google_drive, extract_drive_id
from services.platforms.kwai_media import is_kwai_url
from services.platforms.kwai_service import download_kwai_media
from services.platforms.linkedin_photo import find_post_photo
from services.platforms.mediafire import download_mediafire, is_mediafire_url
from services.platforms.mega import download_mega, is_mega_url
from services.platforms.spotify_media import parse_spotify_url
from services.platforms.telegram_story import download_story

SERVICE_NAMES = {
    "telegram_story": "Telegram Story", "bluesky": "Bluesky", "vk": "VK",
    "kwai": "Kwai", "facebook": "Facebook", "twitch": "Twitch",
    "linkedin": "LinkedIn", "reddit": "Reddit", "mediafire": "MediaFire",
    "mega": "MEGA", "google_drive": "Google Drive", "spotify": "Spotify",
}
DOCUMENT_SERVICES = {"mediafire", "mega", "google_drive"}
PRIVATE_SERVICES = {"spotify"}  # The existing Spotify track resolver is private-chat only.
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


class PrivateDeliveryRequired(Exception):
    """A collection or incompatible result needs the normal private bot flow."""


class PublicMediaUnavailable(Exception):
    pass


@dataclass(frozen=True)
class PublicMedia:
    kind: str
    path: Path | None = None
    description: str = ""
    attribution: str = ""


def detect_extended_link(text: str | None) -> tuple[str, str] | None:
    for match in _URL.finditer(text or ""):
        url = match[0].rstrip(".,;:!?)]}>")
        if len(url) > 2048 or "\\" in url or any(ord(c) < 32 for c in url):
            continue
        try:
            p = urlsplit(url)
            if not p.hostname or p.username or p.password or p.port not in (None, 80, 443):
                continue
        except ValueError:
            continue
        if story := extract_story_url(url):
            return "telegram_story", story
        if post := bluesky_media.extract_post_url(url):
            return "bluesky", post
        if vk := vk_media.normalize_vk_url(url):
            return "vk", vk
        if TWITCH_CLIP_URL.fullmatch(url):
            return "twitch", url
        if LINKEDIN_URL.fullmatch(url):
            return "linkedin", url
        if facebook_media._is_facebook_media_link(url):
            return "facebook", url
        if is_kwai_url(url):
            return "kwai", url
        if is_reddit_media_url(url):
            return "reddit", normalize_reddit_url(url)
        if is_mediafire_url(url) and p.path.startswith("/file/"):
            return "mediafire", url
        if is_mega_url(url):
            return "mega", url  # The fragment is required to decrypt the shared file.
        if extract_drive_id(url):
            return "google_drive", url
        if parse_spotify_url(url):
            return "spotify", url
    return None


def _one_result(result) -> PublicMedia:
    items = getattr(result, "media_list", None)
    if not items:
        raise PublicMediaUnavailable
    if len(items) != 1:
        raise PrivateDeliveryRequired
    item = items[0]
    if item.type not in {"photo", "video", "audio", "document"}:
        raise PublicMediaUnavailable
    return PublicMedia(item.type, Path(item.url), str(getattr(result, "description", "") or ""))


async def _public_video(url: str, directory: Path, max_bytes: int, extractor: str) -> PublicMedia:
    # No global configuration, browser cookies or generic URL extractor.
    output = directory / "video.mp4"
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--use-extractors", extractor,
        "--no-playlist", "--match-filters", "!is_live", "--socket-timeout", "20",
        "--retries", "1", "--fragment-retries", "1", "--max-filesize", str(max_bytes),
        "-f", "bv*[ext=mp4][vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]",
        "--merge-output-format", "mp4", "--remux-video", "mp4",
        "-o", str(output), "--", url, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
    )
    try:
        if await asyncio.wait_for(process.wait(), timeout=240) or not output.is_file():
            raise PublicMediaUnavailable
    finally:
        if process.returncode is None:
            try:
                import os
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
    return PublicMedia("video", output)


async def _linkedin(url: str, directory: Path, max_bytes: int) -> PublicMedia:
    canonical = await resolve_linkedin_url(url)
    photo = await find_post_photo(canonical, "Mozilla/5.0")
    if not photo:
        return await _public_video(canonical, directory, max_bytes, "LinkedIn")
    if photo.extra_urls:
        raise PrivateDeliveryRequired
    parsed = urlsplit(photo.url)
    if parsed.scheme != "https" or parsed.netloc not in {"media.licdn.com", "media-exp1.licdn.com"}:
        raise PublicMediaUnavailable
    target = directory / "photo.jpg"
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45), trust_env=False) as session,
        session.get(photo.url, allow_redirects=False) as response,
    ):
        if response.status != 200 or not response.content_type.startswith("image/"):
            raise PublicMediaUnavailable
        size = 0
        with target.open("wb") as file:
            async for chunk in response.content.iter_chunked(65536):
                size += len(chunk)
                if size > max_bytes:
                    raise PublicMediaUnavailable
                file.write(chunk)
    return PublicMedia("photo", target, photo.description)


async def _reddit(url: str, directory: Path, max_bytes: int) -> PublicMedia:
    from services.platforms import reddit_json, reddit_native, reddit_text

    info = await reddit_json.fetch_reddit_post(url, None, public_only=True)
    post = info.get("post") or {}
    if info.get("status") == "direct":
        raise PrivateDeliveryRequired
    if info.get("status") != "ok":
        raise PublicMediaUnavailable
    # No authenticated or age-restricted content in chats with unknown policies.
    for item in [post, *post.get("crosspost_parent_list", [])]:
        if item.get("over_18") is not False or item.get("subreddit_type") != "public":
            raise PublicMediaUnavailable
    sources = reddit_json.gallery_sources(post) or reddit_json.single_image_sources(post)
    if sources:
        if len(sources) != 1:
            raise PrivateDeliveryRequired
        return _one_result(await reddit_json.download_reddit_gallery(post, sources, str(directory), max_bytes))
    if source := reddit_json.native_video_source(post):
        return _one_result(await reddit_native.download_native_video(post, source, directory, max_bytes))
    if text := reddit_text.text_post(post):
        return PublicMedia("text", description=text.text)
    raise PrivateDeliveryRequired


async def download_public_media(service: str, url: str, directory: Path, max_bytes: int) -> PublicMedia:
    # Revalidate persisted requests, including the URL's host and download kind.
    parsed = detect_extended_link(url)
    if not parsed or parsed[0] != service:
        raise PublicMediaUnavailable
    url = parsed[1]
    if service == "telegram_story":
        story = await download_story(url, directory, max_bytes)
        username, _ = parse_story_url(url)
        result = PublicMedia(story.kind, story.path, story.caption, "@" + username)
    elif service == "bluesky":
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45), trust_env=False) as session:
            post = await bluesky_media.fetch_post(session, url)
            if len(post.media) > 1:
                raise PrivateDeliveryRequired
            if not post.media:
                return PublicMedia("text", description=post.text)
            media = post.media[0]
            path = await bluesky_media.download_media(session, media, directory, 0, max_bytes)
            result = PublicMedia(media.kind, path, post.text)
    elif service == "vk":
        path, info = await vk_media.download_vk(await vk_media.resolve_vk_url(url), directory, max_bytes)
        result = PublicMedia("video", path, str(info.get("title") or ""))
    elif service == "kwai":
        result = _one_result(await download_kwai_media(url, output_dir=str(directory), post_id="inline", max_file_size=max_bytes))
    elif service == "facebook":
        result = _one_result(await facebook_media.download_facebook_media(url, output_dir=str(directory), post_id="inline", facebook_browser_profile=None))
    elif service == "twitch":
        result = await _public_video(url, directory, max_bytes, "twitch:clips")
    elif service == "linkedin":
        result = await _linkedin(url, directory, max_bytes)
    elif service == "reddit":
        result = await _reddit(url, directory, max_bytes)
    elif service == "mediafire":
        result = PublicMedia("document", await download_mediafire(url, directory))
    elif service == "mega":
        result = PublicMedia("document", await download_mega(url, directory))
    elif service == "google_drive":
        result = PublicMedia("document", await download_google_drive(extract_drive_id(url), directory))
    else:
        raise PrivateDeliveryRequired
    if result.kind == "text":
        return result
    path = result.path
    if (path is None or path.is_symlink() or not path.resolve().is_relative_to(directory.resolve())
            or not path.is_file() or not 0 < path.stat().st_size <= max_bytes):
        raise PublicMediaUnavailable
    return result
