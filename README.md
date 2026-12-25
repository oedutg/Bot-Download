# Downloader-Bot

A production-oriented Telegram bot for downloading media from major social platforms, with inline delivery, PostgreSQL-backed state, structured logging, and a queue designed for real-world load.

The project is built on `aiogram 3`, uses `SQLAlchemy + Alembic` for persistence, and supports both local development and Docker-based deployment.

![Downloader-Bot](https://socialify.git.ci/Mak5er/Downloader-Bot/image?description=1&language=1&name=1&owner=1&theme=Dark)

## Features

- Download media from TikTok, Instagram, Threads, YouTube, SoundCloud, Spotify, Pinterest, and X/Twitter
- Download public Threads post photos, videos, and carousels directly from their page metadata
- Support direct bot usage and Telegram inline mode flows
- Per-user settings for captions, info buttons, URL buttons, MP3 buttons, and auto-delete
- Shared download queue with backpressure, retries, and large-download worker handoff
- PostgreSQL persistence for users, settings, analytics, and file cache
- Admin tools for runtime stats, session metrics, user management, and log access
- Structured event and performance logging for easier debugging and operations

## Stack

- Python 3.14
- aiogram 3
- PostgreSQL
- SQLAlchemy 2 + Alembic
- yt-dlp
- aiohttp / httpx
- Docker / Docker Compose
- pytest

## Supported flows

### User-facing

- `/start` to initialize the bot
- `/settings` to configure delivery behavior
- `/stats` to view usage statistics
- Inline queries for supported services where Telegram inline delivery is available

### Admin

- `/admin`
- `/perf`
- `/session`

## Architecture

The codebase is split into a few clear layers:

- [`handlers`](./handlers) contains Telegram message, callback, and inline-query flows
- [`services/platforms`](./services/platforms) contains platform-specific media extraction and download logic
- [`services/download`](./services/download) contains the shared queue and worker logic
- [`services/storage`](./services/storage) contains the database models, repositories, caching, and schema bootstrap
- [`services/runtime`](./services/runtime) contains transient runtime state such as dedupe, pending requests, and live stats
- [`middlewares`](./middlewares) contains antiflood, chat tracking, ban checks, and private-chat guard behavior
- [`tests`](./tests) covers handlers, runtime services, startup, storage, queue behavior, and deployment helpers

## Quick Start

### 1. Clone the repository

```bash
git clone https://github.com/Mak5er/Downloader-Bot.git
cd Downloader-Bot
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

For development and tests:

```bash
pip install -r requirements-dev.txt
```

### 3. Configure environment

Create a `.env` file in the project root:

```env
BOT_TOKEN=your_telegram_bot_token
DATABASE_URL=postgresql://user:password@host:5432/dbname
ADMIN_ID=123456789
CUSTOM_API_URL=http://your-telegram-bot-api:8081

# Optional but recommended depending on your deployment/features
MEASUREMENT_ID=
API_SECRET=
CHANNEL_ID=
COBALT_API_URL=
COBALT_API_KEY=
# Optional: enables richer Spotify album/track metadata; oEmbed works without credentials.
SPOTIFY_CLIENT_ID=
SPOTIFY_CLIENT_SECRET=
SPOTIFY_MARKET=UA

# Optional YouTube access helpers for yt-dlp
YTDLP_YOUTUBE_COOKIES_FILE=cookies/youtube.txt
# Alternative to a cookie file, useful only when running on the same machine as the browser:
# YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=firefox:Profile 1
# Browser cookies win over the cookie file; merge both jars only if you really need to:
# YTDLP_YOUTUBE_COOKIES_MERGE=1
# The Docker image includes Deno; outside Docker the bot also falls back to Node 22+.
# Override executable discovery only when a runtime is not on PATH:
# YTDLP_YOUTUBE_JS_RUNTIMES=deno:/path/to/deno,node:/path/to/node
# YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github
# Force innertube clients only when the diagnostic script says so (see "YouTube 403" below):
# YTDLP_YOUTUBE_PLAYER_CLIENT=tv_samsung,visionos
# Clients retried once when extraction returns storyboards instead of streams.
# Empty disables the retry; default is tv_samsung,visionos.
# YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS=tv_samsung,visionos
# YTDLP_YOUTUBE_PO_TOKEN=web.gvs+your_token

# Performance tuning
BOT_POLLING_TASKS_CONCURRENCY_LIMIT=256
BOT_SESSION_CONNECTION_LIMIT=400
DB_POOL_SIZE=32
DB_MAX_OVERFLOW=64
DB_POOL_TIMEOUT=30

# Anti-flood and dedupe
ANTIFLOOD_MESSAGE_LIMIT=4
ANTIFLOOD_MESSAGE_WINDOW_SECONDS=2
ANTIFLOOD_CALLBACK_LIMIT=6
ANTIFLOOD_CALLBACK_WINDOW_SECONDS=2
ANTIFLOOD_INLINE_LIMIT=4
ANTIFLOOD_INLINE_WINDOW_SECONDS=3
ANTIFLOOD_GLOBAL_LIMIT=8
ANTIFLOOD_GLOBAL_WINDOW_SECONDS=3
ANTIFLOOD_COOLDOWN_SECONDS=6
ANTIFLOOD_USER_TTL_SECONDS=180
ANTIFLOOD_MAX_TRACKED_USERS=50000
REQUEST_DEDUPE_ACTIVE_TTL_SECONDS=900
REQUEST_DEDUPE_COMPLETED_TTL_SECONDS=12
REQUEST_DEDUPE_MAX_ENTRIES=50000

# Download queue tuning
DOWNLOAD_QUEUE_MIN_WORKERS=3
DOWNLOAD_QUEUE_MAX_WORKERS=7
DOWNLOAD_QUEUE_MAX_SIZE=250
DOWNLOAD_QUEUE_PER_USER_RATE_LIMIT=4
DOWNLOAD_QUEUE_PER_USER_WINDOW_SECONDS=10
DOWNLOAD_QUEUE_PER_USER_MAX_PENDING=3
DOWNLOAD_QUEUE_PER_USER_PENDING_TIMEOUT_SECONDS=0
DOWNLOAD_QUEUE_SCALE_COOLDOWN_SECONDS=8
DOWNLOAD_QUEUE_IDLE_SCALE_DOWN_SECONDS=35
DOWNLOAD_MAX_WORKERS_CAP=6

# Batch link tuning
BATCH_LINKS_MAX_ITEMS=6
BATCH_LINKS_MIN_CONCURRENCY=1
BATCH_LINKS_MAX_CONCURRENCY=2
BATCH_LINKS_PARALLEL_QUEUE_DEPTH_THRESHOLD=2
BATCH_LINKS_PARALLEL_ACTIVE_JOBS_THRESHOLD=3
```

### 4. Run locally

```bash
python main.py
```

On startup the bot initializes the database schema via Alembic migrations automatically.

## YouTube Cookies

Some YouTube videos need an authenticated browser session for `yt-dlp` to work correctly. The bot automatically uses `cookies/youtube.txt` when that file exists. You can also override the path with `YTDLP_YOUTUBE_COOKIES_FILE`.

Recommended setup:

1. Install a browser extension that exports cookies in Netscape format, for example "Get cookies.txt LOCALLY".
2. Open `youtube.com` in the browser profile that has a normal signed-in YouTube session.
3. Export only YouTube cookies for `.youtube.com` / `youtube.com` in Netscape `cookies.txt` format.
4. Put the exported file at `cookies/youtube.txt`.
5. Keep `YTDLP_YOUTUBE_COOKIES_FILE=cookies/youtube.txt` in `.env`, or omit it and let the default path be used.
6. The image includes Deno and installs the matching `yt-dlp-ejs` package, so JS challenges work without extra configuration. If your network or deployment intentionally omits that package, set `YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github` as a fallback.
7. Restart the bot after replacing cookies or changing YouTube `yt-dlp` options.

Export the cookies the way the [yt-dlp wiki](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies)
recommends, otherwise YouTube rotates them and the bot starts failing with
`The provided YouTube account cookies are no longer valid ... LOGIN_REQUIRED`:
open a **private/incognito** window, sign in to YouTube, navigate to
`https://www.youtube.com/robots.txt`, export only `youtube.com` cookies, then **close**
the private window and never open that session again. Cookies harvested from a regular
profile that stays open (or that the bot reuses for other platforms) get rotated by
YouTube and stop working within minutes.

### Keeping cookies alive without regenerating them by hand

`--cookies-from-browser` looks convenient, but it is the variant that dies fastest:
YouTube rotates the session cookies on almost every request and yt-dlp can only write
rotated cookies back into a **cookie file**. With a browser jar there is nowhere to save
them, the browser keeps the stale copy, and the next run is answered with
`The provided YouTube account cookies are no longer valid` / `LOGIN_REQUIRED`.

So the low-maintenance setup is: seed a cookie file from the Firefox profile you already
keep signed in, and let yt-dlp maintain it.

```bash
# one-time seed (reads the profile, never modifies it)
venv/bin/python scripts/export_youtube_cookies.py \
  --profile firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release

# cron friendly: validates the current file and only re-seeds when the session died
venv/bin/python scripts/export_youtube_cookies.py --if-needed
```

The script reads `.env`, so `--if-needed` picks the profile from
`YTDLP_YOUTUBE_COOKIES_FROM_BROWSER`, then `YOUTUBE_FIREFOX_PROFILE`, then
`MEDIA_FIREFOX_PROFILE` — no flags needed in cron.

```env
YTDLP_YOUTUBE_COOKIES_FILE=cookies/youtube.txt
#YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=
YOUTUBE_FIREFOX_PROFILE=
```

Cron example (re-seeds only when needed, so nothing to do by hand):

```cron
*/15 * * * * cd /root/Bot-Download && venv/bin/python scripts/export_youtube_cookies.py --if-needed >> logs/youtube_cookies.log 2>&1
```

Fifteen minutes rather than daily: YouTube answers a flagged request by deleting the
session cookie itself (`Set-Cookie: LOGIN_INFO=; expires=...`) and yt-dlp writes that
deletion into the jar, so `cookies/youtube.txt` silently loses `LOGIN_INFO` while
`sapisid` stays — that is the `LOGIN_INFO=False | SAPISID=True` fingerprint. The browser
profile keeps its own untouched copy of the session, so a re-seed restores it; the cron
just has to notice quickly. Do not run the bot and a manual yt-dlp against the same jar
at the same time: both write the rotated cookies back and a concurrent write can leave
the file inconsistent.

`--if-needed` treats a file **without** `LOGIN_INFO` as dead and re-seeds it, because such
a file holds no session at all — even when some lenient player client still answers with
formats for a test video. `--if-needed` also validates with the player client from
`.env` (`YTDLP_YOUTUBE_PLAYER_CLIENT`), so "still works" means "works the way the bot will
call it", and it exits non-zero when the browser profile itself is signed out.

The only manual step left is signing in again in that browser profile when YouTube logs
the account out (the script and the bot both log `no longer valid` when it happens). A
jar summary such as `LOGIN_INFO=False | SAPISID=True` is the fingerprint of that state:
the cookies are there, the session behind them is not.

Use a **single** cookie source. `YTDLP_YOUTUBE_COOKIES_FILE` is ignored whenever
`YTDLP_YOUTUBE_COOKIES_FROM_BROWSER` is set (override with
`YTDLP_YOUTUBE_COOKIES_MERGE=1`), because yt-dlp writes the merged jar back into the
cookie file and the mixture makes YouTube invalidate the session. To keep the shared
Firefox profile for other platforms but use a cookie file for YouTube, set
`YOUTUBE_FIREFOX_PROFILE=` (empty) as well.

The `cookies` directory is kept in git with `cookies/.gitkeep`, but real cookie files are ignored by git and Docker builds. Treat `cookies/youtube.txt` like a password: do not commit it, paste it in chats, or bake it into images.

For Docker Compose, the repository mounts `./cookies` into the container as `/app/cookies`, so the same `cookies/youtube.txt` path works inside the container. The bot startup fixes ownership on that mount because `yt-dlp` may need to update the cookie jar.

## YouTube 403 / "Only images are available"

A log like this means YouTube refused the innertube player API request, so `yt-dlp` only found storyboards:

```text
[youtube] DhmxUZF9zCI: Downloading tv downgraded client config
[youtube] DhmxUZF9zCI: Downloading tv downgraded player API JSON
WARNING: [youtube] DhmxUZF9zCI: Unable to download API page: HTTP Error 403: Forbidden
WARNING: Only images are available for download. use --list-formats to see them
```

The cause is which innertube client your IP is allowed to use — not the URL, the cookies or the bot:

- Since the 2026.12 rollout every logged-in YouTube session is extracted with the
  `tv_downgraded` + `web` clients, and both need a GVS PO Token plus a "trusted" IP.
  Datacenter IPs (OVH, Contabo, Hetzner, ...) are frequently refused with `403`,
  which yt-dlp reports as "Unable to download API page".
- With cookies present, yt-dlp switches away from the PO-Token-free clients
  (`tv_samsung`, `visionos`) that plain `yt-dlp <url>` would use, so a signed-in
  cookie jar can make things **worse**.
- `--impersonate chrome` only changes the TLS fingerprint; it does not bypass the
  player API check.

### 1. Find out what still works on your server

Run the diagnostic with the bot virtualenv, on the same host (and same user) as the bot:

```bash
venv/bin/python scripts/diagnose_youtube_ytdlp.py https://youtube.com/shorts/DhmxUZF9zCI

# compare a specific cookie source, or probe from inside the VPN namespace:
venv/bin/python scripts/diagnose_youtube_ytdlp.py --cookies-from-browser "firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release" <url>
venv/bin/python scripts/diagnose_youtube_ytdlp.py --netns ph-proton <url>
```

It sweeps `default`, `tv_samsung,visionos`, `tv_downgraded`, `tv`, `web`, `android`,
`ios` and `mweb`, with and without cookies, and prints one line per attempt plus the
detected PO Token/JS runtimes. It never downloads media and never prints cookie values.

### 2. Apply the result

```env
# example: the only combination that returned real streams on that IP
YTDLP_YOUTUBE_PLAYER_CLIENT=tv_samsung,visionos
```

The bot also retries once with `YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS`
(default `tv_samsung,visionos`) whenever extraction returns storyboards instead of
streams — the exact signature of this failure. The retry happens twice: on the metadata
step (`YouTube metadata has no video formats ... retrying with player_client=...`) and,
if the first client still fails, on the download itself. Set the variable to an empty
value to disable both retries, and restart the bot after changing it.

Because the metadata step may now run twice, raise `YTDLP_YOUTUBE_INFO_TIMEOUT_SECONDS`
(default `45`) if a slow extraction hits the timeout.

### 2a-bis. The exported file vs the browser profile

Two ways to hand the session to yt-dlp, with different failure modes:

| | file (`cookies/youtube.txt`) | profile (`--cookies-from-browser`) |
|---|---|---|
| rotation | yt-dlp writes rotated cookies back | read-only, never written |
| a flagged request | YouTube's `Set-Cookie: LOGIN_INFO=; expires=…` is persisted, so the jar really loses the session | the deletion dies with that request; the next download reads the profile again |
| concurrency | every process that downloads rewrites the same file | the profile is only read |
| recovery | automatic (`--if-needed` re-seeds) | manual login in Firefox when YouTube invalidates the session for real |
| best for | many parallel consumers, unattended servers | one bot, one profile, and a dislike of re-seeding |

The profile mode is the simplest one that worked on a host where the jar kept losing
`LOGIN_INFO` right after a bot-check: nothing is written, so nothing rots.

```env
YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release
# YTDLP_YOUTUBE_COOKIES_FILE=      <- leave it out; a file is ignored anyway
# YTDLP_YOUTUBE_COOKIES_MERGE=1   <- only if you intentionally want both jars
YOUTUBE_FIREFOX_PROFILE=
```

With this mode the re-seed cron has nothing to do — remove it (`crontab -e`) — and the
bootstrapping script stays useful for the day you switch back: `--if-needed` writes the
file from the same profile. Do not combine both: yt-dlp writes the merged jar into the
file and YouTube then answers "the provided cookies are no longer valid".

### 2b. PO Token instead of cookies (no session to expire)

Cookies work until YouTube decides the session is no longer valid — on a shared
account or a datacenter IP that can be a matter of hours, and then the bot has to be
seed/fixed again. A PO Token removes the session entirely.

```bash
# docker backend needs nothing else; node backend needs Node >= 22 (+ canvas build deps)
scripts/setup_youtube_pot.sh                 # auto: docker if available, else node/deno
scripts/setup_youtube_pot.sh --backend docker --port 4416
scripts/setup_youtube_pot.sh --remove        # full rollback
```

It clones/builds the provider at a pinned release, installs the matching
`bgutil-ytdlp-pot-provider` plugin in the venv, keeps the provider on
`127.0.0.1:4416` (systemd unit or Docker restart policy) and health-checks `/ping`.

Then, in `.env`, drop the cookies and pick a client that uses the token:

```env
#YTDLP_YOUTUBE_COOKIES_FILE=
YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=
YOUTUBE_FIREFOX_PROFILE=
YTDLP_YOUTUBE_PLAYER_CLIENT=mweb
# only when the provider is not on 127.0.0.1:4416
# YTDLP_YOUTUBE_POT_BASE_URL=http://127.0.0.1:4417
```

Test before restarting the bot:

```bash
venv/bin/python scripts/diagnose_youtube_ytdlp.py \
  --cookie-modes without --clients mweb --clients web --clients default <url>
```

`environment` must list `pot: bgutil:http-<version> (external)` and `provider: ... ok`.

A token does **not** replace a session: when the player response is `LOGIN_REQUIRED`
(the usual case for a flagged datacenter IP) every client without cookies fails even
with the provider up. The combination worth running is **cookies + token + `web`**:

```env
YTDLP_YOUTUBE_COOKIES_FILE=/root/Bot-Download/cookies/youtube.txt
YTDLP_YOUTUBE_PLAYER_CLIENT=web
# opcional: com sessão viva, os clientes de TV podem encerrá-la; desligue o retry
YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS=
```

```bash
venv/bin/python scripts/diagnose_youtube_ytdlp.py --cookie-modes with \
  --clients web --clients mweb --clients default <url>
```
If a result column shows `sabr`, that client only offered SABR formats, which stable
yt-dlp cannot download yet — try another client. If the provider is unreachable:
`systemctl status bgutil-pot-provider` (or `docker logs bgutil-provider`), and check
that `canvas` compiled when you used the node backend.

### 2b-bis. One cookie file, one download at a time

`cookies/youtube.txt` is a single shared jar and yt-dlp **writes the rotated cookies back
into it when the `YoutubeDL` instance closes**. The bot allows several downloads at once,
so two workers could save that jar simultaneously: the last writer wins with a copy that
is only partially newer, YouTube sees mismatched account cookies, flags the request and
answers `Set-Cookie: LOGIN_INFO=; expires=...`. What you observe is "the account got
logged out" — and re-seeding a jar from that moment restores a session that keeps dying.

`services/platforms/ytdlp_helpers.cookie_file_guard()` serialises the yt-dlp runs that
share the same cookie path (locked per absolute path, so unrelated jars never wait on
each other). It wraps every download and every metadata extraction:

```env
YTDLP_COOKIE_FILE_LOCK=0   # opt out, restores the previous racy behaviour
```

Cost: YouTube jobs run one at a time per jar. That is the right trade for a service whose
scarcest resource is a session, not throughput. If you would rather keep parallelism, use
the browser-cookie mode in 2a-bis: it never writes anything, so nothing can race.

### 2c. When a valid session still returns only storyboards (SABR)

Signature, in this order: the jar has a live session (`LOGIN_INFO=True`, and
`scripts/export_youtube_cookies.py` prints `validation: ok`), the PO Token provider is
healthy (`[pot:bgutil:http] Generating a gvs PO Token`), and yet `web`, `mweb` and
`default` return nothing but `sb0..sb3 mhtml`, or only the progressive `18` on a video
that normally has DASH formats. That is not a cookie or IP problem: YouTube answered
with a **SABR-only** player response, and stable yt-dlp has no SABR downloader.

Confirm it in one step (the dump also contains tokens, delete the directory afterwards):

```bash
mkdir -p /tmp/ytp && cd /tmp/ytp && rm -f * && \
  /root/Bot-Download/venv/bin/yt-dlp --cookies /root/Bot-Download/cookies/youtube.txt \
  --extractor-args "youtube:player_client=web" --write-pages -F "<url>" >/dev/null 2>&1
grep -rl "serverAbrStreamingUrl" .
```

The fix is the in-review SABR downloader ([yt-dlp PR #13515](https://github.com/yt-dlp/yt-dlp/pull/13515)),
published as the `sabr` build of [bashonly/yt-dlp](https://github.com/bashonly/yt-dlp).
`scripts/install_youtube_sabr.sh` installs it together with the two pieces people always
forget (`protobug`, and the `default` extra that carries `requests`/`urllib3`):

```bash
scripts/install_youtube_sabr.sh                  # throwaway venv in /opt/yt-sabr
scripts/install_youtube_sabr.sh --bot            # the bot venv, so the bot itself uses it
scripts/install_youtube_sabr.sh --bot --remove   # back to the released build
```

Then test with the solver enabled:

```bash
/opt/yt-sabr/bin/yt-dlp --remote-components ejs:github \
  --cookies /root/Bot-Download/cookies/youtube.txt \
  --extractor-args "youtube:formats=duplicate;player-client=web" -F "<url>"
```

Rows with `sabr` in the `PROTO` column are exactly what the released yt-dlp cannot
handle. On the OVH host this ended a `web`-only storyboard listing with a full ladder
(`160`..`399` plus all audio tracks) and a real download. Three gotchas, all seen in
practice:

- `protobug` is only pulled in by the `default` extra; a bare tarball install makes
  yt-dlp warn `web client sabr formats will be skipped as protobug is not installed`
  and drop every SABR format. The script installs it and verifies SABR support.
- `--remote-components ejs:github` is required on the `sabr` build, otherwise the `n`
  challenge is not solved and yt-dlp says `n challenge solving failed: Some (or all)
  formats may be missing` before discarding everything, SABR included.
- Only the `web` client works on this IP: `mweb`, `tv`, `tv_simply` and `web_embedded`
  answer `403` on the player API even with a valid session and token (`tv_simply` is
  skipped outright because it does not accept cookies).

#### Updating the build (do this monthly, and whenever YouTube breaks again)

The `sabr` tag is a rolling pre-release, so "update" is "install it again"; a plain
`pip install -U yt-dlp` would silently replace it with the released build and the
storyboards come back. Check, then update, then prove it:

```bash
scripts/install_youtube_sabr.sh --bot --check   # installed vs the published build
scripts/install_youtube_sabr.sh --bot           # reinstall (picks the current build)
systemctl restart bot-download.service
venv/bin/yt-dlp --remote-components ejs:github \
  --cookies cookies/youtube.txt \
  --extractor-args "youtube:formats=duplicate;player-client=web" -F "<url>" | grep -cE "sabr"
```

The last command must print a number greater than zero. If `--check` says "the SABR
downloader is missing", the venv is on a released yt-dlp without SABR support.

The nightly `yt-dlp-auto-bump` workflow no longer proposes a released build on its own:
the bump only runs when it is dispatched with `bump=true` (or when the repository
variable `YTDLP_AUTO_BUMP` is `true`). The pin in `requirements.txt` describes CI, not
this host — here the build comes from the script above.

Nothing is lost if the build is replaced by accident: the code of the bot lives in git,
and the venv can be restored from a tarball. To keep such a rollback at hand:

```bash
SP=$(venv/bin/python -c "import sysconfig; print(sysconfig.get_paths()['purelib'])")
( cd "$SP" && tar czf /root/ytdlp-sabr-backup-$(date +%F).tgz \
    yt_dlp yt_dlp-*.*info yt_dlp_ejs yt_dlp_ejs-*.*info yt_dlp_plugins protobug protobug-*.*info )
tar tzf /root/ytdlp-sabr-backup-$(date +%F).tgz | grep -cE "\.(dist|egg)-info/(METADATA|PKG-INFO)$"  # 3
```

Restore with `systemctl stop`, `tar xzf <backup> -C "$SP"`, `systemctl start`.

When [PR #13515](https://github.com/yt-dlp/yt-dlp/pull/13515) lands in a release, drop the
fork for good: `scripts/install_youtube_sabr.sh --bot --remove` and
`venv/bin/pip install -U "yt-dlp[default]"`, then re-test. Keep
`YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github` — the JavaScript challenge solver is an
upstream requirement, not a SABR-build detail.

For the bot, which calls yt-dlp as a library:

```env
YTDLP_YOUTUBE_PLAYER_CLIENT=web
YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS=
YTDLP_YOUTUBE_EXTRACTOR_ARGS=formats=duplicate;player-client=web
YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github
```

`YTDLP_YOUTUBE_EXTRACTOR_ARGS` is passed straight to the youtube extractor (same syntax
as `--extractor-args`, dashes or underscores, `;` between options) and is applied after
`YTDLP_YOUTUBE_PLAYER_CLIENT`, so it can override it. `formats=duplicate` keeps the normal
formats alongside the SABR ones, which means the bot still works if YouTube stops sending
SABR-only responses. Leaving the fallback clients empty is deliberate: the TV clients
cannot download here and are only a way to get the session invalidated. Treat this build
as experimental — it is a moving PR, so keep the `--remove` command at hand and re-test
after every update.

### 3. If every client is refused

- **Old yt-dlp first**: a `403` on the player API is often just a stale extractor.
  Bumping `yt-dlp` (for example 2026.12.06 → 2026.12.12) made the exact same
  `default`+cookies combination return 21 formats again on a Contabo VPS, while the
  older build listed storyboards only. Always re-run the diagnostic after upgrading.
- **Egress IP**: the 403 follows the IP, so route YouTube through another exit.
  `--netns ph-proton` in the diagnostic (and `ip netns exec ph-proton yt-dlp ...`)
  tests this in seconds; a proxy works too (`--proxy`). Note that a VPN exit is not
  automatically better: in practice the VPN exit asked for a signed-in session for
  *every* client while the plain host IP worked, so test instead of assuming.
- **Update yt-dlp**: on this host that is **never** `pip install -U yt-dlp` — the venv
  runs the SABR build, and upgrading from PyPI silently replaces it with the released
  extractor, so the storyboards come back. Update with
  `scripts/install_youtube_sabr.sh --bot --check`, then `--bot`, `systemctl restart`,
  and prove it with `-F "<url>" | grep -cE sabr` > 0 (see "Updating the build").
  YouTube's anti-bot behaviour changes weekly, so check monthly.
- **PO Token provider**: install `bgutil-ytdlp-pot-provider` (its generator sidecar must
  also run) and test the `web` client. Without a provider, `web`, `mweb`, `ios` and
  `web_embedded` all fail; with one, yt-dlp may still only expose SABR-only formats,
  which stable yt-dlp cannot download yet.
- **Cookie hygiene**: a 131-cookie Firefox jar contains many unrelated `ST-*`/Google
  cookies; keep only `.youtube.com`/`google.com` entries in `cookies/youtube.txt` if the
  request gets rejected with 413.
- **Firefox, not Chrome**: a Chrome profile needs the OS keyring to decrypt its cookie
  database, so `YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=chrome:/path` usually loads an empty
  jar on a server (and the bot then also ignores `YTDLP_YOUTUBE_COOKIES_FILE`, it logs a
  warning about it). Use the Firefox profile whose `cookies.sqlite` is unencrypted, or an
  exported `cookies.txt`. When Firefox and a cookie file are both configured, yt-dlp
  merges the two jars.

## Docker

The repository includes a production-friendly multi-stage [`Dockerfile`](./Dockerfile) and a minimal [`docker-compose.yml`](./docker-compose.yml).

Run with the published image:

```bash
docker compose pull
docker compose up -d
```

Or build locally:

```bash
docker compose up -d --build
```

Notes:

- Downloads and logs are stored in named Docker volumes
- The container entrypoint prepares runtime paths and drops privileges before launching the app
- `ffmpeg` is installed in the runtime image

## Performance Profile

For a 4-core i5-7500, 16 GB RAM, and gigabit network, start with:

```env
BOT_POLLING_TASKS_CONCURRENCY_LIMIT=192
BOT_SESSION_CONNECTION_LIMIT=300
DB_POOL_SIZE=24
DB_MAX_OVERFLOW=48
DB_POOL_TIMEOUT=30

DOWNLOAD_QUEUE_MIN_WORKERS=3
DOWNLOAD_QUEUE_MAX_WORKERS=7
DOWNLOAD_QUEUE_MAX_SIZE=250
DOWNLOAD_QUEUE_PER_USER_RATE_LIMIT=4
DOWNLOAD_QUEUE_PER_USER_WINDOW_SECONDS=10
DOWNLOAD_QUEUE_PER_USER_MAX_PENDING=3
DOWNLOAD_QUEUE_PER_USER_PENDING_TIMEOUT_SECONDS=0
DOWNLOAD_QUEUE_SCALE_COOLDOWN_SECONDS=8
DOWNLOAD_QUEUE_IDLE_SCALE_DOWN_SECONDS=35
DOWNLOAD_MAX_WORKERS_CAP=6

BATCH_LINKS_MAX_ITEMS=6
BATCH_LINKS_MIN_CONCURRENCY=1
BATCH_LINKS_MAX_CONCURRENCY=2
BATCH_LINKS_PARALLEL_QUEUE_DEPTH_THRESHOLD=2
BATCH_LINKS_PARALLEL_ACTIVE_JOBS_THRESHOLD=3
```

This keeps CPU-heavy downloader work bounded while still letting the queue scale up under real demand. Batch links run with limited parallelism only when the queue is healthy; under load they fall back to sequential processing automatically.

## Logging and Observability

The bot writes both human-readable and structured logs:

- `logs/bot_log.log`
- `logs/error_log.log`
- `logs/events_log.jsonl`
- `logs/perf_log.jsonl`

The logging layer adds request-scoped context such as `service`, `flow`, and `request_id`, which makes it easier to trace a single user action across fetch, queue, download, and delivery steps.

Everything is enabled by default at `INFO`; there is nothing to turn on. Two variables tune
it:

```env
LOG_DIR=logs        # where the four log files live
LOG_LEVEL=DEBUG     # console + bot_log.log verbosity (INFO default, WARNING to quieten)
```

```bash
# live view under systemd (console sink goes to the journal)
journalctl -u bot-download.service -f -n 50
journalctl -u bot-download.service --since "1 hour ago" | grep -iE "youtube|yt-dlp"
# the files, with rotation kept at 5 MB x 5
tail -f logs/bot_log.log logs/error_log.log
```

### Retries stop at the failures a retry cannot fix

`handlers/youtube.py` retries a download up to three times, but only when the last
failure could change: `utils.download_errors.should_retry_download()` returns `False` for
`authentication`, `verification`, `not_found`, `restricted`, `too_large` and
`unsupported`. This matters most on YouTube, where each flagged request is answered by
deleting the session cookie — retrying an auth failure three times in seven seconds used
to turn "one restricted video" into "the whole bot needs a re-seed". A transient `403` on
the player API or a `503` still retries.

`LOG_LEVEL=WARNING` is the cheapest way to stop the journal from filling with per-request
`INFO` lines when only failures matter; `DEBUG` is what to use when a download needs
tracing line by line (it also surfaces yt-dlp's debug messages).

## Development Notes

- The project expects a custom Telegram Bot API endpoint via `CUSTOM_API_URL`
- PostgreSQL is required in normal operation
- Some platform flows rely on a Cobalt-compatible backend; set `COBALT_API_URL` and `COBALT_API_KEY` as needed
- Test coverage is centered around handlers, queue/runtime behavior, database access, migrations, and startup logic

Run tests with:

```bash
pytest
```

## Suggested Improvements

- Add a small health/readiness endpoint or admin health command that checks PostgreSQL connectivity, Telegram Bot API reachability, queue depth, and downloader worker status.
- Expand platform regression tests with saved extractor fixtures for TikTok, Instagram, YouTube, SoundCloud, Pinterest, and X/Twitter so platform-specific breakages are easier to catch before deployment.

## Contributing

Issues and pull requests are welcome. If you change runtime behavior, settings, platform handling, or deployment flow, please update the README and related tests in the same change.

## Repository Layout

```text
.
|-- handlers/
|-- services/
|   |-- download/
|   |-- inline/
|   |-- links/
|   |-- media/
|   |-- platforms/
|   |-- runtime/
|   `-- storage/
|-- middlewares/
|-- keyboards/
|-- messages/
|-- filters/
|-- tests/
|-- main.py
|-- config.py
|-- Dockerfile
`-- docker-compose.yml
```

## Bot

Public bot: [@MaxLoadBot](https://t.me/MaxLoadBot)

## Support the Project

If Downloader-Bot saves you time, you can support ongoing development and infrastructure costs:

- PayPal: [Donate](https://www.paypal.com/donate/?hosted_button_id=98QRTC2HFRA4Y)
- TRC20: `TS4Ktovpwz9n2Ws8q9YXC3npW8gXi4QyYi`
- BEP20: `0xE8F613484f84F1B70A777325771d3A3Ca33979Ab`
- Solana: `8pfgWjfvDUpmeszVXbRzbifFzUDzeNeGWuJf6HCcjAF7`
- ERC20: `0x9b38804F07A4ca4381a6Ef7F0022a3F4caBc5b6F`
- TON: `UQBm9KPhtMw-XVVjirUoa09wzrlyWsbeZhKfefl1Uw-qNZ-r`

## License

Released under the [MIT License](./LICENCE).
