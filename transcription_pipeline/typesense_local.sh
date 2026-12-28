#!/bin/sh
# Manage a local Typesense server for LectureSearch development.
#
# Usage:
#   ./typesense_local.sh install   # download the Typesense server binary
#   ./typesense_local.sh start     # install if needed and start in background
#   ./typesense_local.sh stop      # stop the server
#   ./typesense_local.sh status    # show health / pid status
#   ./typesense_local.sh reset     # stop and delete local search data
#
# Environment overrides:
#   TYPESENSE_VERSION  (default: 30.2)
#   TYPESENSE_HOST     (default: 127.0.0.1)
#   TYPESENSE_PORT     (default: 8108)
#   TYPESENSE_API_KEY  (optional; if unset, a random local key is generated on
#                       first start and stored in .typesense/api-key, gitignored)
set -eu

VERSION="${TYPESENSE_VERSION:-30.2}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TYPESENSE_DIR="$SCRIPT_DIR/.typesense"
BIN="$TYPESENSE_DIR/bin/typesense-server"
DATA_DIR="$TYPESENSE_DIR/data"
LOG_DIR="$TYPESENSE_DIR/log"
PID_FILE="$TYPESENSE_DIR/typesense.pid"
KEY_FILE="$TYPESENSE_DIR/api-key"
HOST="${TYPESENSE_HOST:-127.0.0.1}"
PORT="${TYPESENSE_PORT:-8108}"

resolve_api_key() {
  if [ -n "${TYPESENSE_API_KEY:-}" ]; then
    printf '%s' "$TYPESENSE_API_KEY"
    return 0
  fi
  if [ -s "$KEY_FILE" ]; then
    cat "$KEY_FILE"
    return 0
  fi
  mkdir -p "$TYPESENSE_DIR"
  if command -v openssl >/dev/null 2>&1; then
    (umask 077; openssl rand -hex 24 >"$KEY_FILE")
  else
    (umask 077; python3 -c 'import secrets; print(secrets.token_hex(24))' >"$KEY_FILE")
  fi
  cat "$KEY_FILE"
}

detect_archive() {
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$os" in
    Darwin)
      case "$arch" in
        arm64) echo "typesense-server-${VERSION}-darwin-arm64.tar.gz" ;;
        x86_64) echo "typesense-server-${VERSION}-darwin-amd64.tar.gz" ;;
        *) echo "Unsupported macOS architecture: $arch" >&2; exit 1 ;;
      esac
      ;;
    Linux)
      case "$arch" in
        x86_64|amd64) echo "typesense-server-${VERSION}-linux-amd64.tar.gz" ;;
        aarch64|arm64) echo "typesense-server-${VERSION}-linux-arm64.tar.gz" ;;
        *) echo "Unsupported Linux architecture: $arch" >&2; exit 1 ;;
      esac
      ;;
    *)
      echo "Unsupported OS: $os" >&2
      exit 1
      ;;
  esac
}

install_server() {
  mkdir -p "$TYPESENSE_DIR/bin" "$DATA_DIR" "$LOG_DIR"
  if [ -x "$BIN" ]; then
    echo "Typesense server already installed at $BIN"
    return 0
  fi
  archive="$(detect_archive)"
  url="https://dl.typesense.org/releases/${VERSION}/${archive}"
  tmp="$(mktemp -d)"
  echo "Downloading Typesense ${VERSION} from $url ..."
  curl -fsSL -o "$tmp/$archive" "$url"
  tar -xzf "$tmp/$archive" -C "$tmp"
  mv "$tmp/typesense-server" "$BIN"
  chmod +x "$BIN"
  rm -rf "$tmp"
  echo "Installed Typesense ${VERSION} at $BIN"
}

is_running() {
  if [ -f "$PID_FILE" ]; then
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

health_ok() {
  curl -fsS -m 1 "http://${HOST}:${PORT}/health" 2>/dev/null | grep -q '"ok":true'
}

start_server() {
  install_server
  mkdir -p "$DATA_DIR" "$LOG_DIR"
  api_key="$(resolve_api_key)"
  if is_running && health_ok; then
    echo "Typesense is already running at http://${HOST}:${PORT} (pid $(cat "$PID_FILE"))"
    return 0
  fi
  nohup "$BIN" \
    --data-dir="$DATA_DIR" \
    --api-key="$api_key" \
    --api-port="$PORT" \
    --api-address="$HOST" \
    --log-dir="$LOG_DIR" \
    >>"$LOG_DIR/server.out" 2>&1 &
  echo $! >"$PID_FILE"

  i=0
  while [ "$i" -lt 80 ]; do
    if health_ok; then
      echo "Typesense is running at http://${HOST}:${PORT} (pid $(cat "$PID_FILE"))"
      echo "  data dir: $DATA_DIR"
      if [ -n "${TYPESENSE_API_KEY:-}" ]; then
        echo "  api key:  from TYPESENSE_API_KEY"
      else
        echo "  api key:  stored in $KEY_FILE (gitignored)"
      fi
      return 0
    fi
    i=$((i + 1))
    sleep 0.25
  done

  echo "Typesense failed to become healthy; see $LOG_DIR/server.out" >&2
  tail -n 20 "$LOG_DIR/server.out" >&2 || true
  return 1
}

stop_server() {
  if is_running; then
    pid="$(cat "$PID_FILE")"
    kill "$pid" 2>/dev/null || true
    i=0
    while [ "$i" -lt 40 ] && kill -0 "$pid" 2>/dev/null; do
      i=$((i + 1))
      sleep 0.25
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
    echo "Stopped Typesense (pid $pid)"
  else
    rm -f "$PID_FILE"
    echo "Typesense is not running"
  fi
}

status_server() {
  if is_running && health_ok; then
    echo "Typesense is running at http://${HOST}:${PORT} (pid $(cat "$PID_FILE"))"
  else
    echo "Typesense is not running"
    return 1
  fi
}

case "${1:-start}" in
  install) install_server ;;
  start) start_server ;;
  stop) stop_server ;;
  status) status_server ;;
  reset)
    stop_server
    rm -rf "$DATA_DIR" "$LOG_DIR"
    echo "Removed local Typesense data"
    ;;
  *)
    echo "Usage: $0 {install|start|stop|status|reset}" >&2
    exit 2
    ;;
esac
