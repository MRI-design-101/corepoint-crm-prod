#!/usr/bin/env bash
export DISPLAY="${DISPLAY:-:0}"
if [ -z "${XAUTHORITY:-}" ] && [ -f "${HOME:-/home/iu_seat}/.Xauthority" ]; then
  export XAUTHORITY="${HOME:-/home/iu_seat}/.Xauthority"
fi

IDLE_LIMIT=300000
SS_PID=""

pick_file() {
  for cand in "$@"; do
    if [ -s "$cand" ]; then
      printf '%s' "$cand"
      return 0
    fi
  done
  return 1
}

while true; do
  if [ -f /var/lib/iu-os/MAINTENANCE_LOCK ]; then sleep 4; continue; fi
  VID="$(pick_file \
    /opt/iu-os/assets/LP_SS_UL.mp4 \
    /usr/local/share/iu-os/LP_SS_UL.mp4 \
    /opt/iu-os/assets/clearpointway_silent.mp4 \
    /usr/local/share/iu-os/clearpointway_silent.mp4 || true)"
  EMB="$(pick_file \
    /opt/iu-os/assets/iu_legendary_emblem.png \
    /usr/local/share/iu-os/iu_legendary_emblem.png || true)"

  IDLE=$(xprintidle 2>/dev/null || echo 0)
  if [ "$IDLE" -gt "$IDLE_LIMIT" ]; then
    if [ -z "$SS_PID" ] || ! kill -0 "$SS_PID" 2>/dev/null; then
      if command -v mpv >/dev/null 2>&1 && [ -n "$VID" ]; then
        if [ -n "$EMB" ]; then
          mpv --fs --ontop --no-audio --loop=inf --hwdec=auto --no-osc --no-osd-bar \
              --external-file="$EMB" \
              --lavfi-complex="[vid2]scale=-1:46[emb];[vid1][emb]overlay=(W-w)/2:H-h-18[vo]" \
              "$VID" >/dev/null 2>&1 &
        else
          mpv --fs --ontop --no-audio --loop=inf --hwdec=auto --no-osc --no-osd-bar \
              "$VID" >/dev/null 2>&1 &
        fi
        SS_PID=$!
      fi
    fi
  else
    if [ -n "$SS_PID" ]; then
      kill -9 "$SS_PID" 2>/dev/null || true
      pkill -9 -x mpv 2>/dev/null || true
      SS_PID=""
    fi
  fi
  sleep 4
done
