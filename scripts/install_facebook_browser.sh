#!/usr/bin/env bash
# Install only the opt-in browser helper. Does not change .env or restart the bot.
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Execute como root na VPS." >&2
  exit 1
fi
command -v google-chrome >/dev/null || { echo "Google Chrome precisa estar instalado." >&2; exit 1; }
command -v runuser >/dev/null
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
base=/opt/bot-facebook-browser
account=botfbbrowser
if [[ -L "$base" ]]; then
  echo "Diretório do instalador não pode ser um link simbólico." >&2
  exit 1
fi
if [[ -d "$base" ]] && [[ $(stat -c '%u:%a' "$base") != '0:755' ]]; then
  echo "Diretório de instalação existente com permissões inesperadas." >&2
  exit 1
fi
install -d -o root -g root -m 0755 "$base"
if ! getent passwd "$account" >/dev/null; then
  useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$account"
fi
if [[ $(id -u "$account") -eq 0 ]]; then
  echo "A conta do navegador não pode ser root." >&2
  exit 1
fi

python3 -m venv "$base/venv"
"$base/venv/bin/python" -m pip install --disable-pip-version-check 'playwright==1.59.0'
install -o root -g root -m 0644 "$root/facebook_browser_probe.py" "$base/probe.py"

if [[ $# -gt 1 ]]; then
  echo "Uso: bash scripts/install_facebook_browser.sh [URL_DIRETA_DO_POST]" >&2
  exit 1
fi
if [[ $# -eq 1 ]]; then
  if ! (cd / && timeout 45s runuser -u "$account" -- "$base/venv/bin/python" "$base/probe.py" "$1"); then
    echo "O navegador não confirmou o post. O bot e o .env não foram alterados." >&2
    exit 1
  fi
fi
echo "Instalado. Para ativar na versão do bot com suporte: FACEBOOK_ALBUM_BROWSER=1"
echo "Não alterei o .env e não reiniciei o serviço."
