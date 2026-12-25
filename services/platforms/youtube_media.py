from utils.download_errors import download_attempt, note_failure
from services.platforms.firefox_cookies import firefox_ytdlp_options
import asyncio
import copy
import glob
import os
import re
import time
from typing import Any, Awaitable, Callable, Optional

from services.logger import logger as logging
from services.media.artist_names import normalize_artist_names
from services.platforms.ytdlp_helpers import (
    cookie_file_guard,
    mp3_extract_postprocessors,
    resolve_downloaded_path,
    run_ytdlp_download,
)
from utils.download_manager import (
    DownloadConfig,
    DownloadMetrics,
    DownloadQueueBusyError,
    DownloadRateLimitError,
    DownloadTooLargeError,
    ResilientDownloader,
    log_download_metrics,
)

logging = logging.bind(service="youtube_media")

YTDLP_FORMAT_720 = (
    "best[height<=720][ext=mp4][vcodec^=avc1][acodec!=none]/"
    "bestvideo[height<=720][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
    "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/"
    "bestvideo[height<=720]+bestaudio/"
    "best[height<=720][ext=mp4]/best[height<=720]"
)
YTDLP_SPEED_OPTS: dict[str, Any] = {
    "quiet": True,
    "no_warnings": True,
    "continuedl": True,
    "overwrites": True,
    "noplaylist": True,
    "cachedir": False,
    "socket_timeout": 20,
    "retries": 3,
    "fragment_retries": 3,
    "concurrent_fragment_downloads": 4,
}

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_YOUTUBE_COOKIES_FILE = os.path.join(BASE_DIR, "cookies", "youtube.txt")

PLAYER_CLIENT_ENV = "YTDLP_YOUTUBE_PLAYER_CLIENT"
PLAYER_CLIENT_FALLBACKS_ENV = "YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS"
# Extra `--extractor-args` for the youtube extractor, e.g. `formats=duplicate` to also
# expose SABR formats (needs a SABR-capable yt-dlp build) or `player_client=web,mweb`.
EXTRACTOR_ARGS_ENV = "YTDLP_YOUTUBE_EXTRACTOR_ARGS"
# YouTube requires a GVS PO Token for every logged-in and for most logged-out
# clients; `tv_samsung` and `visionos` are the only clients that currently work
# without one, so they are the safe retry when extraction returns no streams.
DEFAULT_PLAYER_CLIENT_FALLBACKS = ("tv_samsung", "visionos")
_MISSING_FORMAT_MARKERS = (
    "requested format is not available",
    "no video formats found",
    "only images are available",
)


def _read_float_env(name: str) -> Optional[float]:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        return float(value)
    except ValueError:
        logging.warning("Ignoring invalid float env var: %s=%s", name, value)
        return None


YOUTUBE_INFO_TIMEOUT_SECONDS = _read_float_env("YTDLP_YOUTUBE_INFO_TIMEOUT_SECONDS") or 45.0


def _split_env_list(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,;]", value) if item.strip()]


def _parse_js_runtimes(value: str) -> dict[str, dict[str, str]]:
    runtimes: dict[str, dict[str, str]] = {}
    for item in _split_env_list(value):
        name, separator, path = item.partition(":")
        name = name.strip().lower()
        if not name:
            continue
        runtime_options: dict[str, str] = {}
        if separator and path.strip():
            runtime_options["path"] = path.strip()
        runtimes[name] = runtime_options
    return runtimes


def _parse_cookies_from_browser(value: str) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    match = re.fullmatch(
        r"(?x)(?P<name>[^+:]+)(?:\s*\+\s*(?P<keyring>[^:]+))?"
        r"(?:\s*:\s*(?!:)(?P<profile>.+?))?(?:\s*::\s*(?P<container>.+))?",
        value.strip(),
    )
    if not match:
        raise ValueError(f"invalid cookies-from-browser value: {value}")
    browser_name, keyring, profile, container = match.group("name", "keyring", "profile", "container")
    return browser_name.lower(), profile, keyring.upper() if keyring else None, container


def _cookies_merge_enabled() -> bool:
    """Opt-in to merging the browser jar with a cookie file."""
    value = os.getenv("YTDLP_YOUTUBE_COOKIES_MERGE", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_extractor_args(value: str) -> dict[str, list[str]]:
    """Parse `key=value;key=value` exactly like yt-dlp's --extractor-args option."""
    parsed: dict[str, list[str]] = {}
    for chunk in value.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, separator, raw = chunk.partition("=")
        # The CLI lowercases the key and turns dashes into underscores; doing the same
        # here keeps one string valid in both .env and the command line.
        key = key.strip().lower().replace("-", "_")
        if not key:
            continue
        parsed[key] = _split_env_list(raw) if separator and raw.strip() else []
    return parsed


def _configured_player_clients() -> list[str]:
    """Return the player clients requested through the environment, if any."""
    value = os.getenv(PLAYER_CLIENT_ENV)
    return _split_env_list(value) if value and value.strip() else []


def _fallback_player_clients() -> list[str]:
    """Player clients used when the primary extraction yields no playable stream.

    An explicitly empty value (for example `YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS=` in
    `.env`) disables the retry.
    """
    value = os.getenv(PLAYER_CLIENT_FALLBACKS_ENV)
    if value is None:
        return list(DEFAULT_PLAYER_CLIENT_FALLBACKS)
    return _split_env_list(value)


def is_missing_formats_error(error: BaseException | str) -> bool:
    """True when yt-dlp extracted the video but no usable audio/video stream."""
    text = str(error or "").lower()
    return any(marker in text for marker in _MISSING_FORMAT_MARKERS)


def with_fallback_player_clients(ydl_opts: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Copy `ydl_opts` with the fallback player clients applied, or None if useless."""
    clients = _fallback_player_clients()
    if not clients:
        return None
    current = ydl_opts.get("extractor_args", {}).get("youtube", {}).get("player_client") or []
    if list(current) == clients:
        return None
    fallback_opts = copy.deepcopy(ydl_opts)
    fallback_opts.setdefault("extractor_args", {}).setdefault("youtube", {})["player_client"] = clients
    return fallback_opts


def build_ytdlp_youtube_options(**overrides: Any) -> dict[str, Any]:
    options = {**YTDLP_SPEED_OPTS}
    sleep_requests = _read_float_env("YTDLP_YOUTUBE_SLEEP_REQUESTS_SECONDS")
    if sleep_requests is not None:
        options["sleep_interval_requests"] = sleep_requests
    sleep_interval = _read_float_env("YTDLP_YOUTUBE_SLEEP_INTERVAL_SECONDS")
    if sleep_interval is not None:
        options["sleep_interval"] = sleep_interval
    max_sleep_interval = _read_float_env("YTDLP_YOUTUBE_MAX_SLEEP_INTERVAL_SECONDS")
    if max_sleep_interval is not None:
        options["max_sleep_interval"] = max_sleep_interval

    cookies_file = os.getenv("YTDLP_YOUTUBE_COOKIES_FILE")
    if cookies_file and os.path.exists(cookies_file.strip()) and os.path.getsize(cookies_file.strip()) > 0:
        options["cookiefile"] = cookies_file.strip()
    elif os.path.exists(DEFAULT_YOUTUBE_COOKIES_FILE) and os.path.getsize(DEFAULT_YOUTUBE_COOKIES_FILE) > 0:
        options["cookiefile"] = DEFAULT_YOUTUBE_COOKIES_FILE

    cookies_from_browser = os.getenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER")
    if cookies_from_browser and cookies_from_browser.strip():
        browser_spec = None
        try:
            browser_spec = _parse_cookies_from_browser(cookies_from_browser)
            options["cookiesfrombrowser"] = browser_spec
        except ValueError as exc:
            logging.warning("Ignoring %s", exc)

        if browser_spec is not None:
            if browser_spec[0] == "chrome":
                # Chrome cookies need the profile keyring; on a server this usually
                # yields an empty jar, and mixing it with a cookie file hid the issue.
                logging.warning(
                    "YTDLP_YOUTUBE_COOKIES_FROM_BROWSER uses Chrome, which needs the profile keyring; "
                    "prefer a Firefox profile (firefox:/path) or an exported cookies.txt"
                )
            cookie_file = options.get("cookiefile")
            if cookie_file and not _cookies_merge_enabled():
                # yt-dlp writes the merged jar back into the cookie file, and mixing a
                # live browser session with an exported file makes YouTube answer
                # "the provided cookies are no longer valid" / LOGIN_REQUIRED.
                options.pop("cookiefile", None)
                logging.info(
                    "Using browser cookies only; ignoring YTDLP_YOUTUBE_COOKIES_FILE=%s "
                    "(set YTDLP_YOUTUBE_COOKIES_MERGE=1 to merge both jars)",
                    cookie_file,
                )
            elif cookie_file:
                logging.info(
                    "Merging YTDLP_YOUTUBE_COOKIES_FILE=%s with the browser jar "
                    "(YTDLP_YOUTUBE_COOKIES_MERGE is enabled)",
                    cookie_file,
                )

    # Preserve the existing explicit browser configuration when supplied.
    if not (cookies_from_browser and cookies_from_browser.strip()):
        profile_options = firefox_ytdlp_options("youtube")
        if profile_options:
            options.pop("cookiefile", None)
            options.update(profile_options)

    extractor_args: dict[str, dict[str, list[str]]] = {}
    player_client = _configured_player_clients()
    if player_client:
        extractor_args.setdefault("youtube", {})["player_client"] = player_client

    po_token = os.getenv("YTDLP_YOUTUBE_PO_TOKEN")
    if po_token and po_token.strip():
        extractor_args.setdefault("youtube", {})["po_token"] = _split_env_list(po_token)

    # Escape hatch for anything the named variables above do not cover (SABR formats,
    # webpage_client, sabr_log_level, ...). Applied last so it can override them.
    extra_extractor_args = os.getenv(EXTRACTOR_ARGS_ENV)
    if extra_extractor_args and extra_extractor_args.strip():
        extractor_args.setdefault("youtube", {}).update(_parse_extractor_args(extra_extractor_args))

    # A PO Token provider listening on a non-default address (see scripts/setup_youtube_pot.sh).
    pot_base_url = os.getenv("YTDLP_YOUTUBE_POT_BASE_URL")
    if pot_base_url and pot_base_url.strip():
        extractor_args.setdefault("youtubepot-bgutilhttp", {})["base_url"] = [pot_base_url.strip()]

    options["extractor_args"] = extractor_args

    remote_components = os.getenv("YTDLP_YOUTUBE_REMOTE_COMPONENTS")
    if remote_components and remote_components.strip():
        options["remote_components"] = set(_split_env_list(remote_components))

    js_runtimes = os.getenv("YTDLP_YOUTUBE_JS_RUNTIMES")
    options["js_runtimes"] = (
        _parse_js_runtimes(js_runtimes)
        if js_runtimes and js_runtimes.strip()
        else {"deno": {}, "node": {}}
    )

    options.update({key: value for key, value in overrides.items() if value is not None})
    return options


def get_youtube_thumbnail_url(yt: Optional[dict[str, Any]]) -> Optional[str]:
    if not yt:
        return None

    candidates: list[tuple[int, int, int, str]] = []
    thumbnails = yt.get("thumbnails")
    if isinstance(thumbnails, list):
        for index, item in enumerate(thumbnails):
            if isinstance(item, dict):
                url = item.get("url")
                if isinstance(url, str) and url:
                    try:
                        area = int(item.get("width") or 0) * int(item.get("height") or 0)
                    except (TypeError, ValueError):
                        area = 0
                    is_jpeg = int(url.lower().split("?", 1)[0].endswith((".jpg", ".jpeg")))
                    candidates.append((area, is_jpeg, index, url))
    if candidates:
        return max(candidates)[-1]

    thumbnail = yt.get("thumbnail")
    if isinstance(thumbnail, str) and thumbnail:
        return thumbnail
    video_id = yt.get("id")
    if isinstance(video_id, str) and video_id:
        return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return None


def get_video_stream(yt: dict, max_height: int = 720) -> dict | None:
    formats = yt.get("formats", [])
    progressive = [
        item for item in formats
        if item.get("vcodec") != "none"
        and item.get("acodec") != "none"
        and item.get("ext") == "mp4"
        and int(item.get("height") or 0) <= max_height
    ]
    progressive.sort(key=lambda item: int(item.get("height", 0)), reverse=True)
    if progressive:
        best = progressive[0]
        best["webpage_url"] = yt["webpage_url"]
        return best

    return None


def get_audio_stream(yt: dict) -> dict | None:
    formats = yt.get("formats", [])
    audio_streams = [
        item for item in formats
        if item.get("vcodec") == "none" and item.get("ext") in ("m4a", "mp4")
    ]
    audio_streams.sort(key=lambda item: float(item.get("abr") or 0), reverse=True)
    best = audio_streams[0] if audio_streams else None
    if best:
        best["webpage_url"] = yt["webpage_url"]
        return best


def get_audio_artist(yt: dict[str, Any]) -> str | None:
    artist = normalize_artist_names(yt.get("artists"))
    if artist:
        return artist
    for key in ("artist", "creator", "uploader"):
        artist = normalize_artist_names(yt.get(key))
        if artist:
            return artist
    return None


def is_manifest_stream(stream: dict) -> bool:
    protocol = (stream.get("protocol") or "").lower()
    manifest_url = stream.get("manifest_url") or stream.get("url") or ""
    return "m3u8" in protocol or "dash" in protocol or manifest_url.endswith(".m3u8")


class YouTubeMediaService:
    def __init__(
        self,
        output_dir: str,
        *,
        retry_async_operation_func: Callable[..., Awaitable[DownloadMetrics | None]],
        youtube_dl_factory: Callable[[dict[str, Any]], Any],
    ) -> None:
        self._output_dir = output_dir
        self._retry_async_operation = retry_async_operation_func
        self._youtube_dl_factory = youtube_dl_factory
        self._downloader = ResilientDownloader(
            output_dir,
            config=DownloadConfig(
                chunk_size=2 * 1024 * 1024,
                multipart_threshold=8 * 1024 * 1024,
                max_workers=10,
                retry_backoff=0.6,
            ),
            source="youtube",
        )

    def _run_ytdlp_download(self, url: str, ydl_opts: dict[str, Any]) -> None:
        run_ytdlp_download(self._youtube_dl_factory, url, ydl_opts)

    def _run_ytdlp_download_with_fallbacks(self, url: str, ydl_opts: dict[str, Any]) -> None:
        """Download, retrying once with different player clients on "no formats".

        When YouTube answers the player API with HTTP 403 (or forces SABR only), the
        extractor still succeeds but exposes only storyboards, so yt-dlp raises
        `Requested format is not available`. That failure is client/IP specific, so a
        single retry with clients that do not need a PO Token usually recovers.
        """
        try:
            self._run_ytdlp_download(url, ydl_opts)
            return
        except Exception as exc:
            fallback_opts = (
                with_fallback_player_clients(ydl_opts) if is_missing_formats_error(exc) else None
            )
            if fallback_opts is None:
                raise
            clients = fallback_opts["extractor_args"]["youtube"]["player_client"]
            logging.warning(
                "yt-dlp found no playable formats: url=%s error=%s; retrying with player_client=%s",
                url,
                exc,
                ",".join(clients),
            )
        self._run_ytdlp_download(url, fallback_opts)

    _resolve_downloaded_path = staticmethod(resolve_downloaded_path)

    def _extract_info(self, url: str, ydl_opts: dict[str, Any]) -> Optional[dict[str, Any]]:
        with cookie_file_guard(ydl_opts):
            with self._youtube_dl_factory(ydl_opts) as ydl:
                return ydl.extract_info(url, download=False)

    @staticmethod
    def _has_video_streams(info: Optional[dict[str, Any]]) -> bool:
        formats = (info or {}).get("formats") or []
        return any(fmt.get("vcodec") not in (None, "none") for fmt in formats)

    def _extract_info_with_fallbacks(
        self, url: str, ydl_opts: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Extract metadata, retrying with other clients when only storyboards exist.

        `ignore_no_formats_error` keeps a refused extraction from raising, so without
        this retry the caller receives an info dict with storyboards only and the
        download has to fail once before the fallback clients are tried.
        """
        info = self._extract_info(url, ydl_opts)
        if self._has_video_streams(info):
            return info
        fallback_opts = with_fallback_player_clients(ydl_opts)
        if fallback_opts is None:
            return info
        clients = fallback_opts["extractor_args"]["youtube"]["player_client"]
        logging.warning(
            "YouTube metadata has no video formats: url=%s; retrying with player_client=%s",
            url,
            ",".join(clients),
        )
        fallback_info = self._extract_info(url, fallback_opts)
        return fallback_info if self._has_video_streams(fallback_info) else info

    def get_youtube_video(self, url: str) -> Optional[dict[str, Any]]:
        try:
            ydl_opts = build_ytdlp_youtube_options(
                skip_download=True,
                ignore_no_formats_error=True,
            )
            return self._extract_info_with_fallbacks(url, ydl_opts)
        except Exception as exc:
            note_failure(exc)
            logging.error("Error fetching YouTube info: %s", exc)
            return None

    def search_youtube_track(self, query: str) -> Optional[dict[str, Any]]:
        if not query.strip():
            return None
        try:
            ydl_opts = build_ytdlp_youtube_options(
                skip_download=True,
                extract_flat="in_playlist",
                playlistend=1,
                noplaylist=False,
            )
            with cookie_file_guard(ydl_opts):
                with self._youtube_dl_factory(ydl_opts) as ydl:
                    search = ydl.extract_info(f"ytsearch1:{query}", download=False)
            entries = (search or {}).get("entries") or []
            if not entries:
                return None
            candidate = entries[0] or {}
            candidate_url = candidate.get("webpage_url") or candidate.get("url")
            if not candidate_url and candidate.get("id"):
                candidate_url = f"https://www.youtube.com/watch?v={candidate['id']}"
            if not candidate_url:
                return None
            return self.get_youtube_video(str(candidate_url))
        except Exception as exc:
            note_failure(exc)
            logging.error("YouTube track search failed: query=%s error=%s", query, exc)
            return None

    @download_attempt
    async def download_stream(
        self,
        stream: dict,
        filename: str,
        source: str,
        *,
        user_id: Optional[int] = None,
        chat_id: Optional[int] = None,
        size_hint: Optional[int] = None,
        max_size_bytes: Optional[int] = None,
        on_queued=None,
        on_progress=None,
        on_retry=None,
    ) -> Optional[DownloadMetrics]:
        url = stream.get("url")
        if not url:
            logging.error("Stream missing URL for %s", source)
            return None

        headers = stream.get("http_headers") or {}
        try:
            kwargs = {"headers": headers}
            if user_id is not None:
                kwargs["user_id"] = user_id
            if chat_id is not None:
                kwargs["chat_id"] = chat_id
            if size_hint is not None:
                kwargs["size_hint"] = size_hint
            if max_size_bytes is not None:
                kwargs["max_size_bytes"] = max_size_bytes
            if on_queued is not None:
                kwargs["on_queued"] = on_queued
            if on_progress is not None:
                kwargs["on_progress"] = on_progress

            async def _download_once():
                return await self._downloader.download(url, filename, **kwargs)

            metrics = await self._retry_async_operation(
                _download_once,
                attempts=3,
                retry_on_exception=lambda exc: not isinstance(
                    exc,
                    (DownloadRateLimitError, DownloadQueueBusyError, DownloadTooLargeError),
                ),
                on_retry=on_retry,
            )
            if metrics:
                log_download_metrics(source, metrics)
            return metrics
        except (DownloadRateLimitError, DownloadQueueBusyError, DownloadTooLargeError):
            raise
        except Exception as exc:
            note_failure(exc)
            logging.error("Falha ao baixar stream: source=%s url=%s error=%s", source, url, exc)
            return None

    @download_attempt
    async def download_with_ytdlp(self, url: str, filename: str) -> Optional[str]:
        out_path = self._downloader._resolve_target_path(filename)
        os.makedirs(os.path.dirname(out_path) or self._output_dir, exist_ok=True)
        ydl_opts = build_ytdlp_youtube_options(
            format=YTDLP_FORMAT_720,
            outtmpl=out_path,
            merge_output_format="mp4",
        )
        try:
            await asyncio.to_thread(self._run_ytdlp_download_with_fallbacks, url, ydl_opts)
            resolved_path = self._resolve_downloaded_path(out_path)
            logging.info("yt-dlp fallback succeeded: url=%s path=%s", url, resolved_path)
            return resolved_path
        except Exception as exc:
            note_failure(exc)
            logging.error("yt-dlp fallback failed: url=%s error=%s", url, exc)
            return None

    @download_attempt
    async def download_with_ytdlp_metrics(
        self,
        url: str,
        filename: str,
        format_selector: str,
        source: str,
        *,
        max_filesize: Optional[int] = None,
        merge_output_format: Optional[str] = "mp4",
        on_progress: Optional[Callable[[int, Optional[int], Optional[float]], None]] = None,
    ) -> Optional[DownloadMetrics]:
        out_path = self._downloader._resolve_target_path(filename)
        os.makedirs(os.path.dirname(out_path) or self._output_dir, exist_ok=True)
        ydl_opts = build_ytdlp_youtube_options(
            format=format_selector,
            outtmpl=out_path,
        )
        if merge_output_format:
            ydl_opts["merge_output_format"] = merge_output_format
        if max_filesize is not None:
            ydl_opts["max_filesize"] = int(max_filesize)

        # Hook do yt-dlp em tempo real
        if on_progress:
            def _ytdlp_hook(d: dict[str, Any]) -> None:
                if d.get("status") == "downloading":
                    dl_bytes = d.get("downloaded_bytes") or 0
                    total = d.get("total_bytes") or d.get("total_bytes_estimate")
                    speed = d.get("speed")
                    try:
                        on_progress(dl_bytes, total, speed)
                    except Exception:
                        pass
            ydl_opts["progress_hooks"] = [_ytdlp_hook]

        start = time.monotonic()
        try:
            await asyncio.to_thread(self._run_ytdlp_download_with_fallbacks, url, ydl_opts)
            resolved_path = self._resolve_downloaded_path(out_path)
            elapsed = time.monotonic() - start
            metrics = DownloadMetrics(
                url=url,
                path=resolved_path,
                size=os.path.getsize(resolved_path),
                elapsed=elapsed,
                used_multipart=False,
                resumed=False,
            )
            log_download_metrics(source, metrics)
            return metrics
        except Exception as exc:
            note_failure(exc)
            logging.error("yt-dlp download failed: source=%s url=%s error=%s", source, url, exc)
            return None

    @download_attempt
    async def download_mp3_with_ytdlp_metrics(
        self,
        url: str,
        base_name: str,
        source: str,
        *,
        max_filesize: Optional[int] = None,
    ) -> Optional[DownloadMetrics]:
        base_path = os.path.join(self._output_dir, base_name)
        out_template = f"{base_path}.%(ext)s"
        final_path = f"{base_path}.mp3"
        ydl_opts = build_ytdlp_youtube_options(
            format="bestaudio[ext=m4a]/bestaudio/best",
            outtmpl=out_template,
            postprocessors=mp3_extract_postprocessors(),
            merge_output_format="mp3",
        )
        # `build_ytdlp_youtube_options` only sets player_client when the operator
        # configured it, so yt-dlp keeps choosing the audio clients by itself.

        if max_filesize is not None:
            ydl_opts["max_filesize"] = int(max_filesize)
        start = time.monotonic()
        try:
            await asyncio.to_thread(self._run_ytdlp_download_with_fallbacks, url, ydl_opts)
            elapsed = time.monotonic() - start
            resolved_path = final_path if os.path.exists(final_path) else None
            if not resolved_path:
                matches = glob.glob(f"{base_path}.*")
                resolved_path = matches[0] if matches else None
            if not resolved_path or not os.path.exists(resolved_path):
                logging.error("yt-dlp mp3 output missing: url=%s base=%s", url, base_path)
                return None
            metrics = DownloadMetrics(
                url=url,
                path=resolved_path,
                size=os.path.getsize(resolved_path),
                elapsed=elapsed,
                used_multipart=False,
                resumed=False,
            )
            log_download_metrics(source, metrics)
            return metrics
        except Exception as exc:
            note_failure(exc)
            logging.error("yt-dlp mp3 download failed: source=%s url=%s error=%s", source, url, exc)
            return None

    async def download_media(self, url: str, filename: str, format_candidates: list[str]) -> bool:
        del format_candidates
        metrics = await self.download_stream({"url": url}, filename, "youtube_legacy")
        return metrics is not None
