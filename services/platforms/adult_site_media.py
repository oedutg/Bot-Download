"""Dedicated adapters for public, authorized single-video URLs."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import signal
import sys
from urllib.parse import urlsplit, urlunsplit

SITES = {
    "xnxx": ("XNXX", frozenset(("xnxx.com", "www.xnxx.com", "video.xnxx.com")),
             re.compile(r"/video-?[a-z0-9]+/[^/]+/?\Z")),
    "xhamster": ("XHamster", frozenset(("xhamster.com", "www.xhamster.com", "pt.xhamster.com")),
                 re.compile(r"/(?:videos/[^/]+-[A-Za-z0-9]+/?|movies/[A-Za-z0-9]+/[^/]+\.html)\Z")),
}
URL = re.compile(r"https?://[^\s<>\"']+", re.I)
SLOTS = asyncio.Semaphore(2)


class SiteError(Exception):
    pass


def normalize(site: str, url: str) -> str | None:
    try:
        parts = urlsplit(url.rstrip(".,;:!?)]}"))
        key, hosts, pattern = SITES[site]
        host = parts.hostname
        if (parts.scheme not in {"http", "https"} or host not in hosts or parts.username is not None
                or parts.port is not None or not pattern.fullmatch(parts.path)
                or "\\" in parts.path or re.search(r"%(?:2f|5c|00)", parts.path, re.I)):
            return None
        if site == "xnxx" and host == "xnxx.com":
            host = "www.xnxx.com"
        return urlunsplit(("https", host, parts.path, "", ""))
    except ValueError:
        return None


def extract(site: str, text: str) -> str | None:
    for match in URL.finditer(text or ""):
        url = normalize(site, match.group())
        if url:
            return url
    return None


def command(site: str, url: str, directory: Path, limit: int) -> list[str]:
    result = normalize(site, url)
    if result is None:
        raise SiteError("unsupported")
    key = SITES[site][0]
    return [
        sys.executable, "-m", "yt_dlp",
        "--ignore-config", "--no-cache-dir", "--no-playlist", "--no-progress",
        "--use-extractors", f"^{key}$",
        "--socket-timeout", "20", "--retries", "1", "--fragment-retries", "1",
        "--match-filters", "!is_live",
        "--max-filesize", str(limit), "--write-info-json",
        "-f", (
            "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]"
            if site == "xnxx" else
            "bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/b[height<=1080][ext=mp4][vcodec^=avc1]"
        ),
        "--merge-output-format", "mp4", "-o", str(directory / "video.%(ext)s"),
        "--", result,
    ]


async def _require_xnxx_vpn() -> None:
    """Abort the XNXX route if its approved WireGuard namespace is absent."""
    async def query(*args):
        process = await asyncio.create_subprocess_exec(
            "ip", *args, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.communicate()
        if process.returncode != 0:
            raise SiteError("vpn_unavailable")
        return json.loads(stdout)

    try:
        links = await query("-j", "-d", "-n", "ph-proton", "link", "show")
        route = await query("-j", "-4", "-n", "ph-proton", "route", "get", "1.1.1.1")
        if (
            {x.get("ifname") for x in links} != {"lo", "protonbot"}
            or not any(x.get("ifname") == "protonbot"
                       and x.get("linkinfo", {}).get("info_kind") == "wireguard" for x in links)
            or not route or any(x.get("dev") != "protonbot" for x in route)
        ):
            raise SiteError("vpn_unavailable")
    except (OSError, ValueError, TimeoutError) as exc:
        raise SiteError("vpn_unavailable") from exc


async def download(site: str, url: str, directory: Path, limit: int) -> tuple[Path, dict]:
    async with SLOTS:
        argv = command(site, url, directory, limit)
        if site in ("xnxx", "xhamster"):
            await _require_xnxx_vpn()
            argv.insert(argv.index("--"), "-4")
            argv = ["ip", "netns", "exec", "ph-proton", *argv]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=300)
        except TimeoutError as exc:
            raise SiteError("timeout") from exc
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
    video = directory / "video.mp4"
    if not video.is_file():
        raise SiteError("download")
    size = video.stat().st_size
    if size >= limit:
        raise SiteError("size")
    if proc.returncode != 0 or size == 0:
        raise SiteError("download")
    meta = directory / "video.info.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8")) if meta.stat().st_size < 2_000_000 else {}
    except (OSError, ValueError):
        data = {}
    return video, data if isinstance(data, dict) else {}
