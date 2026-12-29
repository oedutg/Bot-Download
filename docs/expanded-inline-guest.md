# Expanded Inline Query and Guest Mode

Existing Inline Query and Guest Mode handlers for TikTok, YouTube/YouTube Music,
Instagram, X/Twitter, SoundCloud, Pinterest, Threads and Deezer are unchanged.

New public, single-result adapters: Telegram Story, Bluesky, VK, Kwai,
Facebook, Twitch clips, LinkedIn posts, Reddit (anonymous public native
posts), MediaFire files, MEGA single files and Google Drive public files.

Spotify track links can use an already cached Telegram audio file ID. Uncached
tracks and playlists/albums open the existing private bot flow instead of
performing another external music search from a public chat.

On an inline or guest query, return a personal, non-cached result without
downloading the media. The inline result selection, retry button or Guest
Mode response schedules the same owner-checked, rate-limited queue job.
An inline edit uses a Telegram file ID from a temporary upload to CHANNEL_ID;
the temporary channel message and local files are then removed. Stories are
never persisted in the file cache and their public/protection checks are
repeated on each download. Existing user settings and six locale catalogs are
used. The bot must be able to send and delete messages in its configured
cache channel and must have chosen-inline-result feedback enabled for
automatic selection (the retry/download button also works).

Telegram can only post one result per guest query or selected inline result;
multi-item albums, longer text, unsupported native formats and workflows
requiring authentication stay in the private bot. Adult-site handlers remain
subject to existing chat-specific settings in ordinary message routing;
they are not enabled in inline/guest contexts with unknown group policies.
Arbitrary URLs are not routed through the new public adapters.

Test these changes with owned or authorized public photos, videos and files:
an inline selection should edit the placeholder, a guest mention should do
the same without another tap, a different user's retry should not start the
download, a public multi-item post should open the private bot, and failed or
protected media should never upload. Test the existing YouTube/PO Token flow
separately; this change does not modify it.
