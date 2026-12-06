import asyncio
import glob
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from typing import Optional
from mutagen import File as MutagenFile
from mutagen.id3 import APIC

from services.logger import logger as logging

logger = logging.bind(service="deezer")



@dataclass
class DeezerTrack:
    file_path: str
    title: str
    artist: str
    duration: int
    thumb_path: Optional[str] = None


def _extract_track_metadata(file_path: str) -> DeezerTrack:
    title = os.path.splitext(os.path.basename(file_path))[0]
    artist = "Deezer"
    duration = 0
    thumb_path = None

    try:
        audio = MutagenFile(file_path)
        if audio is not None:
            if hasattr(audio, "info") and hasattr(audio.info, "length"):
                duration = int(audio.info.length)

            if audio.tags:
                title = str(audio.tags.get("TIT2") or audio.tags.get("title", [title])[0] or title)
                artist = str(audio.tags.get("TPE1") or audio.tags.get("artist", [artist])[0] or artist)

                for tag in audio.tags.values():
                    if isinstance(tag, APIC):
                        thumb_path = file_path.rsplit(".", 1)[0] + "_thumb.jpg"
                        with open(thumb_path, "wb") as f:
                            f.write(tag.data)
                        break

                if not thumb_path and hasattr(audio, "pictures") and audio.pictures:
                    thumb_path = file_path.rsplit(".", 1)[0] + "_thumb.jpg"
                    with open(thumb_path, "wb") as f:
                        f.write(audio.pictures[0].data)

    except Exception as exc:
        logger.warning(f"Erro ao extrair metadados: {exc}")

    return DeezerTrack(
        file_path=file_path,
        title=title,
        artist=artist,
        duration=duration,
        thumb_path=thumb_path,
    )


def _prepare_deemix_session(config_dir: str) -> bool:
    """Use a local session, or provision it from the environment without logging it."""
    path = os.path.join(config_dir, ".arl")
    arl = os.getenv("DEEZER_ARL", "").strip()
    tmp = None
    try:
        if not arl:
            return os.path.isfile(path) and os.path.getsize(path) > 0
        if len(arl) > 4096 or any(c.isspace() for c in arl):
            return False
        os.makedirs(config_dir, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config_dir, delete=False) as f:
            tmp = f.name
            f.write(arl)
        os.replace(tmp, path)
        tmp = None
        return True
    except OSError:
        return False
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


async def download_deezer_track(url: str, output_dir: str) -> Optional[DeezerTrack]:
    home_dir = os.path.expanduser("~")
    config_home = os.getenv("XDG_CONFIG_HOME") or os.path.join(home_dir, ".config")
    if not _prepare_deemix_session(os.path.join(config_home, "deemix")):
        logger.warning("Deezer session is unavailable")
        return None
    os.makedirs(output_dir, exist_ok=True)

    start_time = time.time() - 2
    task_dir = tempfile.mkdtemp(prefix="dz_dl_")

    cmd = [
        "deemix",
        "-b", "1",
        "-p", task_dir,
        url,
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=task_dir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        await asyncio.wait_for(proc.communicate(), timeout=180)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        shutil.rmtree(task_dir, ignore_errors=True)
        logger.error(f"Timeout ao baixar Deezer: {url}")
        return None

    if proc.returncode != 0:
        logger.error("Falha deemix (code=%s)", proc.returncode)
        shutil.rmtree(task_dir, ignore_errors=True)
        return None

    possible_roots = [
        task_dir,
        os.path.join(task_dir, "deemix Music"),
        os.path.abspath(output_dir),
        os.path.join(home_dir, "deemix Music"),
        os.path.join(home_dir, "Music"),
    ]

    audio_extensions = {".mp3", ".flac", ".m4a", ".ogg"}
    found_files = []

    for root_path in possible_roots:
        if not os.path.exists(root_path):
            continue
        for root, _, files in os.walk(root_path):
            for file in files:
                ext = os.path.splitext(file)[1].lower()
                if ext in audio_extensions:
                    full_p = os.path.join(root, file)
                    try:
                        if os.path.getmtime(full_p) >= start_time:
                            found_files.append(full_p)
                    except OSError:
                        pass

    if not found_files:
        logger.error("Nenhum arquivo de áudio localizado após download do Deezer")
        shutil.rmtree(task_dir, ignore_errors=True)
        return None

    downloaded_file = max(found_files, key=os.path.getmtime)
    final_path = os.path.join(output_dir, os.path.basename(downloaded_file))

    shutil.move(downloaded_file, final_path)
    shutil.rmtree(task_dir, ignore_errors=True)

    return _extract_track_metadata(final_path)
