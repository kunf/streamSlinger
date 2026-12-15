#!/usr/bin/env bash
# StreamSlinger entrypoint: optional yt-dlp self-update, PUID/PGID handling, privilege drop.
set -euo pipefail

PUID="${PUID:-99}"
PGID="${PGID:-100}"
CONFIG_DIR="${CONFIG_DIR:-/config}"

log() { echo "[entrypoint] $*"; }

is_true() {
  case "${1,,}" in 1|true|yes|on) return 0 ;; *) return 1 ;; esac
}

# 1. Keep yt-dlp fresh: site extractors (Twitch etc.) break often. Never fatal.
if is_true "${UPDATE_YTDLP_ON_START:-true}"; then
  if [ "$(id -u)" -eq 0 ] || [ -w "$(python -c 'import sysconfig;print(sysconfig.get_paths()["purelib"])')" ]; then
    log "updating yt-dlp (set UPDATE_YTDLP_ON_START=false to skip)..."
    if timeout 90 pip install -q -U --timeout 10 --retries 1 --root-user-action=ignore --disable-pip-version-check yt-dlp >/tmp/ytdlp-update.log 2>&1; then
      log "yt-dlp $(python -m yt_dlp --version 2>/dev/null || echo '?')"
    else
      log "yt-dlp update failed (offline?), continuing with bundled version"
    fi
  else
    log "not root and site-packages not writable; skipping yt-dlp update"
  fi
fi

# 2. Prepare dirs and drop privileges (Unraid convention: nobody:users = 99:100).
mkdir -p "$CONFIG_DIR" 2>/dev/null || true

if [ "$(id -u)" -eq 0 ]; then
  HOME_DIR=/tmp/streamslinger-home
  mkdir -p "$HOME_DIR"
  chown "$PUID:$PGID" "$HOME_DIR"
  # Only chown if ownership differs, to avoid slow recursive chown on every start.
  if [ "$(stat -c '%u:%g' "$CONFIG_DIR")" != "$PUID:$PGID" ]; then
    log "chowning $CONFIG_DIR to $PUID:$PGID"
    chown -R "$PUID:$PGID" "$CONFIG_DIR" || log "warning: chown of $CONFIG_DIR failed"
  fi
  if [ "$PUID" -eq 0 ]; then
    log "PUID=0: running as root"
    exec "$@"
  fi
  export HOME="$HOME_DIR"
  log "starting as uid=$PUID gid=$PGID"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all -- "$@"
fi

# Already non-root (e.g. `user:` set in compose): just run.
export HOME="${HOME:-/tmp}"
[ -w "$HOME" ] || export HOME=/tmp
exec "$@"
