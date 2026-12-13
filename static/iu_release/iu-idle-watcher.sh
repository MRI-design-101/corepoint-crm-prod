#!/usr/bin/env bash
IDLE_LIMIT=300000
SS_PID=""
VID="/opt/iu-os/assets/clearpointway_silent.mp4"
[ ! -f "$VID" ] && VID="/usr/local/share/iu-os/clearpointway_silent.mp4"
EMB="/opt/iu-os/assets/iu_legendary_emblem.png"
[ ! -f "$EMB" ] && EMB="/usr/local/share/iu-os/iu_legendary_emblem.png"

while true; do
  if [ -f /var/lib/iu-os/MAINTENANCE_LOCK ]; then sleep 4; continue; fi
  IDLE=$(xprintidle 2>/dev/null || echo 0)
  if [ "$IDLE" -gt "$IDLE_LIMIT" ]; then
    if [ -z "$SS_PID" ] || ! kill -0 "$SS_PID" 2>/dev/null; then
      if command -v mpv >/dev/null 2>&1 && [ -f "$VID" ]; then
        if [ -f "$EMB" ]; then
          mpv --fs --ontop --no-audio --loop=inf --hwdec=auto --no-osc --no-osd-bar \
              --external-file="$EMB" \
              --lavfi-complex="[vid2]scale=-1:64[emb];[vid1][emb]overlay=(W-w)/2:H-h-28[vo]" \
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
