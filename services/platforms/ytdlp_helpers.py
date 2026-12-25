"""Shared yt-dlp download scaffolding used by the TikTok and YouTube services."""

import glob
import os
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from services.logger import logger as logging
from utils.download_manager import DownloadError

# yt-dlp rewrites the cookie file when the YoutubeDL instance closes. Two downloads
# sharing one jar (YouTube is allowed 7 concurrent jobs) then race: the last writer
# saves a jar that is only partially newer, YouTube sees mismatched cookies, flags the
# request and answers `Set-Cookie: LOGIN_INFO=; expires=...` -- the session is gone and
# it looks like "the account was logged out". One run at a time per jar keeps it whole.
COOKIE_FILE_LOCK_ENV = "YTDLP_COOKIE_FILE_LOCK"
_cookie_file_locks: dict[str, threading.Lock] = {}
_cookie_file_locks_guard = threading.Lock()


def _cookie_file_lock(path: str) -> threading.Lock:
    with _cookie_file_locks_guard:
        return _cookie_file_locks.setdefault(path, threading.Lock())


def _cookie_file_lock_disabled() -> bool:
    return os.getenv(COOKIE_FILE_LOCK_ENV, "").strip().lower() in {"0", "false", "no", "off"}


@contextmanager
def cookie_file_guard(ydl_opts: dict[str, Any] | None) -> Iterator[None]:
    """Serialise the yt-dlp runs that rewrite the same cookie file.

    Locked per absolute path, so unrelated jars do not block each other. Set
    `YTDLP_COOKIE_FILE_LOCK=0` to fall back to the previous (racy) behaviour.
    """
    path = (ydl_opts or {}).get("cookiefile")
    if not path or _cookie_file_lock_disabled():
        yield
        return
    lock = _cookie_file_lock(os.path.realpath(str(path)))
    if not lock.acquire(blocking=False):
        logging.info("Queued behind another download using the same cookie file: path=%s", path)
        lock.acquire()
    try:
        yield
    finally:
        lock.release()


def run_ytdlp_download(
    youtube_dl_factory: Callable[[dict[str, Any]], Any],
    url: str,
    ydl_opts: dict[str, Any],
) -> None:
    with cookie_file_guard(ydl_opts):
        with youtube_dl_factory(ydl_opts) as ydl:
            ydl.download([url])


def resolve_downloaded_path(expected_path: str) -> str:
    if os.path.exists(expected_path):
        return expected_path
    stem, ext = os.path.splitext(expected_path)
    matches = sorted(glob.glob(f"{stem}*{ext}") + glob.glob(f"{stem}.*"))
    for match in matches:
        if os.path.isfile(match):
            return match
    raise DownloadError(f"yt-dlp output file missing: {expected_path}")


def mp3_extract_postprocessors() -> list[dict[str, str]]:
    return [{
        "key": "FFmpegExtractAudio",
        "preferredcodec": "mp3",
        "preferredquality": "192",
    }]
