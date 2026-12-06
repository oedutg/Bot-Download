"""Render a still image with the playable audio attached to the same post."""

import asyncio
import json
import math
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp


_MAX_DURATION = 180
_RENDER_SLOTS = asyncio.Semaphore(2)
_TIKTOK_MEDIA_DOMAINS = (
    "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com", "tiktokv.com",
    "ibyteimg.com", "byteoversea.com", "muscdn.com", "tikwm.com",
)


@dataclass(frozen=True)
class PhotoSoundVideo:
    width: int
    height: int
    duration: int


def is_tiktok_media_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https" and parsed.username is None
            and parsed.password is None and parsed.port in (None, 443)
            and any(host == domain or host.endswith("." + domain) for domain in _TIKTOK_MEDIA_DOMAINS)
        )
    except (ValueError, TypeError, AttributeError):
        return False


async def fetch_tiktok_photo_asset(session, url: str, target: Path, max_bytes: int) -> bool:
    """Fetch a bounded direct media response; never follow unverified redirects."""
    if not is_tiktok_media_url(url):
        return False
    try:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200 or (response.content_length or 0) > max_bytes:
                return False
            read = 0
            with target.open("wb") as file:
                async for chunk in response.content.iter_chunked(64 * 1024):
                    read += len(chunk)
                    if read > max_bytes:
                        return False
                    file.write(chunk)
            return read > 0
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return False


async def _run(argv: list[str], timeout: float, *, capture: bool = False) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout)
        if proc.returncode:
            raise ValueError("invalid media or failed render")
        return stdout or b""
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def _probe(path: Path) -> dict:
    return json.loads(await _run([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-show_entries", "stream=codec_name,codec_type,width,height:format=duration,format_name",
        "-of", "json", str(path.resolve()),
    ], 8, capture=True))


async def render_photo_sound(
    photo: Path, audio: Path, output: Path, *, max_bytes: int,
) -> PhotoSoundVideo | None:
    """Build an MP4 with genuine audio; leave the inputs alone on failure."""
    try:
        async with _RENDER_SLOTS:
            if not all(path.is_file() and 0 < path.stat().st_size < 25 * 1024**2
                       for path in (photo, audio)):
                return None
            image, sound = await _probe(photo), await _probe(audio)
            streams = image.get("streams", [])
            if len(streams) != 1 or streams[0].get("codec_name") not in {"mjpeg", "png", "webp"}:
                return None
            still = streams[0]
            if not (0 < int(still.get("width", 0)) * int(still.get("height", 0)) <= 32_000_000):
                return None
            if not any(s.get("codec_type") == "audio" for s in sound.get("streams", [])):
                return None
            duration = float(sound.get("format", {}).get("duration") or 0)
            if not math.isfinite(duration) or not 0 < duration <= _MAX_DURATION:
                return None
            await _run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", "1",
                "-protocol_whitelist", "file", "-threads", "1",
                "-f", "image2", "-loop", "1", "-framerate", "12",
                "-c:v", still["codec_name"], "-i", str(photo.resolve()),
                "-protocol_whitelist", "file", "-i", str(audio.resolve()),
                "-map", "0:v:0", "-map", "1:a:0",
                "-vf", "scale=w='min(1080,iw)':h='min(1080,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
                "-t", str(duration), "-shortest", "-map_metadata", "-1", "-map_chapters", "-1",
                "-c:v", "libx264", "-threads:v", "2", "-tune", "stillimage",
                "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(output.resolve()),
            ], 75)
            if not 0 < output.stat().st_size <= max_bytes:
                raise ValueError("output exceeds allowed size")
            result = await _probe(output)
            streams = result.get("streams", [])
            video = next(s for s in streams if s.get("codec_name") == "h264")
            if not any(s.get("codec_name") == "aac" for s in streams):
                raise ValueError("missing output audio")
            result_duration = float(result.get("format", {}).get("duration") or 0)
            if abs(result_duration - duration) > 0.5:
                raise ValueError("wrong output duration")
            return PhotoSoundVideo(int(video["width"]), int(video["height"]), max(1, round(duration)))
    except (OSError, ValueError, TypeError, KeyError, StopIteration, asyncio.TimeoutError):
        output.unlink(missing_ok=True)
        return None
    except asyncio.CancelledError:
        output.unlink(missing_ok=True)
        raise
