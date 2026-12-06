import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers import twitter


@pytest.mark.asyncio
async def test_two_twitter_requests_keep_one_fileset_each_until_delivery(monkeypatch, tmp_path):
    settings = {"captions": "off", "delete_message": "off"}
    monkeypatch.setattr(twitter, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(twitter, "should_skip_duplicate_business_message", AsyncMock(return_value=False))
    monkeypatch.setattr(twitter, "get_message_text", lambda m: m.text)
    monkeypatch.setattr(twitter, "load_user_settings", AsyncMock(return_value=settings))
    monkeypatch.setattr(twitter, "get_bot_url", AsyncMock(return_value="https://t.me/TestBot"))
    monkeypatch.setattr(twitter, "claim_message_request", AsyncMock(side_effect=lambda *_a, **_kw: SimpleNamespace(mark_success=lambda: None,finish=lambda: None)))
    monkeypatch.setattr(twitter, "bot", SimpleNamespace(send_chat_action=AsyncMock()))
    monkeypatch.setattr(twitter, "db", SimpleNamespace(get_language=AsyncMock(return_value="pt")))
    monkeypatch.setattr(twitter, "safe_delete_message", AsyncMock())
    monkeypatch.setattr(twitter, "maybe_delete_user_message", AsyncMock())
    monkeypatch.setattr(twitter, "handle_download_error", AsyncMock())
    monkeypatch.setattr(twitter, "react_to_message", AsyncMock())
    monkeypatch.setattr(twitter.kb, "return_video_info_keyboard", lambda *_a, **_kw: None)
    dirs = []
    delivered = []

    async def download(_url, *, output_dir):
        folder = Path(output_dir)
        dirs.append(folder)
        target = folder / "same-post.mp4"
        target.write_bytes(b"video")
        return SimpleNamespace(
            media_list=[SimpleNamespace(url=str(target), type="video", thumb=None,
                                       width=2, height=2, duration=1)],
            description="", likes=0, replies=0, retweets=0,
        )

    both = asyncio.Event()
    async def send(*, video, **_kwargs):
        delivered.append(Path(video.path))
        if len(delivered) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=3)
        assert Path(video.path).is_file()

    monkeypatch.setattr(twitter, "download_twitter_media", download)
    def message(user):
        return SimpleNamespace(
            text="https://x.com/example/status/123", from_user=SimpleNamespace(id=user),
            chat=SimpleNamespace(id=user), answer=AsyncMock(), answer_video=AsyncMock(side_effect=send),
        )
    handler = getattr(twitter.handle_twitter_message, "__wrapped__", twitter.handle_twitter_message)
    await asyncio.gather(handler(message(1)), handler(message(2)))
    assert len(delivered) == 2
    assert len(set(dirs)) == 2
    assert not any(folder.exists() for folder in dirs)
    twitter.handle_download_error.assert_not_called()
