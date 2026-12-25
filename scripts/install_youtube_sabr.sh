#!/usr/bin/env bash
#
# Install a yt-dlp build that can download YouTube's SABR-only streams.
#
# Symptom this fixes: the cookie jar holds a live session (LOGIN_INFO + SAPISID),
# `scripts/export_youtube_cookies.py` prints `validation: ok`, the PO Token provider
# answers /ping, and yet `yt-dlp -F` lists nothing but `sb0..sb3 mhtml` storyboards (or
# only the progressive `18`) for every client. YouTube answered with a SABR-only player
# response and the released yt-dlp has no SABR downloader.
#
# The downloader lives in the still-open PR https://github.com/yt-dlp/yt-dlp/pull/13515
# and is published as the `sabr` tag of https://github.com/bashonly/yt-dlp.
#
# Usage:
#   scripts/install_youtube_sabr.sh                 # throwaway venv in /opt/yt-sabr
#   scripts/install_youtube_sabr.sh --bot           # the bot venv (./venv next to this repo)
#   scripts/install_youtube_sabr.sh --venv /opt/x   # elsewhere
#   scripts/install_youtube_sabr.sh --bot --remove  # back to the released build
#   scripts/install_youtube_sabr.sh --bot --check   # is the installed build current?
#
# The bot calls yt-dlp as a library, so `--bot` is what makes the bot itself download
# SABR formats. `web` is the only client that works here; keep the extractor args below.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${SABR_VENV:-/opt/yt-sabr}"
TAG="${SABR_TAG:-sabr}"
POT_VERSION="${SABR_POT_VERSION:-2.0.2}"
TARBALL_URL="https://github.com/bashonly/yt-dlp/releases/download/${TAG}/yt-dlp.tar.gz"
GIT_URL="git+https://github.com/coletdjnz/yt-dlp-dev@feat/youtube/sabr"
WITH_POT_PLUGIN=1
REMOVE=0
CHECK=0

log() { printf '%s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    # Print the header comment block, stopping at the first line of code.
    awk 'NR > 2 && /^#/ { sub(/^# ?/, ""); print; next } NR > 2 { exit }' "${BASH_SOURCE[0]}"
    exit "${1:-0}"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --venv) VENV="${2:?--venv needs a path}"; shift 2 ;;
        --bot) VENV="$REPO_ROOT/venv"; shift ;;
        --tag) TAG="${2:?--tag needs a value}"; shift 2; TARBALL_URL="https://github.com/bashonly/yt-dlp/releases/download/${TAG}/yt-dlp.tar.gz" ;;
        --no-pot-plugin) WITH_POT_PLUGIN=0; shift ;;
        --remove) REMOVE=1; shift ;;
        --check) CHECK=1; shift ;;
        -h|--help) usage 0 ;;
        *) die "unknown argument: $1 (try --help)" ;;
    esac
done

PY="$VENV/bin/python"
PIP=("$PY" -m pip)
command -v "$PY" >/dev/null 2>&1 || die "$PY not found; create the venv first or pass --venv"

if [ "$CHECK" -eq 1 ]; then
    # The `sabr` tag is a rolling pre-release: CI republishes it, so "update" means
    # "install it again". Compare what is installed with what is published.
    "$PY" - "$VENV" "$TAG" <<'CHECKPY'
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

venv, tag = Path(sys.argv[1]), sys.argv[2]
installed = subprocess.run(
    [str(venv / "bin" / "yt-dlp"), "--version"], capture_output=True, text=True, check=False
).stdout.strip() or "not installed"
has_sabr = subprocess.run(
    [str(venv / "bin" / "python"), "-c", "import yt_dlp.downloader.sabr"],
    capture_output=True,
    check=False,
).returncode == 0
print("venv      :", venv)
print("installed :", installed + (" (SABR)" if has_sabr else " (NO SABR downloader)"))
try:
    with urllib.request.urlopen(
        f"https://api.github.com/repos/bashonly/yt-dlp/releases/tags/{tag}", timeout=20
    ) as response:
        release = json.load(response)
except Exception as exc:
    print("upstream  : could not check (" + type(exc).__name__ + ")")
    sys.exit(0)
name = release.get("name") or release.get("tag_name") or ""
published = (release.get("published_at") or "")[:19].replace("T", " ")
print("upstream  :", name, "(published " + published + ")")
build = name.split()[-1] if name.split() else ""
# A release build stamps `YYYY.MM.DD.HHMMSS`; the PR-branch fallback only reports its
# base release (three parts), so it cannot be compared with the tag by string.
from_branch = len(installed.split(".")) < 4
if not has_sabr:
    print("action    : the SABR downloader is missing -> install it again (no --check)")
elif build and build in installed:
    print("action    : up to date")
elif from_branch:
    print("action    : installed from the PR branch (no build stamp) -> verify with a real -F test")
else:
    print("action    : newer build available -> run this script again without --check")
CHECKPY
    exit 0
fi

if [ "$REMOVE" -eq 1 ]; then
    log "== removing the SABR build from $VENV"
    "${PIP[@]}" uninstall -y -q yt-dlp >/dev/null
    "${PIP[@]}" install -q --force-reinstall "yt-dlp[default]"
    log "   installed: $("$VENV/bin/yt-dlp" --version)"
    log "== done. Remove these lines from .env if you added them:"
    log "   YTDLP_YOUTUBE_EXTRACTOR_ARGS=formats=duplicate;player-client=web"
    log "   YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github"
    exit 0
fi

log "== venv: $VENV"
"${PIP[@]}" install -q --upgrade pip >/dev/null 2>&1 || true

# protobug is only pulled in by the `default` extra, so installing the source tarball
# alone leaves it out and yt-dlp skips every SABR format ("protobug is not installed").
log "== installing protobug (required to parse SABR responses)"
"${PIP[@]}" install -q --upgrade protobug==1.0.0 || die "could not install protobug"

# `yt-dlp[default] @ url` matters: the project puts every runtime dependency
# (requests, urllib3, certifi, protobug, websockets...) in the `default` extra, so a
# plain URL install -- and an install with --no-deps -- leaves a venv that cannot fetch
# anything.
log "== installing yt-dlp@${TAG}"
GIT_FALLBACK=0
if ! "${PIP[@]}" install -q --force-reinstall "yt-dlp[default] @ ${TARBALL_URL}"; then
    log "   tarball download failed; falling back to the PR branch (needs git)"
    GIT_FALLBACK=1
    "${PIP[@]}" install -q --force-reinstall "yt-dlp[default] @ ${GIT_URL}" \
        || die "could not install the SABR build from either source"
fi

if [ "$WITH_POT_PLUGIN" -eq 1 ]; then
    log "== installing the PO Token plugin (the web client needs a GVS token)"
    "${PIP[@]}" install -q --upgrade "bgutil-ytdlp-pot-provider==${POT_VERSION}" \
        || log "   warning: could not install bgutil-ytdlp-pot-provider==${POT_VERSION}"
fi

"$PY" - <<'PY' || die "this build has no SABR downloader"
import sys
from yt_dlp.downloader import sabr  # noqa: F401
sys.exit(0)
PY

log "== installed: $("$VENV/bin/yt-dlp" --version) (SABR downloader present)"
if [ "$GIT_FALLBACK" -eq 1 ]; then
    log "   note: installed from the PR branch, so --version reports the base release number"
fi
"$PY" -c 'import requests, urllib3, certifi' \
    || die "the install is missing runtime dependencies; re-run without --no-deps"

cat >&2 <<EOF

Add these lines to .env (or keep them if they are already there):

  YTDLP_YOUTUBE_PLAYER_CLIENT=web
  YTDLP_YOUTUBE_PLAYER_CLIENT_FALLBACKS=
  YTDLP_YOUTUBE_EXTRACTOR_ARGS=formats=duplicate;player-client=web
  YTDLP_YOUTUBE_REMOTE_COMPONENTS=ejs:github

\`formats=duplicate\` keeps the ordinary formats next to the SABR ones, so the bot still
works on a video that does not need SABR; \`ejs:github\` fetches the JavaScript challenge
solver, without it yt-dlp warns "n challenge solving failed" and drops every format.

Test it:

  "$VENV/bin/yt-dlp" --remote-components ejs:github \\
    --cookies "$REPO_ROOT/cookies/youtube.txt" \\
    --extractor-args "youtube:formats=duplicate;player-client=web" -F "<url>"

Rows with \`sabr\` in the PROTO column are the ones the released yt-dlp cannot download.
Revert at any time with: $0 --venv "$VENV" --remove
EOF
