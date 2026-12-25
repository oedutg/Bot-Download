"""Seed a writable YouTube cookie file from the browser profile.

Why a file and not `--cookies-from-browser`: YouTube rotates the session cookies on
almost every request, and yt-dlp can only write rotated cookies back into a **cookie
file**. With a browser jar there is nowhere to save them, so the browser keeps the
stale copy, YouTube answers `LOGIN_REQUIRED` / "the provided cookies are no longer
valid", and the session dies again. One file, seeded once and then maintained by
yt-dlp itself, is what removes the manual work.

Usage (same machine/user as the browser profile):

    venv/bin/python scripts/export_youtube_cookies.py
    venv/bin/python scripts/export_youtube_cookies.py --profile firefox:/home/firefoxbot/.config/mozilla/firefox/p2u2gipq.default-release
    venv/bin/python scripts/export_youtube_cookies.py --if-needed   # cron friendly

`--if-needed` validates the current file first and only re-seeds it when its session
is dead, so a daily cron keeps the bot alive without touching anything.

The profile is read, never modified. Cookie values are never printed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

try:
    import yt_dlp
    from yt_dlp.cookies import YoutubeDLCookieJar, extract_cookies_from_browser
except ModuleNotFoundError:  # pragma: no cover - depends on how the script is launched
    sys.exit("yt-dlp is not importable; run this script with the bot virtualenv python")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COOKIES_FILE = REPO_ROOT / "cookies" / "youtube.txt"
AUTH_COOKIE_PREFIXES = ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID")
# Public, always-available video used only to check whether the session is accepted.
PROBE_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
INVALID_MARKERS = ("no longer valid", "have likely been rotated", "sign in to confirm")


class QuietLogger:
    """yt-dlp logger that swallows cookie-extraction progress and keeps warnings."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        self.warnings.append(str(message))

    def error(self, message: str) -> None:
        self.warnings.append(str(message))


PROFILE_ENV_ORDER = (
    "YTDLP_YOUTUBE_COOKIES_FROM_BROWSER",
    "YOUTUBE_FIREFOX_PROFILE",
    "MEDIA_FIREFOX_PROFILE",
)
PLAYER_CLIENT_ENV = "YTDLP_YOUTUBE_PLAYER_CLIENT"


def env_player_clients() -> list[str]:
    """Player clients the bot itself would use, so validation matches production."""
    raw = os.getenv(PLAYER_CLIENT_ENV, "")
    return [part.strip() for part in raw.split(",") if part.strip()]


def load_env() -> None:
    """Load the bot's .env so `--if-needed` works from cron without extra flags."""
    try:
        from dotenv import load_dotenv
    except ModuleNotFoundError:  # pragma: no cover - dotenv ships with the bot
        return
    for candidate in (Path.cwd() / ".env", REPO_ROOT / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            return


def resolve_profile(value: Optional[str]) -> str:
    """Return `browser:/path`, falling back to the bot's own browser settings."""
    candidate = (value or "").strip()
    if candidate:
        return candidate if ":" in candidate else f"firefox:{candidate}"
    for env_name in PROFILE_ENV_ORDER:
        env_value = (os.getenv(env_name) or "").strip()
        if not env_value:
            continue
        # YTDLP_YOUTUBE_COOKIES_FROM_BROWSER already carries "browser:profile".
        return env_value if ":" in env_value else f"firefox:{env_value}"
    raise SystemExit(
        "no browser profile given; use --profile firefox:/path/to/profile, or set one of "
        f"{', '.join(PROFILE_ENV_ORDER)} in .env"
    )


def split_profile(value: str) -> tuple[str, Optional[str]]:
    browser, _sep, path = value.partition(":")
    browser = browser.strip().lower()
    if not browser:
        raise SystemExit(f"invalid --profile value: {value}")
    return browser, path.strip() or None


def jar_summary(jar: Any) -> dict[str, Any]:
    """Summarize an authenticated-session view of a cookie jar (no cookie values)."""
    names = {cookie.name for cookie in jar}
    return {
        "cookies": len(names),
        "login_info": "LOGIN_INFO" in names,
        "sapisid": any(name.startswith(AUTH_COOKIE_PREFIXES) or name == "SAPISID" for name in names),
    }


def looks_authenticated(summary: dict[str, Any]) -> bool:
    # Mirrors yt-dlp's own check: LOGIN_INFO plus a SAPISID variant.
    return bool(summary["login_info"] and summary["sapisid"])


def export_from_browser(profile: str, out_path: Path) -> dict[str, Any]:
    browser, path = split_profile(profile)
    jar = extract_cookies_from_browser(browser, path, QuietLogger())
    summary = jar_summary(jar)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    jar.filename = str(out_path)
    jar.save(ignore_discard=True, ignore_expires=True)
    try:
        # The bot keeps rotating these cookies in place, so only its user may read them.
        out_path.chmod(0o600)
    except OSError as exc:
        print(f"warning: could not set permissions on {out_path}: {exc}")
    if not out_path.is_file():
        raise SystemExit(f"yt-dlp did not write {out_path}")
    print(f"wrote {out_path} ({out_path.stat().st_size} bytes)")
    return summary


def _probe_copy(path: Path) -> tuple[Path, Optional[Path]]:
    """Validate a throwaway copy so a no-op run never rewrites the live jar.

    yt-dlp saves the rotated cookies when the YoutubeDL instance closes, so pointing it
    at the real file made every cron run write the jar the bot is downloading with.
    """
    try:
        with tempfile.NamedTemporaryFile(
            prefix="yt-cookie-probe-", suffix=".txt", delete=False
        ) as handle:
            temp_path = Path(handle.name)
        shutil.copy2(path, temp_path)
        return temp_path, temp_path
    except OSError:
        return path, None


def validate(path: Path, timeout: float) -> str:
    """Return 'ok', 'invalid' or 'error' for the session stored in `path`."""
    probe_path, temp_path = _probe_copy(path)
    try:
        return _validate_cookies(probe_path, timeout)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _validate_cookies(path: Path, timeout: float) -> str:
    logger = QuietLogger()
    options: dict[str, Any] = {
        "quiet": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
        "cookiefile": str(path),
        "cachedir": False,
        "socket_timeout": max(int(timeout), 1),
        "extractor_retries": 0,
        "logger": logger,
    }
    clients = env_player_clients()
    if clients:
        # Validate the way the bot runs: a lenient default client list can answer
        # "ok" on the probe video while the configured client returns LOGIN_REQUIRED.
        options["extractor_args"] = {"youtube": {"player_client": clients}}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(PROBE_URL, download=False) or {}
    except Exception as exc:  # noqa: BLE001 - any extractor error means "not usable"
        haystack = f"{exc}\n" + "\n".join(logger.warnings)
        if any(marker in haystack.lower() for marker in INVALID_MARKERS):
            return "invalid"
        print(f"validation error: {type(exc).__name__}: {exc}"[:300])
        return "error"
    haystack = "\n".join(logger.warnings).lower()
    if any(marker in haystack for marker in INVALID_MARKERS):
        return "invalid"
    formats = [fmt for fmt in info.get("formats") or [] if fmt.get("vcodec") not in (None, "none")]
    return "ok" if formats else "invalid"


def _print_summary(label: str, summary: dict[str, Any]) -> None:
    print(
        f"{label}: {summary['cookies']} cookies | LOGIN_INFO={summary['login_info']} "
        f"| SAPISID={summary['sapisid']} | authenticated={looks_authenticated(summary)}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--profile", help='browser spec, e.g. "firefox:/path/to/profile"')
    parser.add_argument("--out", default=str(DEFAULT_COOKIES_FILE), help="cookie file to write")
    parser.add_argument(
        "--if-needed",
        action="store_true",
        help="only re-export when the current file no longer authenticates",
    )
    parser.add_argument("--force", action="store_true", help="export even if the current file still works")
    parser.add_argument("--no-validate", action="store_true", help="skip the extraction check")
    parser.add_argument("--timeout", type=float, default=45.0, help="validation timeout in seconds")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    load_env()
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (Path.cwd() / out_path).resolve()
    if args.if_needed and args.no_validate:
        raise SystemExit("--if-needed needs validation; drop --no-validate")

    existing_file = out_path.is_file() and out_path.stat().st_size > 0
    if existing_file and not args.force:
        existing = YoutubeDLCookieJar(str(out_path))
        existing.load()
        existing_summary = jar_summary(existing)
        _print_summary(f"current {out_path.name}", existing_summary)
        if not looks_authenticated(existing_summary):
            # No LOGIN_INFO/SAPISID means the file holds no session at all. Do not
            # "validate" it: a lenient client can still answer formats for a video and
            # hide the fact that the session is gone (that is how --if-needed used to
            # report "nothing to do" forever on a signed-out jar).
            print(
                "the current file holds no signed-in session (LOGIN_INFO/SAPISID missing):\n"
                "sign in to YouTube in the browser profile, then run this script again"
            )
        elif not args.no_validate:
            status = validate(out_path, args.timeout)
            print(f"current file validation: {status}")
            if status == "ok":
                if args.if_needed:
                    print("cookie file still authenticates; nothing to do")
                    return 0
                print("current cookie file still works; pass --force to overwrite it anyway")
                return 0
            if status == "error" and args.if_needed:
                print("could not validate the current file (network/extractor error); aborting")
                return 1

    profile = resolve_profile(args.profile)
    print(f"reading cookies from {profile.split(':', 1)[0]} profile (read-only)")
    summary = export_from_browser(profile, out_path)
    _print_summary("exported cookies", summary)
    signed_out = not looks_authenticated(summary)
    if signed_out:
        print(
            "the browser profile is not signed in to YouTube: open that profile, sign in,\n"
            "then run this script again (the file was written anyway)"
        )
    if args.no_validate:
        return 1 if signed_out else 0
    status = validate(out_path, args.timeout)
    print(f"validation: {status}")
    if status != "ok":
        print(
            "session rejected. Re-export the way the yt-dlp wiki recommends: private window,\n"
            "sign in to YouTube, open https://www.youtube.com/robots.txt in that tab, export\n"
            "youtube.com cookies, close the window. See README 'YouTube 403'."
        )
        return 1
    return 1 if signed_out else 0


if __name__ == "__main__":
    raise SystemExit(main())
