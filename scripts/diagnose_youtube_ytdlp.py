"""Find a yt-dlp configuration that still returns playable YouTube formats.

YouTube started answering the innertube player API with HTTP 403 for many
datacenter IPs; when that happens yt-dlp still extracts the page and lists only
storyboards, and `download` fails with "Requested format is not available".
The failing client is IP/cookie dependent, so this script tries the useful
combinations and reports which ones expose real streams.

Run it with the bot virtualenv, on the same machine and as the same user:

    venv/bin/python scripts/diagnose_youtube_ytdlp.py https://youtube.com/shorts/XXXX

    # same sweep, but from inside the VPN network namespace used by the bot
    venv/bin/python scripts/diagnose_youtube_ytdlp.py --netns ph-proton <url>

This is a diagnostic only: it never downloads media and never prints cookies.
Exit code is 0 when at least one combination returned video formats, 1 otherwise.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
import urllib.request
from typing import Any, Iterable

try:
    import yt_dlp
except ModuleNotFoundError:  # pragma: no cover - depends on how the script is launched
    sys.exit("yt-dlp is not importable; run this script with the bot virtualenv python")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TIMEOUT_SECONDS = 60.0
PROBE_CLIENT_SETS: tuple[tuple[str, ...], ...] = (
    (),
    ("tv_samsung", "visionos"),
    ("tv_downgraded",),
    ("tv",),
    ("web",),
    ("android",),
    ("ios",),
    ("mweb",),
)
MARKERS = {
    "api_403": ("unable to download api page: http error 403", "http error 403: forbidden"),
    "api_429": ("http error 429", "too many requests"),
    "cookies_invalid": ("no longer valid", "have likely been rotated"),
    "pot_used": ("retrieved a gvs po token", "generating a gvs po token",
                 "retrieved a player po token", "retrieved a subs po token"),
    "bot_check": ("sign in to confirm", "confirm you're not a bot", "confirm you’re not a bot"),
    "sabr": ("sabr streaming", "sabr-only"),
    "login_required": ("please log in", "login required", "sign in"),
}


class CaptureLogger:
    """Collect yt-dlp messages instead of printing them."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def debug(self, message: str) -> None:
        self.messages.append(("debug", str(message)))

    def info(self, message: str) -> None:
        self.messages.append(("info", str(message)))

    def warning(self, message: str) -> None:
        self.messages.append(("warning", str(message)))

    def error(self, message: str) -> None:
        self.messages.append(("error", str(message)))

    def text(self, level: str | None = None) -> str:
        return "\n".join(msg for lvl, msg in self.messages if level is None or lvl == level)

    def find_markers(self) -> list[str]:
        haystack = " ".join(msg for _lvl, msg in self.messages).lower()
        return [name for name, needles in MARKERS.items() if any(n in haystack for n in needles)]


def load_env() -> None:
    """Mirror the bot: read .env before probing, so the sweep matches production."""
    try:
        from dotenv import load_dotenv
    except ModuleNotFoundError:  # pragma: no cover - dotenv ships with the bot
        return
    for candidate in (Path.cwd() / ".env", REPO_ROOT / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            return


def _split(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.replace(";", ",").split(",") if item.strip())


def _cookie_options(args: argparse.Namespace) -> dict[str, Any]:
    if args.cookies_from_browser:
        return {"cookiesfrombrowser": _parse_cookies_from_browser(args.cookies_from_browser)}
    candidates = [args.cookies, os.getenv("YTDLP_YOUTUBE_COOKIES_FILE")]
    candidates.append(str(REPO_ROOT / "cookies" / "youtube.txt"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and Path(candidate).stat().st_size > 0:
            return {"cookiefile": candidate}
    browser = os.getenv("YTDLP_YOUTUBE_COOKIES_FROM_BROWSER", "").strip()
    if browser:
        return {"cookiesfrombrowser": _parse_cookies_from_browser(browser)}
    return {}


def _parse_cookies_from_browser(value: str) -> tuple[str, str | None, str | None, str | None]:
    name, _, profile = value.partition(":")
    return name.strip().lower(), profile.strip() or None, None, None


def _base_options(args: argparse.Namespace) -> dict[str, Any]:
    options: dict[str, Any] = {
        "quiet": True,
        # With a capture logger nothing is printed, and verbose output is what
        # reveals the PO Token/JS runtime providers and the innertube client used.
        "verbose": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
        "noplaylist": True,
        "cachedir": False,
        "socket_timeout": 20,
        "retries": 0,
        "extractor_retries": 0,
        "logger": None,
    }
    if args.impersonate:
        options["impersonate"] = args.impersonate
    if args.proxy:
        options["proxy"] = args.proxy
    return options


def _summarize(info: dict[str, Any] | None) -> tuple[int, int, int]:
    formats = (info or {}).get("formats") or []
    video = [
        fmt for fmt in formats
        if fmt.get("vcodec") not in (None, "none") and fmt.get("acodec") != "none"
    ]
    video_only = [
        fmt for fmt in formats
        if fmt.get("vcodec") not in (None, "none") and fmt.get("acodec") == "none"
    ]
    audio = [fmt for fmt in formats if fmt.get("vcodec") == "none" and fmt.get("acodec") not in (None, "none")]
    heights = [int(fmt.get("height") or 0) for fmt in video + video_only]
    return len(video) + len(video_only), len(audio), max(heights) if heights else 0


def _extract(url: str, options: dict[str, Any], timeout: float) -> tuple[dict[str, Any] | None, BaseException | None, float]:
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_extract_sync, url, options)
        try:
            info, error = future.result(timeout=timeout)
        except FuturesTimeout:
            return None, TimeoutError(f"no answer in {timeout:.0f}s"), time.monotonic() - started
    return info, error, time.monotonic() - started


def _extract_sync(url: str, options: dict[str, Any]) -> tuple[dict[str, Any] | None, BaseException | None]:
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False), None
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises many extractor-specific errors
        return None, exc


def _describe(result: dict[str, Any]) -> str:
    if result["status"] == "ok":
        return f"OK  video={result['video']} audio={result['audio']} max_h={result['height']}"
    if result["status"] == "timeout":
        return f"TIMEOUT ({result['error']})"
    reason = result["status"].upper()
    lines = (result["error"] or "").splitlines()
    detail = lines[0] if lines else result.get("error_type", "")
    for prefix in ("ERROR: ", "[youtube] "):
        while detail.startswith(prefix):
            detail = detail[len(prefix):]
    detail = detail[:110]
    return f"{reason}: {detail}" if detail else reason


def _env_extra_extractor_args() -> dict[str, list[str]]:
    """`YTDLP_YOUTUBE_EXTRACTOR_ARGS`, parsed like `--extractor-args`."""
    raw = os.getenv("YTDLP_YOUTUBE_EXTRACTOR_ARGS", "")
    parsed: dict[str, list[str]] = {}
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        key = key.strip().lower().replace("-", "_")
        if key:
            parsed[key] = [item.strip() for item in value.split(",") if item.strip()]
    return parsed


def _env_remote_components() -> set[str]:
    raw = os.getenv("YTDLP_YOUTUBE_REMOTE_COMPONENTS", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _run_matrix(urls: Iterable[str], args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    base = _base_options(args)
    cookie_options = _cookie_options(args)
    # Mirror the bot: without the EJS solver the SABR build drops every format, and
    # without formats=duplicate the SABR-only responses look empty for every client.
    _base_youtube_args = _env_extra_extractor_args()
    remote_components = _env_remote_components()
    if remote_components:
        base["remote_components"] = remote_components
    client_sets = [_split(item) for item in args.clients] if args.clients else list(PROBE_CLIENT_SETS)
    cookie_modes = _split(args.cookie_modes) or ("with", "without")
    unknown_modes = set(cookie_modes) - {"with", "without"}
    if unknown_modes:
        sys.exit(f"unknown --cookie-modes value(s): {', '.join(sorted(unknown_modes))}; use with,without")
    if not cookie_options:
        cookie_modes = ("without",)

    results: list[dict[str, Any]] = []
    probe_diagnostics: dict[str, Any] = {}
    for url in urls:
        for mode in cookie_modes:
            for clients in client_sets:
                options = dict(base)
                options["logger"] = capture = CaptureLogger()
                if mode == "with" and cookie_options:
                    options.update(cookie_options)
                youtube_args = dict(_base_youtube_args)
                if clients:
                    youtube_args["player_client"] = list(clients)
                if youtube_args:
                    options["extractor_args"] = {"youtube": youtube_args}
                info, error, elapsed = _extract(url, options, args.timeout)
                video, audio, height = _summarize(info)
                if error is not None:
                    status = "error"
                elif video or audio:
                    status = "ok"
                else:
                    status = "no_formats"
                markers = capture.find_markers()
                result = {
                    "url": url,
                    "cookies": mode,
                    "clients": ",".join(clients) or "default",
                    "status": status,
                    "video": video,
                    "audio": audio,
                    "height": height,
                    "markers": markers,
                    "error": str(error or "")[:400],
                    "error_type": type(error).__name__ if error is not None else "",
                    "elapsed": elapsed,
                }
                results.append(result)
                _merge_diagnostics(probe_diagnostics, capture)
                _print_result(result)
    return results, probe_diagnostics


def _diagnostics_from(capture: CaptureLogger) -> dict[str, Any]:
    debug = capture.text("debug")
    diagnostics: dict[str, Any] = {"yt_dlp": yt_dlp.version.__version__}
    for line in debug.splitlines():
        if "PO Token Providers:" in line:
            diagnostics["pot"] = line.split("PO Token Providers:", 1)[1].strip()
        elif "JS Challenge Providers:" in line or "JS runtimes:" in line:
            key = "jscr" if "Challenge" in line else "js_runtimes"
            diagnostics[key] = line.split(":", 1)[1].strip()
        elif "Optional libraries:" in line:
            diagnostics["libraries"] = line.split(":", 1)[1].strip()
    return diagnostics


def _probe_pot_provider(timeout: float = 3.0) -> str:
    """Return the PO Token provider status reachable at the default/extra address."""
    addresses = ["http://127.0.0.1:4416"]
    configured = (os.getenv("YTDLP_YOUTUBE_POT_BASE_URL") or "").strip()
    if configured and configured not in addresses:
        addresses.append(configured)
    results = []
    for address in addresses:
        try:
            with urllib.request.urlopen(f"{address}/ping", timeout=timeout) as response:
                results.append(f"{address} ok ({response.read().decode().strip() or 'ping'})")
        except Exception as exc:  # noqa: BLE001 - any failure means "not reachable"
            results.append(f"{address} unreachable ({type(exc).__name__})")
    return "; ".join(results)


def _merge_diagnostics(target: dict[str, Any], capture: CaptureLogger) -> None:
    """Keep the most informative value seen across attempts (e.g. real POT providers)."""
    for key, value in _diagnostics_from(capture).items():
        current = str(target.get(key, "none")).strip().lower()
        if key not in target or (current == "none" and str(value).strip().lower() != "none"):
            target[key] = value


def _print_result(result: dict[str, Any]) -> None:
    label = f"{result['cookies']:>7} | {result['clients']:<20}"
    line = f"{label} | {_describe(result):<68} | {result['elapsed']:5.1f}s"
    if result["markers"]:
        line += " | " + ",".join(result["markers"])
    print(line, flush=True)


def _recommend(results: list[dict[str, Any]], diagnostics: dict[str, Any]) -> int:
    working = [item for item in results if item["status"] == "ok"]
    print("\n=== environment ===")
    for key, value in diagnostics.items():
        print(f"{key}: {value}")
    print("\n=== verdict ===")
    if working:
        best = max(working, key=lambda item: (item["height"], item["video"], item["audio"]))
        print(
            f"works with cookies={best['cookies']} player_client={best['clients']} "
            f"(video={best['video']} audio={best['audio']} max_h={best['height']})"
        )
        if best["clients"] != "default":
            print("\nAdd this to .env and restart the bot:")
            print(f"YTDLP_YOUTUBE_PLAYER_CLIENT={best['clients']}")
        else:
            print("\nyt-dlp's own default already works; remove YTDLP_YOUTUBE_PLAYER_CLIENT from .env")
        if best["cookies"] == "without" and not any(item["cookies"] == "with" for item in working):
            print("Cookies are hurting here: unset YTDLP_YOUTUBE_COOKIES_FILE / MEDIA_FIREFOX_PROFILE for YouTube.")
        return 0

    print("no combination returned playable formats")
    markers = {marker for item in results for marker in item["markers"]}
    if "api_403" in markers:
        print(
            "every client is refused by the player API (HTTP 403). This is normally an IP\n"
            "reputation problem, not a cookie problem. Options, in order:\n"
            "  1. try another egress IP, e.g. the VPN namespace: --netns ph-proton\n"
            "     (or a proxy: --proxy socks5://127.0.0.1:PORT)\n"
            "  2. update yt-dlp to the nightly build: venv/bin/pip install -U --pre yt-dlp[default]\n"
            "  3. install a PO Token provider (bgutil-ytdlp-pot-provider) and test the web client:\n"
            "     --clients web   # needs a working provider, otherwise it also fails"
        )
    elif "cookies_invalid" in markers:
        print(
            "yt-dlp says the account cookies are no longer valid (YouTube rotated them).\n"
            "Re-export them the way the yt-dlp wiki recommends, so they are never rotated:\n"
            "  1. open a private/incognito window and sign in to YouTube\n"
            "  2. in that same tab go to https://www.youtube.com/robots.txt\n"
            "  3. export only youtube.com cookies with a cookies.txt extension, then CLOSE\n"
            "     the private window (never open that session in a browser again)\n"
            "  4. keep a single cookie source: either the exported file or the browser profile"
        )
    elif "bot_check" in markers:
        if any(item["cookies"] == "with" for item in results):
            print(
                "YouTube asks for a signed-in session even with cookies. Either this egress IP\n"
                "is refused (VPN/proxy exits are often worse than the host IP) or the cookie\n"
                "session is stale: open youtube.com in that browser profile, sign in again and\n"
                "re-run. Without cookies this check is expected."
            )
        else:
            print("YouTube is asking for a signed-in session; refresh cookies/youtube.txt from a logged-in browser.")
    else:
        print("check the error column above; try --impersonate chrome and a different egress IP.")
    if "bgutil" in str(diagnostics.get("pot", "")) and not any(
        "pot_used" in item["markers"] for item in results
    ):
        print(
            "\nA provider is registered but no PO Token was requested: with a LOGIN_REQUIRED\n"
            "player response YouTube wants a session, not a token. The combination that is\n"
            "worth testing is cookies + token + web client:\n"
            "  .env: YTDLP_YOUTUBE_COOKIES_FILE=...  YTDLP_YOUTUBE_PLAYER_CLIENT=web\n"
            "  then: --cookie-modes with --clients web"
        )
    if "bgutil" not in str(diagnostics.get("pot", "")):
        print(
            "\nNo PO Token provider registered. On a flagged IP that is usually what blocks the\n"
            "unauthenticated clients: scripts/setup_youtube_pot.sh (docker or node backend)\n"
            "installs one, then re-run this sweep with --cookie-modes without --clients mweb"
        )
    return 1


def _maybe_reexec_in_netns(args: argparse.Namespace) -> None:
    if not args.netns or os.getenv("YOUTUBE_DIAG_NETNS") == args.netns:
        return
    if shutil.which("ip") is None:
        sys.exit("`ip` not found; cannot enter a network namespace")
    env = dict(os.environ, YOUTUBE_DIAG_NETNS=args.netns)
    os.execvpe(
        "ip",
        ["ip", "netns", "exec", args.netns, sys.executable, *sys.argv],
        env,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("urls", nargs="+", help="YouTube URLs to probe (watch/shorts/youtu.be)")
    parser.add_argument("--cookies", help="Netscape cookies.txt to test (default: env or cookies/youtube.txt)")
    parser.add_argument("--cookies-from-browser", help='e.g. "firefox:/home/firefoxbot/.config/.../p2u2gipq.default-release"')
    parser.add_argument("--cookie-modes", default="with,without", help="cookie modes to compare (default: with,without)")
    parser.add_argument("--clients", action="append", help='limit clients, e.g. --clients "tv_samsung,visionos" (repeatable)')
    parser.add_argument("--impersonate", help='passed to yt-dlp, e.g. "chrome"')
    parser.add_argument("--proxy", help='passed to yt-dlp, e.g. "socks5://127.0.0.1:9050"')
    parser.add_argument("--netns", help="run inside this network namespace (e.g. ph-proton)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="seconds per attempt (default 60)")
    return parser


def _check_impersonate(args: argparse.Namespace) -> None:
    """`--impersonate` needs curl_cffi support; warn instead of failing every probe."""
    if not args.impersonate:
        return
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True, "impersonate": args.impersonate}):
            pass
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises AssertionError without a message
        print(f"ignoring --impersonate {args.impersonate}: not supported here ({type(exc).__name__})")
        args.impersonate = None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_env()
    _maybe_reexec_in_netns(args)
    _check_impersonate(args)
    print(f"yt-dlp {yt_dlp.version.__version__} | python {sys.version.split()[0]} | netns {args.netns or '-'}")
    print(
        "bot .env: "
        f"player_client={os.getenv('YTDLP_YOUTUBE_PLAYER_CLIENT') or '-'} | "
        f"cookies_file={os.getenv('YTDLP_YOUTUBE_COOKIES_FILE') or '-'} | "
        f"cookies_from_browser={os.getenv('YTDLP_YOUTUBE_COOKIES_FROM_BROWSER') or '-'} | "
        f"pot_base_url={os.getenv('YTDLP_YOUTUBE_POT_BASE_URL') or '-'} | "
        f"extractor_args={os.getenv('YTDLP_YOUTUBE_EXTRACTOR_ARGS') or '-'} | "
        f"remote_components={os.getenv('YTDLP_YOUTUBE_REMOTE_COMPONENTS') or '-'}"
    )
    print(f"{'cookies':>7} | {'player_client':<20} | {'result':<68} | time")
    print("-" * 116)
    results, diagnostics = _run_matrix(args.urls, args)
    diagnostics["provider"] = _probe_pot_provider()
    return _recommend(results, diagnostics)


if __name__ == "__main__":
    raise SystemExit(main())
