#!/usr/bin/env bash
# Install a PO Token provider (bgutil) + the yt-dlp plugin, and keep it running.
#
# Why: on a flagged IP (datacenter, VPN exit) YouTube answers the player API with
# HTTP 403 / "Sign in to confirm you're not a bot" unless the request carries a
# session or a PO Token. Signed-in sessions get terminated while a bot reuses them,
# so a token provider removes the whole cookie/rotation problem.
#
# Backends:
#   docker  prebuilt image brainicism/bgutil-ytdlp-pot-provider (no build, needs Docker)
#   node    clone + build the provider locally (needs Node >= 22; canvas needs build deps)
#   deno    same, built with Deno (needs Deno >= 2)
#   auto    docker if available, otherwise node, otherwise deno
#
# Usage:
#   scripts/setup_youtube_pot.sh                    # auto backend, systemd unit
#   scripts/setup_youtube_pot.sh --backend docker   # simplest path
#   scripts/setup_youtube_pot.sh --no-service       # build only, do not touch systemd
#   scripts/setup_youtube_pot.sh --port 4416 --dir /opt/bgutil-ytdlp-pot-provider
#   scripts/setup_youtube_pot.sh --remove           # stop and delete everything
set -euo pipefail

POT_VERSION="${POT_VERSION:-2.0.2}"
POT_DIR="${POT_DIR:-/opt/bgutil-ytdlp-pot-provider}"
POT_PORT="${POT_PORT:-4416}"
POT_BACKEND="${POT_BACKEND:-auto}"
CONTAINER_NAME="${CONTAINER_NAME:-bgutil-provider}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_PY="${VENV_PY:-$REPO_ROOT/venv/bin/python}"
SERVICE_NAME="bgutil-pot-provider"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
INSTALL_SERVICE=1
REMOVE=0
BACKEND=""

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[aviso]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dir) POT_DIR="$2"; shift 2 ;;
        --port) POT_PORT="$2"; shift 2 ;;
        --version) POT_VERSION="$2"; shift 2 ;;
        --backend) POT_BACKEND="$2"; shift 2 ;;
        --no-service) INSTALL_SERVICE=0; shift ;;
        --remove) REMOVE=1; shift ;;
        -h|--help) usage ;;
        *) die "opção desconhecida: $1 (use --help)" ;;
    esac
done

ping_provider() {
    "$VENV_PY" - "$POT_PORT" <<'PY' 2>/dev/null
import sys, urllib.request
port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/ping", timeout=3) as response:
        print(response.read().decode().strip() or "ok")
except Exception as exc:
    print(f"unreachable: {type(exc).__name__}")
    sys.exit(1)
PY
}

have() { command -v "$1" >/dev/null 2>&1; }

remove_everything() {
    info "removendo provider, plugin e serviço"
    if have docker && docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
        docker rm -f "$CONTAINER_NAME" >/dev/null && info "container $CONTAINER_NAME removido"
    fi
    if [[ -f "$SERVICE_FILE" ]]; then
        systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
        rm -f "$SERVICE_FILE"
        systemctl daemon-reload 2>/dev/null || true
    fi
    if [[ -x "$VENV_PY" ]]; then
        "$VENV_PY" -m pip uninstall -y bgutil-ytdlp-pot-provider >/dev/null 2>&1 || true
    fi
    rm -rf "$POT_DIR"
    cat <<'EOF'
pronto. No .env do bot, remova as linhas de PO Token e volte para cookies:

  #YTDLP_YOUTUBE_PLAYER_CLIENT=mweb
  #YTDLP_YOUTUBE_POT_BASE_URL=
EOF
}

[[ "$REMOVE" -eq 1 ]] && { remove_everything; exit 0; }
[[ -x "$VENV_PY" ]] || die "python do venv não encontrado em $VENV_PY (use VENV_PY=/caminho/venv/bin/python)"

case "$POT_BACKEND" in
    docker) BACKEND="docker" ;;
    node)
        have node || die "node não encontrado"
        BACKEND="node" ;;
    deno)
        have deno || die "deno não encontrado"
        BACKEND="deno" ;;
    auto)
        if have docker && docker info >/dev/null 2>&1; then
            BACKEND="docker"
        elif have node && [[ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ]]; then
            BACKEND="node"
        elif have deno; then
            BACKEND="deno"
        else
            die "precisa de Docker, Node >= 22 ou Deno >= 2 para gerar os tokens"
        fi ;;
    *) die "backend inválido: $POT_BACKEND (use docker|node|deno|auto)" ;;
esac
info "backend: $BACKEND"

# --- provider -----------------------------------------------------------------
SERVER_CMD=()
if [[ "$BACKEND" == "docker" ]]; then
    IMAGE="brainicism/bgutil-ytdlp-pot-provider:${POT_VERSION}"
    info "baixando imagem $IMAGE"
    docker pull -q "$IMAGE" >/dev/null
    if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
        info "recriando container $CONTAINER_NAME"
        docker rm -f "$CONTAINER_NAME" >/dev/null
    fi
    info "subindo container (loopback 127.0.0.1:${POT_PORT})"
    docker run -d --name "$CONTAINER_NAME" --init --restart unless-stopped \
        -p "127.0.0.1:${POT_PORT}:4416" "$IMAGE" >/dev/null
else
    have git || die "git é necessário para clonar o provider"
    if [[ -d "$POT_DIR/.git" ]]; then
        info "atualizando provider em $POT_DIR (versão $POT_VERSION)"
        git -C "$POT_DIR" fetch --tags --force --quiet
        git -C "$POT_DIR" checkout --quiet "$POT_VERSION" 2>/dev/null \
            || git -C "$POT_DIR" checkout --quiet "tags/$POT_VERSION"
    else
        info "clonando provider $POT_VERSION em $POT_DIR"
        mkdir -p "$(dirname "$POT_DIR")"
        git clone --quiet --single-branch --branch "$POT_VERSION" \
            https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git "$POT_DIR"
    fi

    SERVER_DIR="$POT_DIR/server"
    [[ -d "$SERVER_DIR" ]] || die "diretório do servidor não encontrado: $SERVER_DIR"

    if [[ "$BACKEND" == "node" ]]; then
        info "instalando dependências (npm ci)"
        if ! (cd "$SERVER_DIR" && npm ci --include=dev --silent >/dev/null 2>&1); then
            warn "npm ci falhou — normalmente é o módulo nativo 'canvas' precisando compilar"
            cat <<'EOF'
  Instale as dependências de compilação e rode de novo:
    apt-get install -y build-essential python3 pkg-config libcairo2-dev \
      libpango1.0-dev libjpeg-dev libgif-dev librsvg2-dev
  Ou use a imagem pronta:  scripts/setup_youtube_pot.sh --backend docker
EOF
            info "tentando sem scripts nativos (tokens podem falhar se canvas for exigido)"
            (cd "$SERVER_DIR" && npm ci --ignore-scripts --include=dev --silent >/dev/null)
        fi
        info "compilando (npx tsc)"
        (cd "$SERVER_DIR" && npx tsc)
        SERVER_CMD=("$(command -v node)" "$SERVER_DIR/build/main.js" --port "$POT_PORT")
    else
        info "baixando dependências com deno"
        (cd "$SERVER_DIR" && deno install --allow-scripts=npm:canvas --frozen --quiet)
        SERVER_CMD=("$(command -v deno)" run --allow-env --allow-net --allow-ffi --allow-read \
            "$SERVER_DIR/src/main.ts" --port "$POT_PORT")
    fi
fi

# --- plugin -------------------------------------------------------------------
info "instalando o plugin $POT_VERSION no venv do bot"
"$VENV_PY" -m pip install --quiet --upgrade "bgutil-ytdlp-pot-provider==${POT_VERSION}"

# --- service ------------------------------------------------------------------
if [[ "$BACKEND" == "docker" ]]; then
    : # o container já tem --restart unless-stopped
elif [[ "$INSTALL_SERVICE" -eq 1 ]]; then
    if [[ "$(id -u)" -ne 0 ]]; then
        warn "sem root: pulando o serviço systemd (rode como root para instalá-lo)"
    else
        info "escrevendo $SERVICE_FILE"
        cat > "$SERVICE_FILE" <<UNIT
[Unit]
Description=bgutil PO Token provider for yt-dlp
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$(dirname "${SERVER_CMD[1]}")
ExecStart=${SERVER_CMD[*]}
Restart=always
RestartSec=5
# Sem autenticação: mantenha o serviço apenas no loopback.
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
        systemctl daemon-reload
        systemctl enable --now "$SERVICE_NAME"
    fi
elif [[ -n "${SERVER_CMD[*]:-}" ]]; then
    info "rodando o provider em primeiro plano (Ctrl+C para sair)"
    "${SERVER_CMD[@]}"
fi

# --- health check -------------------------------------------------------------
info "verificando http://127.0.0.1:$POT_PORT/ping"
for attempt in $(seq 1 15); do
    if ping_provider; then
        info "provider respondendo ✅"
        break
    fi
    if [[ "$attempt" -eq 15 ]]; then
        warn "o provider não respondeu. Veja os logs:"
        if [[ "$BACKEND" == "docker" ]]; then
            printf '  docker logs --tail 50 %s\n' "$CONTAINER_NAME"
        else
            printf '  %s\n' "${SERVER_CMD[*]}"
        fi
        exit 1
    fi
    sleep 2
done

BASE_URL="http://127.0.0.1:${POT_PORT}"
cat <<EOF

Próximos passos (provider no ar em ${BASE_URL}):

  1. .env do bot — sem cookies, com o cliente que usa PO Token:
       #YTDLP_YOUTUBE_COOKIES_FILE=
       YTDLP_YOUTUBE_COOKIES_FROM_BROWSER=
       YOUTUBE_FIREFOX_PROFILE=
       YTDLP_YOUTUBE_PLAYER_CLIENT=mweb
EOF
if [[ "$POT_PORT" != "4416" ]]; then
    cat <<EOF
       YTDLP_YOUTUBE_POT_BASE_URL=${BASE_URL}      # porta não padrão
EOF
fi
cat <<EOF

  2. valide antes de reiniciar o bot:
       venv/bin/python scripts/diagnose_youtube_ytdlp.py \\
         --cookie-modes without --clients mweb --clients web --clients default <url>

     A seção environment precisa mostrar "pot: bgutil:http-${POT_VERSION} (external)".
     Se a coluna de resultado trouxer "sabr", aquele cliente só ofereceu SABR
     (o yt-dlp estável não baixa) — teste outro cliente.

  3. reinicie o bot e mande um link no Telegram.

Para reverter: scripts/setup_youtube_pot.sh --remove
EOF
