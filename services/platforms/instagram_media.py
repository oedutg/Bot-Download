import time
import asyncio
import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, urlunparse

import httpx
from config import COBALT_API_KEY, COBALT_API_URL, MAX_FILE_SIZE
from services.media.photo_sound import render_photo_sound
from utils.cobalt_client import fetch_cobalt_data

logger = logging.getLogger(__name__)

# INSTAGRAM_FIREFOX_STORY_PATCH_V1
INSTAGRAM_STORY_GDL_BIN = os.getenv('INSTAGRAM_STORY_GDL_BIN', '').strip()
INSTAGRAM_FIREFOX_PROFILE = os.getenv('INSTAGRAM_FIREFOX_PROFILE', '').strip()

EXTENSION_COOKIES_PATH = "/root/Bot-Download/cookies.txt"
GDL_BIN = "/root/Bot-Download/venv/bin/gallery-dl"
YTDLP_BIN = "/root/Bot-Download/venv/bin/yt-dlp"

PUBLIC_COBALT_INSTANCES = [
    "https://cobalt-api.kwiatekm.tokyo",
    "https://cobalt.xy2.dev",
    "https://dl.khann.me",
    "https://api.cobalt.tools",
    "https://cobalt.ducks.party",
    "https://cobalt.canine.tools",
]

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def strip_instagram_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))


def _extract_story_target_id(url: str) -> Optional[str]:
    match = re.search(r"/stories/[^/?#&]+/(\d+)", url)
    return match.group(1) if match else None


def _extract_instagram_post_id(url: str) -> Optional[str]:
    story_id = _extract_story_target_id(url)
    if story_id:
        return story_id

    match = re.search(r"/(?:p|reel|reels|tv|stories/[^/?#&]+)/([A-Za-z0-9_-]+)", url)
    if match:
        return match.group(1)
    match_fallback = re.search(r"/(?:p|reel|reels|tv|stories)/([A-Za-z0-9_-]+)", url)
    return match_fallback.group(1) if match_fallback else None


@dataclass
class InstagramMedia:
    url: str
    type: str  # "photo" ou "video"
    thumb: Optional[str] = None
    width: Optional[int] = 1280
    height: Optional[int] = 720
    duration: Optional[int] = 0
    index: int = 0


@dataclass
class InstagramVideo:
    id: str
    description: str
    author: str
    media_list: list[InstagramMedia]
    attached_audio: str | None = None


def get_instagram_preview_url(media: Optional[InstagramMedia]) -> Optional[str]:
    if not media:
        return None
    return media.thumb or media.url


def _is_instagram_photo_post(url: str) -> bool:
    return bool(re.fullmatch(r"/p/[A-Za-z0-9_-]+/?", urlparse(url).path))


def _read_gallery_sidecar(path: str) -> dict:
    try:
        sidecar = Path(path + ".json")
        if sidecar.stat().st_size <= 1024 * 1024:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def _same_gallery_post(data: dict, post_id: str) -> bool:
    try:
        source = urlparse(data.get("post_url") or "")
        return (
            source.scheme == "https"
            and source.netloc.lower() in {"instagram.com", "www.instagram.com"}
            and source.path.rstrip("/") == f"/p/{post_id}"
        )
    except (AttributeError, TypeError, ValueError):
        return False


def _split_gallery_audio(
    files: list[str], post_id: str,
) -> tuple[list[str], list[str], list[str]]:
    """Keep audio artifacts out of photo/video albums, accepting only a matching post."""
    media, matching, discard = [], [], []
    for path in files:
        ext = Path(path).suffix.lower()
        data = _read_gallery_sidecar(path)
        if data.get("audio_url"):
            (matching if _same_gallery_post(data, post_id) else discard).append(path)
        elif ext in {".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wav", ".flac"}:
            discard.append(path)
        elif ext in {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm", ".mkv"}:
            media.append(path)
        else:
            discard.append(path)
    return media, matching, discard


def _remove_gallery_file(path: str) -> None:
    for item in (Path(path), Path(path + ".json")):
        try:
            item.unlink(missing_ok=True)
        except OSError:
            logger.warning("Instagram could not clean a gallery artifact")


async def _merge_instagram_photo_audio(result: InstagramVideo, output_dir: str) -> InstagramVideo:
    audio = result.attached_audio
    if not audio:
        return result
    result.attached_audio = None
    target = None
    keep_target = False
    try:
        photo = result.media_list[0]
        with tempfile.NamedTemporaryFile(prefix="instagram-photo-sound-", suffix=".mp4",
                                         dir=output_dir, delete=False) as file:
            target = Path(file.name)
        video = await render_photo_sound(Path(photo.url), Path(audio), target, max_bytes=MAX_FILE_SIZE)
        if video:
            result.media_list = [InstagramMedia(
                url=str(target), type="video", width=video.width,
                height=video.height, duration=video.duration, index=photo.index,
            )]
            keep_target = True
            _remove_gallery_file(photo.url)
        return result
    except OSError:
        return result
    finally:
        _remove_gallery_file(audio)
        if target is not None and not keep_target:
            _remove_gallery_file(str(target))


def _run_gallery_dl(url: str, output_dir: str, post_id: str, story_id: Optional[str] = None) -> Optional[InstagramVideo]:
    scratch = None
    promoted: list[str] = []
    try:
        want_audio = not story_id and _is_instagram_photo_post(url)
        os.makedirs(output_dir, exist_ok=True)
        if want_audio:
            # The same post can be requested concurrently by inline and chat.
            scratch = tempfile.mkdtemp(prefix="ig-photo-audio-", dir=output_dir)
            target_dir = scratch
        else:
            target_dir = os.path.join(output_dir, f"gdl_{post_id}")
            os.makedirs(target_dir, exist_ok=True)

        binary = GDL_BIN if os.path.exists(GDL_BIN) else "gallery-dl"
        if story_id and INSTAGRAM_STORY_GDL_BIN:
            if os.path.isfile(INSTAGRAM_STORY_GDL_BIN) and os.access(INSTAGRAM_STORY_GDL_BIN, os.X_OK):
                binary = INSTAGRAM_STORY_GDL_BIN
            else:
                logger.warning('Instagram Story: gallery-dl isolado nao encontrado')

        # Aqui entra a flag corrigida com {shortcode}_{num}.{extension}
        cmd = [
            binary,
            "--no-part",
            "--no-mtime",
            "--retries", "1",
            "-d", target_dir,
            "-o", "directory=",
            "--filename", ("{shortcode}_{media_id}_{num}.{extension}" if want_audio
                           else "{shortcode}_{num}.{extension}"),
            "--write-metadata",
            "--user-agent", BROWSER_UA,
        ]

        if story_id:
            cmd.extend(["--filter", f"str(media_id) == '{story_id}' or str(id) == '{story_id}' or str(post_id) == '{story_id}'"])

        if os.path.exists(EXTENSION_COOKIES_PATH) and os.path.getsize(EXTENSION_COOKIES_PATH) > 0:
            cmd.extend(["--cookies", EXTENSION_COOKIES_PATH])

        if story_id:
            # Remover filtros/templates de posts: o ID da URL ja seleciona o Story.
            for flag in ('--filter', '--filename', '--user-agent'):
                if flag in cmd:
                    pos = cmd.index(flag)
                    del cmd[pos:pos + 2]
            if INSTAGRAM_FIREFOX_PROFILE:
                cookies_db = os.path.join(INSTAGRAM_FIREFOX_PROFILE, 'cookies.sqlite')
                if os.path.isfile(cookies_db):
                    if '--cookies' in cmd:
                        pos = cmd.index('--cookies')
                        del cmd[pos:pos + 2]
                    cmd.extend(('--cookies-from-browser',
                                'firefox/instagram.com:' + INSTAGRAM_FIREFOX_PROFILE))
                else:
                    logger.warning('Instagram Story: Firefox cookies.sqlite ausente')

        if want_audio:
            cmd.extend(["-o", "extractor.instagram.audio=true"])
        cmd.append(url)

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=70)
        if proc.returncode != 0:
            if want_audio:
                logger.warning("Instagram gallery-dl exited with code %s", proc.returncode)
            else:
                logger.warning("gallery-dl output/warn: %s", proc.stderr)

        saved_files = []
        attached_audio = None
        caption = ""
        author = "instagram_user"

        for root, _, files in os.walk(target_dir):
            for file in files:
                fpath = os.path.join(root, file)
                if file.endswith(".json"):
                    try:
                        with open(fpath, "r", encoding="utf-8") as jf:
                            m_data = json.load(jf)
                            if want_audio and m_data.get("audio_url"):
                                continue
                            caption = caption or m_data.get("description") or m_data.get("caption") or ""
                            author = m_data.get("username") or m_data.get("author") or author
                    except Exception:
                        pass
                elif not file.endswith((".part", ".ytdl", ".txt")):
                    if os.path.getsize(fpath) > 0:
                        saved_files.append(fpath)

        if want_audio:
            saved_files, sounds, discard = _split_gallery_audio(saved_files, post_id)
            if len(saved_files) == len(sounds) == 1 and Path(saved_files[0]).suffix.lower() in {
                ".jpg", ".jpeg", ".png", ".webp",
            }:
                photo_meta = _read_gallery_sidecar(saved_files[0])
                # gallery-dl counts both the image and audio. Do not treat a
                # partially downloaded carousel as a single-photo post.
                if photo_meta.get("count") == 2 and _same_gallery_post(photo_meta, post_id):
                    attached_audio = sounds.pop()
            for path in sounds + discard:
                _remove_gallery_file(path)

        if not saved_files:
            return None

        # Ordena pelo sufixo numérico (_1, _2, _3...) para manter a ordem do carrossel
        def _sort_key(filepath: str):
            match = re.search(r"_(\d+)\.[^.]+$", filepath)
            return int(match.group(1)) if match else 0

        saved_files.sort(key=_sort_key)

        if story_id:
            matching_files = [f for f in saved_files if story_id in os.path.basename(f)]
            if matching_files:
                for f in saved_files:
                    if f not in matching_files:
                        try:
                            os.remove(f)
                        except Exception:
                            pass
                saved_files = matching_files
            else:
                logger.warning('Instagram Story: ID solicitado nao corresponde a midia baixada')
                return None

        if scratch:
            def move_out(path: str) -> str:
                with tempfile.NamedTemporaryFile(
                    prefix="instagram-gallery-", suffix=Path(path).suffix,
                    dir=output_dir, delete=False,
                ) as temp:
                    final = temp.name
                promoted.append(final)
                os.replace(path, final)
                return final

            saved_files = [move_out(path) for path in saved_files]
            if attached_audio:
                attached_audio = move_out(attached_audio)
        media_items = []
        for idx, fpath in enumerate(saved_files):
            ext = os.path.splitext(fpath)[1].lower()
            is_vid = ext in [".mp4", ".mov", ".mkv", ".webm"]
            media_items.append(
                InstagramMedia(
                    url=fpath,
                    type="video" if is_vid else "photo",
                    thumb=None,
                    width=1080,
                    height=1080,
                    duration=0,
                    index=idx,
                )
            )

        if media_items:
            return InstagramVideo(
                id=post_id, description=caption.strip(), author=author,
                media_list=media_items, attached_audio=attached_audio,
            )

    except Exception as exc:
        logger.warning("Instagram gallery-dl failed: %s", type(exc).__name__)
        for path in promoted:
            _remove_gallery_file(path)
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    return None


def _run_ytdlp(url: str, output_dir: str, post_id: str) -> Optional[InstagramVideo]:
    """Extrai vídeos, fotos e carrosséis do Instagram usando yt-dlp.

    Para vídeos, deixa o yt-dlp fazer o download normalmente.
    Para fotos/carrosséis, usa o JSON extraído pelo yt-dlp e baixa
    diretamente a melhor imagem disponível no CDN do Instagram.
    """
    try:
        binary = YTDLP_BIN if os.path.exists(YTDLP_BIN) else "yt-dlp"

        # Primeiro extrai os metadados do post inteiro. Isso também permite
        # detectar fotos/carrosséis, que o yt-dlp não baixa como formatos.
        metadata_cmd = [
            binary,
            "--ignore-no-formats-error",
            "--skip-download",
            "--dump-single-json",
            "--no-warnings",
            "--user-agent", BROWSER_UA,
        ]

        if os.path.exists(EXTENSION_COOKIES_PATH) and os.path.getsize(EXTENSION_COOKIES_PATH) > 0:
            metadata_cmd.extend(["--cookies", EXTENSION_COOKIES_PATH])

        metadata_cmd.append(url)

        metadata_proc = subprocess.run(
            metadata_cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )

        data = None
        if metadata_proc.stdout.strip():
            try:
                data = json.loads(metadata_proc.stdout)
            except json.JSONDecodeError:
                logger.warning("yt-dlp retornou JSON inválido para Instagram")

        if not isinstance(data, dict):
            data = {}

        caption = data.get("description") or ""
        author = (
            data.get("uploader")
            or data.get("channel")
            or data.get("uploader_id")
            or "instagram_user"
        )

        entries = data.get("entries")
        if not isinstance(entries, list) or not entries:
            entries = [data] if data else []

        media_items: list[InstagramMedia] = []

        # Fotos/carrosséis: entradas sem formatos de vídeo ainda contêm
        # thumbnails do CDN em resolução original/alta.
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue

            formats = entry.get("formats") or []
            has_video = bool(formats) or bool(entry.get("url"))

            if has_video:
                continue

            thumbnails = [
                thumb
                for thumb in (entry.get("thumbnails") or [])
                if isinstance(thumb, dict) and thumb.get("url")
            ]

            if thumbnails:
                # Do not HEAD/stream every thumbnail just to guess its size:
                # a carousel may list many URLs, each costing up to 8 seconds.
                # Prefer known dimensions, otherwise the last CDN candidate.
                best = max(
                    enumerate(thumbnails),
                    key=lambda pair: (
                        int(pair[1].get("width") or 0)
                        * int(pair[1].get("height") or 0),
                        pair[0],
                    ),
                )[1]
                image_url = best.get("url")
                width = best.get("width") or None
                height = best.get("height") or None
                logger.debug(
                    "Instagram image chosen from %s CDN candidates",
                    len(thumbnails),
                )
            else:
                image_url = entry.get("thumbnail")
                width = None
                height = None

            if not image_url:
                continue

            try:
                headers = {
                    "User-Agent": BROWSER_UA,
                    "Referer": "https://www.instagram.com/",
                }
                with httpx.Client(
                    timeout=20.0,
                    follow_redirects=True,
                    headers=headers,
                ) as client:
                    response = client.get(image_url)
                    response.raise_for_status()

                content_type = response.headers.get("content-type", "").lower()
                ext = "jpg"
                if "png" in content_type:
                    ext = "png"
                elif "webp" in content_type:
                    ext = "webp"

                target_file = os.path.join(
                    output_dir,
                    f"{post_id}_ytdlp_{idx + 1}.{ext}",
                )

                with open(target_file, "wb") as f:
                    f.write(response.content)

                if os.path.getsize(target_file) <= 0:
                    try:
                        os.remove(target_file)
                    except OSError:
                        pass
                    continue

                media_items.append(
                    InstagramMedia(
                        url=target_file,
                        type="photo",
                        thumb=None,
                        width=width or 1080,
                        height=height or 1080,
                        duration=0,
                        index=idx,
                    )
                )
            except Exception as exc:
                logger.warning(
                    "Falha ao baixar imagem %s via yt-dlp/CDN: %s",
                    idx + 1,
                    exc,
                )

        # Detecta vídeos mesmo quando o carrossel contém fotos.
        video_positions = [
            pos
            for pos, entry in enumerate(entries, start=1)
            if isinstance(entry, dict)
            and (entry.get("formats") or entry.get("url"))
        ]
        mixed_carousel = bool(media_items and video_positions)

        if media_items and not video_positions:
            return InstagramVideo(
                id=post_id,
                description=caption.strip(),
                author=author,
                media_list=media_items,
            )

        # Em carrosséis mistos, preserva a posição original.
        out_template = os.path.join(
            output_dir,
            (
                f"{post_id}_ytdlp_%(playlist_index)s_%(id)s.%(ext)s"
                if mixed_carousel
                else f"{post_id}_ytdlp_%(autonumber)s.%(ext)s"
            ),
        )

        download_cmd = [
            binary,
            "--yes-playlist",
            "--no-warnings",
            "-f", "bestvideo*+bestaudio/best",
            "--merge-output-format", "mp4",
            "--write-info-json",
            "--user-agent", BROWSER_UA,
            "-o", out_template,
        ]

        if os.path.exists(EXTENSION_COOKIES_PATH) and os.path.getsize(EXTENSION_COOKIES_PATH) > 0:
            download_cmd.extend(["--cookies", EXTENSION_COOKIES_PATH])

        if mixed_carousel:
            download_cmd.extend([
                "--playlist-items",
                ",".join(str(pos) for pos in video_positions),
            ])

        download_cmd.append(url)

        subprocess.run(
            download_cmd,
            capture_output=True,
            text=True,
            timeout=120,
        )

        info_json_pattern = os.path.join(
            output_dir,
            f"{post_id}_ytdlp_*.info.json",
        )
        info_files = sorted(glob.glob(info_json_pattern))

        for idx, info_path in enumerate(info_files):
            try:
                with open(info_path, "r", encoding="utf-8") as f:
                    info = json.load(f)

                caption = caption or info.get("description") or ""
                author = (
                    info.get("uploader")
                    or info.get("channel")
                    or author
                )

                base_name = info_path.replace(".info.json", "")
                target_file = None

                for ext in ("mp4", "mov", "mkv", "webm"):
                    candidate = f"{base_name}.{ext}"
                    if os.path.exists(candidate):
                        target_file = candidate
                        break

                if not target_file:
                    continue

                video_index = idx

                if mixed_carousel:
                    position_match = re.search(
                        r"_ytdlp_(\d+)_",
                        os.path.basename(info_path),
                    )
                    if not position_match:
                        logger.warning(
                            "Instagram: posição do vídeo desconhecida: %s",
                            info_path,
                        )
                        continue

                    video_index = int(position_match.group(1)) - 1

                media_items.append(
                    InstagramMedia(
                        url=target_file,
                        type="video",
                        thumb=None,
                        width=info.get("width") or 1080,
                        height=info.get("height") or 1920,
                        duration=int(info.get("duration") or 0),
                        index=video_index,
                    )
                )
            except Exception as file_err:
                logger.warning(
                    "Erro processando info do yt-dlp: %s",
                    file_err,
                )
            finally:
                try:
                    os.remove(info_path)
                except OSError:
                    pass

        if media_items:
            media_items.sort(key=lambda item: item.index)
            return InstagramVideo(
                id=post_id,
                description=caption.strip(),
                author=author,
                media_list=media_items,
            )

    except Exception as exc:
        logger.warning("yt-dlp falhou: %s", exc)

    return None


async def _download_cobalt_payload(data: dict, post_id: str, output_dir: str, is_reel: bool = False) -> Optional[InstagramVideo]:
    status = data.get("status")
    items_to_download = []

    if status == "picker" or "picker" in data:
        picker = data.get("picker") or []
        for item in picker:
            if isinstance(item, dict):
                m_url = item.get("url")
                m_type = item.get("type", "video" if is_reel else "photo")
                if m_url:
                    items_to_download.append((m_url, "video" if m_type == "video" else "photo"))
    elif data.get("url"):
        default_type = "video" if (is_reel or status in ["redirect", "tunnel", "stream"]) else "photo"
        items_to_download.append((data.get("url"), default_type))

    if not items_to_download:
        return None

    media_items = []
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        for idx, (m_url, m_type) in enumerate(items_to_download):
            try:
                resp = await client.get(m_url)
                if resp.status_code != 200:
                    continue

                content_type = resp.headers.get("Content-Type", "").lower()
                if "video" in content_type or m_url.endswith((".mp4", ".mov")) or is_reel:
                    m_type = "video"

                ext = "mp4" if m_type == "video" else "jpg"
                out_path = os.path.join(output_dir, f"{post_id}_cobalt_{idx}.{ext}")
                with open(out_path, "wb") as f:
                    f.write(resp.content)

                media_items.append(
                    InstagramMedia(
                        url=out_path,
                        type=m_type,
                        thumb=None,
                        width=1280,
                        height=720,
                        duration=0,
                        index=idx,
                    )
                )
            except Exception as exc:
                logger.warning("Falha ao baixar item %s do Cobalt: %s", m_url, exc)

    if media_items:
        return InstagramVideo(id=post_id, description="", author="instagram_user", media_list=media_items)
    return None


async def fetch_instagram_media(url: str, output_dir: str = "/root/Bot-Download/downloads") -> Optional[InstagramVideo]:
    story_id = _extract_story_target_id(url)
    clean_url = strip_instagram_url(url)
    post_id = _extract_instagram_post_id(url) or hashlib.blake2s(
        clean_url.encode("utf-8"),
        digest_size=8,
    ).hexdigest()
    is_reel = "/reel/" in url or "/reels/" in url

    os.makedirs(output_dir, exist_ok=True)
    loop = asyncio.get_running_loop()

    # 1. gallery-dl continua sendo a primeira tentativa.
    _t = time.monotonic()
    res_gdl = await loop.run_in_executor(
        None,
        _run_gallery_dl,
        clean_url,
        output_dir,
        post_id,
        story_id,
    )
    logger.warning(
        "Instagram fallback timing: stage=gallery_dl duration=%.2fs success=%s",
        time.monotonic() - _t,
        bool(res_gdl and res_gdl.media_list),
    )
    if res_gdl and res_gdl.media_list:
        return await _merge_instagram_photo_audio(res_gdl, output_dir)

    # 2. yt-dlp: resolve Reel/vídeo e também foto/carrossel via CDN.
    _t = time.monotonic()
    res_ytdlp = await loop.run_in_executor(
        None,
        _run_ytdlp,
        clean_url,
        output_dir,
        post_id,
    )
    logger.warning(
        "Instagram fallback timing: stage=yt_dlp duration=%.2fs success=%s",
        time.monotonic() - _t,
        bool(res_ytdlp and res_ytdlp.media_list),
    )
    if res_ytdlp and res_ytdlp.media_list:
        return res_ytdlp

    # 3. Cobalt local.
    payload = {
        "url": clean_url,
        "videoQuality": "1080",
        "downloadMode": "auto",
    }

    _t = time.monotonic()
    try:
        data = await fetch_cobalt_data(
            COBALT_API_URL,
            COBALT_API_KEY,
            payload,
            source="instagram",
            attempts=1,
            timeout=10,
        )
        if (
            data
            and isinstance(data, dict)
            and data.get("status") != "error"
        ):
            res = await _download_cobalt_payload(
                data,
                post_id,
                output_dir,
                is_reel=is_reel,
            )
            if res and res.media_list:
                return res
    except Exception as exc:
        logger.warning("Cobalt local falhou: %s", exc)
    finally:
        logger.warning(
            "Instagram fallback timing: stage=cobalt_local duration=%.2fs",
            time.monotonic() - _t,
        )

    # 4. Instâncias públicas do Cobalt.
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    _t_public = time.monotonic()

    async with httpx.AsyncClient(
        timeout=10.0,
        follow_redirects=True,
    ) as client:
        for base_url in PUBLIC_COBALT_INSTANCES:
            try:
                resp = await client.post(
                    f"{base_url.rstrip('/')}/",
                    json=payload,
                    headers=headers,
                )

                if resp.status_code != 200:
                    continue

                pub_data = resp.json()
                if pub_data.get("status") == "error":
                    continue

                res = await _download_cobalt_payload(
                    pub_data,
                    post_id,
                    output_dir,
                    is_reel=is_reel,
                )

                if res and res.media_list:
                    return res

            except Exception:
                continue

    logger.warning(
        "Instagram fallback timing: stage=cobalt_public duration=%.2fs success=False",
        time.monotonic() - _t_public,
    )

    return None
