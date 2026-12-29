def _favicon_url(domain: str) -> str:
    return f"https://www.google.com/s2/favicons?sz=256&domain_url={domain}"


INLINE_SERVICE_ICONS: dict[str, str] = {
    "telegram_story": _favicon_url("https://telegram.org"),
    "bluesky": _favicon_url("https://bsky.app"),
    "vk": _favicon_url("https://vk.com"),
    "kwai": _favicon_url("https://www.kwai.com"),
    "facebook": _favicon_url("https://www.facebook.com"),
    "twitch": _favicon_url("https://www.twitch.tv"),
    "linkedin": _favicon_url("https://www.linkedin.com"),
    "reddit": _favicon_url("https://www.reddit.com"),
    "mediafire": _favicon_url("https://www.mediafire.com"),
    "mega": _favicon_url("https://mega.nz"),
    "google_drive": _favicon_url("https://drive.google.com"),
    "spotify": _favicon_url("https://open.spotify.com"),
    "deezer": _favicon_url("https://www.deezer.com"),
    "instagram": _favicon_url("https://www.instagram.com"),
    "threads": _favicon_url("https://www.threads.com"),
    "pinterest": _favicon_url("https://www.pinterest.com"),
    "soundcloud": _favicon_url("https://soundcloud.com"),
    "tiktok": _favicon_url("https://www.tiktok.com"),
    "twitter": _favicon_url("https://twitter.com"),
    "youtube": _favicon_url("https://www.youtube.com"),
}


def get_inline_service_icon(service: str) -> str | None:
    return INLINE_SERVICE_ICONS.get((service or "").strip().lower())
