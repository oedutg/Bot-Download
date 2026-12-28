"""Parse only public Telegram story permalinks, never ordinary post/invite links."""

from __future__ import annotations

import re

STORY_URL = re.compile(
    r"(?<![\w/])(https?://(?:t\.me|telegram\.me|telegram\.dog)/"
    r"([a-z0-9_]{1,32})/s/([1-9][0-9]{0,9})/?"
    r"(?:[?#][^\s<>\"']*)?)(?=$|[\s<>.,;:!?\])}\"'])",
    re.IGNORECASE,
)


def parse_story_url(text: str | None) -> tuple[str, int] | None:
    match = STORY_URL.search(text or "")
    if not match:
        return None
    username, story_id = match.group(2).lower(), int(match.group(3))
    if story_id > 2**31 - 1:
        return None
    return username, story_id


def extract_story_url(text: str | None) -> str | None:
    target = parse_story_url(text)
    if target:
        username, story_id = target
        return f"https://t.me/{username}/s/{story_id}"
    return None
