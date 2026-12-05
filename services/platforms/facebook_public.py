"""Opt-in public Facebook downloads with the documented IGramAPI endpoints."""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from services.logger import logger

logging = logger.bind(service="facebook_public")

_API = "https://api.igramapi.com/v1/facebook"
_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com"}
_POST = re.compile(r"/([a-zA-Z0-9_.-]+)/posts/(?:[^/]+/)?(\d+|pfbid[a-zA-Z0-9]+)/?")
_VIDEO = re.compile(r"/(?:[a-zA-Z0-9_.-]+/)?(?:reel|reels|videos)/(?:[^/]+/)?(\d+)/?")
_MAX_JSON = 1024 * 1024
_PHOTO_LIMIT = 10 * 1024 * 1024
_VIDEO_LIMIT = 100 * 1024 * 1024
_BATCH_LIMIT = 150 * 1024 * 1024
_MAX_ITEMS = 10


def public_source_enabled():
    return os.environ.get("FACEBOOK_PUBLIC_SOURCE", "").strip().lower() == "igramapi"


def _facebook_parts(url):
    try:
        p = urlsplit(url)
        if (p.scheme in {"http", "https"} and p.hostname in _HOSTS
                and p.port in {None, 443} and p.username is None and p.password is None):
            return p
    except ValueError:
        pass
    return None


def _target(url):
    p = _facebook_parts(url)
    if not p or len(url) > 2048 or p.path.lower().startswith("/groups/"):
        return None
    match = _POST.fullmatch(p.path)
    if match:
        owner, key = match.groups()
        return "post", key, f"https://www.facebook.com/{owner}/posts/{key}/"
    match = _VIDEO.fullmatch(p.path)
    if match:
        key = match[1]
        kind = "reel" if re.match(r"/reels?/", p.path) else "video"
        return kind, key, f"https://www.facebook.com{p.path.rstrip('/')}/"
    match = re.fullmatch(r"/[a-zA-Z0-9_.-]+/photos/(?:a\.\d+/)?([0-9]{1,32})/?", p.path)
    if match:
        return "photo", match[1], f"https://www.facebook.com/photo/?fbid={match[1]}"
    q = parse_qs(p.query)
    for names, kind, param in [
        ({"/watch", "/video.php"}, "video", "v"),
        ({"/photo", "/photo.php"}, "photo", "fbid"),
    ]:
        if p.path.rstrip("/") in names:
            vals = q.get(param, [])
            if len(vals) == 1 and re.fullmatch(r"[0-9]{1,32}", vals[0]):
                path = "/watch/" if kind == "video" else "/photo/"
                return kind, vals[0], "https://www.facebook.com" + path + "?" + urlencode({param: vals[0]})
    if p.path.rstrip("/") in {"/permalink.php", "/story.php"}:
        keys, owners = q.get("story_fbid", []), q.get("id", [])
        if (len(keys) == len(owners) == 1
                and re.fullmatch(r"(?:[0-9]{1,32}|pfbid[a-zA-Z0-9]+)", keys[0])
                and re.fullmatch(r"[0-9]{1,32}", owners[0])):
            query = urlencode({"story_fbid": keys[0], "id": owners[0]})
            return "post", keys[0], f"https://www.facebook.com/permalink.php?{query}"
    return None


def _cdn(url):
    if not isinstance(url, str) or len(url) > 4096 or any(c.isspace() for c in url):
        return False
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.port in {None, 443}
                and p.username is None and p.password is None
                and (p.hostname or "").endswith(".fbcdn.net"))
    except ValueError:
        return False


@dataclass
class PublicItem:
    kind: str
    urls: tuple[str, ...]
    duration: int = 0


@dataclass
class PublicPost:
    items: list[PublicItem] = field(default_factory=list)
    expected: int = 0
    caption: str = ""


def _caption(value):
    return value.strip()[:12000] if isinstance(value, str) else ""


def _id(value):
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _duration(value):
    return int(value) if isinstance(value, (int, float)) and 0 < value < 86400 else 0


def _links(*values):
    return tuple(dict.fromkeys(value for value in values if _cdn(value)))


def parse_public_post(data, url):
    target = _target(url)
    if not target or not isinstance(data, dict):
        return None
    kind, ident, _ = target
    canonical = _target(data.get("url")) if isinstance(data.get("url"), str) else None
    if not canonical:
        return None
    api_id = _id(data.get("id"))
    if kind in {"reel", "video"}:
        if canonical[0] not in {"reel", "video"} or canonical[1] != ident or api_id != ident:
            return None
        video = data.get("video")
        if not isinstance(video, dict):
            return None
        urls = _links(video.get("hd_url"), video.get("sd_url"))
        if not urls:
            return None
        return PublicPost(
            [PublicItem("video", urls, _duration(video.get("duration")))],
            1, _caption(data.get("caption")),
        )
    attachments = data.get("media")
    if not isinstance(attachments, list):
        return None
    if kind == "photo":
        # A photo in a multi-photo post must not return the other photos or a
        # different post's caption. Use the requested media ID, not its owner.
        attachments = [a for a in attachments if isinstance(a, dict)
                       and a.get("type") == "photo" and _id(a.get("id")) == ident]
        if len(attachments) != 1:
            return None
        caption = _caption(data.get("message")) if canonical[:2] == ("photo", ident) else ""
    else:
        if canonical[0] != "post" or ident not in {canonical[1], api_id}:
            return None
        caption = _caption(data.get("message"))
    items = []
    seen = set()
    expected = len(attachments)
    for a in attachments:
        if not isinstance(a, dict):
            continue
        typ = a.get("type")
        urls = _links(a.get("url")) if typ == "photo" else (
            _links(a.get("video_url")) if typ == "video" else ()
        )
        key = _id(a.get("id")) or (urls[0] if urls else "")
        if key and key in seen:
            expected -= 1
            continue
        if key:
            seen.add(key)
        if urls:
            items.append(PublicItem(typ, urls, _duration(a.get("duration"))))
    reported = data.get("media_count")
    if kind == "post" and type(reported) is int and 0 < reported < 10000:
        expected = max(expected, reported)
    return PublicPost(items[:_MAX_ITEMS], expected, caption)


def _extension(kind, mime, head):
    if kind == "video":
        return ".mp4" if mime in {"video/mp4", "application/octet-stream"} and head[4:8] == b"ftyp" else ""
    if mime == "image/jpeg" and head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if mime == "image/png" and head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if mime == "image/webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return ""


async def _write_item(session, item, output_dir, budget):
    limit = min(budget, _PHOTO_LIMIT if item.kind == "photo" else _VIDEO_LIMIT)
    if limit < 16:
        return None
    for url in item.urls:
        path = None
        done = False
        try:
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status != 200 or (resp.content_length or 0) > limit:
                    continue
                first = await resp.content.readexactly(16)
                suffix = _extension(item.kind, resp.content_type, first)
                if not suffix:
                    continue
                with tempfile.NamedTemporaryFile(dir=output_dir, prefix="facebook-public-",
                                                 suffix=suffix, delete=False) as out:
                    path = out.name
                    out.write(first)
                    size = len(first)
                    async for chunk in resp.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > limit:
                            break
                        out.write(chunk)
                    else:
                        if resp.content_length is not None and resp.content_length != size:
                            continue
                        done = True
                        return path, size
        except (aiohttp.ClientError, asyncio.IncompleteReadError, TimeoutError, OSError):
            pass
        finally:
            if path and not done:
                os.unlink(path)
    return None


async def download_public_post(url, output_dir, post_id, on_progress=None):
    from services.platforms.universal_extractor import UniversalMediaItem, UniversalMediaResult

    target = _target(url)
    if not target:
        return None
    key = os.environ.get("IGRAMAPI_API_KEY", "").strip()
    if not key or "\r" in key or "\n" in key:
        logging.warning("Public Facebook: configure IGRAMAPI_API_KEY before enabling the provider")
        return None
    endpoint = {"reel": "reels", "video": "videos", "post": "posts", "photo": "posts"}[target[0]]
    timeout = aiohttp.ClientTimeout(total=34, connect=8, sock_read=16)
    files = []
    try:
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.get(
                f"{_API}/{endpoint}", params={"url": target[2]}, allow_redirects=False,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            ) as response:
                if response.status != 200 or (response.content_length or 0) > _MAX_JSON:
                    logging.warning("Public Facebook API returned status %s", response.status)
                    return None
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(raw) + len(chunk) > _MAX_JSON:
                        return None
                    raw.extend(chunk)
        parsed = parse_public_post(json.loads(raw), target[2])
    except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError):
        logging.warning("Public Facebook API did not return readable data")
        return None
    try:
        if not parsed or not parsed.items:
            return None
        budget = _BATCH_LIMIT
        async with asyncio.timeout(100), aiohttp.ClientSession(
            timeout=timeout, cookie_jar=aiohttp.DummyCookieJar(),
        ) as session:
            for index, item in enumerate(parsed.items):
                saved = await _write_item(session, item, output_dir, budget)
                if saved:
                    path, size = saved
                    budget -= size
                    # HD can fall back to a lower-resolution rendition.
                    # Let Telegram detect the real dimensions of the saved file.
                    files.append(UniversalMediaItem(path, item.kind, width=None, height=None,
                                                    duration=item.duration or None, index=index))
                    if on_progress:
                        on_progress(_BATCH_LIMIT - budget, None, None)
    except TimeoutError:
        pass
    except BaseException:
        for f in files:
            os.unlink(f.url)
        raise
    if not files:
        return None
    return UniversalMediaResult(post_id, parsed.caption, "", files,
                                facebook_public=True, facebook_expected=parsed.expected)
