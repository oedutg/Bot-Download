import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.media.photo_sound import is_tiktok_media_url, render_photo_sound


@pytest.fixture
def assets(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are required for media fixture")
    photo, audio = tmp_path / "photo.png", tmp_path / "sound.m4a"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=160x90",
        "-frames:v", "1", "-threads", "1", str(photo),
    ], check=True)
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1.25",
        "-c:a", "aac", str(audio),
    ], check=True)
    return photo, audio


def test_allowlist_requires_https_and_exact_domain_boundary():
    assert is_tiktok_media_url("https://p16.tiktokcdn.com/file?signature=opaque")
    for url in ("http://tiktokcdn.com/file", "https://tiktokcdn.com.evil.example/",
                "https://tiktokcdn.com@evil.example/", "https://tiktokcdn.com:8080/",
                "https://127.0.0.1/tiktokcdn.com"):
        assert not is_tiktok_media_url(url)


def test_ffmpeg_renders_still_with_real_aac_audio_and_keeps_length(assets, tmp_path):
    photo, sound = assets
    output = tmp_path / "post.mp4"
    video = asyncio.run(render_photo_sound(photo, sound, output, max_bytes=1_000_000))
    assert video and (video.width, video.height, video.duration) == (160, 90, 1)
    probe = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output),
    ]))
    assert [s["codec_name"] for s in probe["streams"]] == ["h264", "aac"]
    assert abs(float(probe["format"]["duration"]) - 1.25) < 0.25


def test_invalid_audio_returns_no_video_and_keeps_photo(assets, tmp_path):
    photo, _ = assets
    output = tmp_path / "post.mp4"
    assert asyncio.run(render_photo_sound(photo, photo, output, max_bytes=1_000_000)) is None
    assert photo.is_file() and not output.exists()


def test_tiktok_sends_mp4_then_removes_request_files(monkeypatch, assets):
    from handlers import tiktok

    photo, sound = assets
    async def fetch(_session, url, target, _limit):
        shutil.copyfile(photo if "image" in url else sound, target)
        return True

    def send(*, video, **kwargs):
        path = Path(video.path)
        assert path.is_file() and kwargs["supports_streaming"]
        sent.append(path)

    sent = []
    monkeypatch.setattr(tiktok, "fetch_tiktok_photo_asset", fetch)
    monkeypatch.setattr(tiktok.kb, "return_video_info_keyboard", lambda *a, **kw: None)
    message = SimpleNamespace(answer_video=AsyncMock(side_effect=send))
    info = SimpleNamespace(music_play_url="https://p16.tiktokcdn.com/sound", description="Post",
                           views=0, likes=0, comments=0, shares=0)
    assert asyncio.run(tiktok._send_tiktok_photo_with_sound(
        message, "https://p16.tiktokcdn.com/image", info, "https://www.tiktok.com/@u/photo/1",
        "https://t.me/TestBot", {"captions": "off"}, None, "pt", False,
    ))
    assert len(sent) == 1 and not sent[0].exists()
