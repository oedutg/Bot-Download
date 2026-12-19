"""Dedicated VK video extraction (no Universal fallback)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

VIDEO_HOSTS = {"vk.com", "www.vk.com", "m.vk.com", "vkvideo.ru", "www.vkvideo.ru"}
SHORT_HOST = "vk.cc"
URL_PATTERN = re.compile(r"""https?://[^\s<>"']+""", re.I)
MEDIA_PATH = re.compile(r"/(?:video|clip|wall)-?\d{1,20}_\d{1,20}")
MEDIA_REF = re.compile(r"(?:video|clip|wall)-?\d{1,20}_\d{1,20}")
SHORT_PATH = re.compile(r"/[a-zA-Z0-9_-]{1,100}")
DOWNLOAD_SLOTS = asyncio.Semaphore(2)


class VKError(Exception):
    pass


def normalize_vk_url(url: str) -> str | None:
    if not url or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        return None
    try:
        p = urlsplit(url)
        host = p.netloc.lower()
        if p.scheme.lower() not in {"http", "https"}:
            return None
        path = p.path.rstrip("/")
        if host == SHORT_HOST:
            return f"https://vk.cc{path}" if SHORT_PATH.fullmatch(path) else None
        if host not in VIDEO_HOSTS:
            return None
        params = parse_qs(p.query, max_num_fields=50)
    except ValueError:
        return None
    for key in ("z", "w"):
        value = params.get(key, [""])[0].split("/", 1)[0]
        if MEDIA_REF.fullmatch(value):
            path = "/" + value
            break
    if not MEDIA_PATH.fullmatch(path):
        return None
    canonical = "vk.com" if path.startswith("/wall") or host.endswith("vk.com") else "vkvideo.ru"
    return f"https://{canonical}{path}"


def extract_vk_url(text: str) -> str | None:
    for match in URL_PATTERN.finditer(text or ""):
        url = normalize_vk_url(match[0].rstrip(".,;:!?)]}"))
        if url:
            return url
    return None


async def resolve_vk_url(url: str) -> str:
    import aiohttp

    current = normalize_vk_url(url)
    if not current:
        raise VKError("unsupported")
    if urlsplit(current).hostname != SHORT_HOST:
        return current
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8), trust_env=False) as session:
        seen = set()
        for _ in range(5):
            if current in seen:
                break
            seen.add(current)
            async with session.get(current, allow_redirects=False) as response:
                location = response.headers.get("Location")
                if response.status not in {301, 302, 303, 307, 308} or not location:
                    break
                current = normalize_vk_url(urljoin(current, location))
                if current is None:
                    raise VKError("external")
                if urlsplit(current).hostname != SHORT_HOST:
                    return current
    raise VKError("short")


def download_command(url: str, target: Path, max_bytes: int) -> list[str]:
    return [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-warnings",
        "--use-extractors", "vk,vk:wallpost", "--no-playlist", "--playlist-items", "1",
        "--no-live-from-start", "--match-filters", "!is_live",
        "--socket-timeout", "20", "--retries", "1", "--fragment-retries", "1",
        "--max-filesize", str(max_bytes),
        "-f", "bv*[height<=1080][vcodec^=avc1][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]",
        "--merge-output-format", "mp4", "--remux-video", "mp4",
        "--write-info-json", "-o", str(target / "video.%(ext)s"), "--", url,
    ]


async def download_vk(url: str, directory: Path, max_bytes: int) -> tuple[Path, dict]:
    async with DOWNLOAD_SLOTS:
        proc = await asyncio.create_subprocess_exec(
            *download_command(url, directory, max_bytes),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
        try:
            code = await asyncio.wait_for(proc.wait(), timeout=300)
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
    video = directory / "video.mp4"
    if code or not video.is_file() or video.stat().st_size == 0:
        raise VKError("download")
    if video.stat().st_size >= max_bytes:
        raise VKError("size")
    info = directory / "video.info.json"
    try:
        data = json.loads(info.read_text(encoding="utf-8")) if info.stat().st_size < 2_000_000 else {}
    except (OSError, ValueError):
        data = {}
    return video, data if isinstance(data, dict) else {}
