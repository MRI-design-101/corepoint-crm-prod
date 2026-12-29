#!/usr/bin/env bash
export DISPLAY="${DISPLAY:-:0}"
if [ -z "${XAUTHORITY:-}" ] && [ -f "${HOME:-/home/iu_seat}/.Xauthority" ]; then
  export XAUTHORITY="${HOME:-/home/iu_seat}/.Xauthority"
fi

# Prevent duplicate watcher instances per user
exec 9>"/tmp/iu-idle-watcher-$(id -u).lock"
flock -n 9 || exit 0

IDLE_LIMIT=300000
POLL_SEC=0.5
INPUT_CONF="/tmp/iu-ss-input-$(id -u).conf"

cat << 'IC_EOF' > "$INPUT_CONF"
MBTN_LEFT quit
MBTN_RIGHT quit
ESC quit
SPACE quit
ENTER quit
q quit
IC_EOF

pick_file() {
  for cand in "$@"; do
    if [ -s "$cand" ]; then
      printf '%s' "$cand"
      return 0
    fi
  done
  return 1
}

stop_saver() {
  if pgrep -f '[m]pv.*IU-Screensaver' >/dev/null 2>&1; then
    pkill -TERM -f '[m]pv.*IU-Screensaver' 2>/dev/null || true
    sleep 0.3
    pkill -KILL -f '[m]pv.*IU-Screensaver' 2>/dev/null || true
  fi
}

trap 'stop_saver' EXIT INT TERM

while true; do
  if [ -f /var/lib/iu-os/MAINTENANCE_LOCK ]; then
    stop_saver
    sleep 2
    continue
  fi

  RAW_IDLE="$(xprintidle 2>/dev/null || echo 0)"
  if [[ "$RAW_IDLE" =~ ^[0-9]+$ ]]; then
    IDLE="$RAW_IDLE"
  else
    IDLE=0
  fi

  if [ "$IDLE" -gt "$IDLE_LIMIT" ]; then
    if ! pgrep -f '[m]pv.*IU-Screensaver' >/dev/null 2>&1; then
      VID="$(pick_file \
        /opt/iu-os/assets/LP_SS_UL.mp4 \
        /usr/local/share/iu-os/LP_SS_UL.mp4 \
        /opt/iu-os/assets/clearpointway_silent.mp4 \
        /usr/local/share/iu-os/clearpointway_silent.mp4 || true)"
      EMB="$(pick_file \
        /opt/iu-os/assets/iu_legendary_emblem.png \
        /usr/local/share/iu-os/iu_legendary_emblem.png || true)"

      if command -v mpv >/dev/null 2>&1 && [ -n "$VID" ]; then
        if [ -n "$EMB" ]; then
          mpv --title=IU-Screensaver --fs --ontop --no-audio --loop=inf --hwdec=auto \
              --no-osc --no-osd-bar --no-input-default-bindings --input-conf="$INPUT_CONF" \
              --really-quiet \
              --external-file="$EMB" \
              --lavfi-complex="[vid2]scale=-1:46[emb];[vid1][emb]overlay=(W-w)/2:H-h-18[vo]" \
              "$VID" >/dev/null 2>&1 &
        else
          mpv --title=IU-Screensaver --fs --ontop --no-audio --loop=inf --hwdec=auto \
              --no-osc --no-osd-bar --no-input-default-bindings --input-conf="$INPUT_CONF" \
              --really-quiet \
              "$VID" >/dev/null 2>&1 &
        fi
      fi
    fi
  else
    stop_saver
  fi

  sleep "$POLL_SEC"
done
