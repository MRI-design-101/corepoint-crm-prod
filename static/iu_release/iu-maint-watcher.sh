#!/usr/bin/env bash
FLAG="/var/lib/iu-os/MAINTENANCE_LOCK"
HOST_LOWER=$(hostname | tr '[:upper:]' '[:lower:]')
STATE_URL="https://cps-cws.intellisored.com/api/v1/maintenance_state?host=${HOST_LOWER}"
MAX_FAILS=3
FAIL_COUNT=0

mkdir -p /var/lib/iu-os
TICK=0

while true; do
  if [ $((TICK % 3)) -eq 0 ]; then
    /usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true
  fi
  TICK=$((TICK + 1))

  RESP=$(curl -fsS --max-time 4 "$STATE_URL" 2>/dev/null || echo "")
  if echo "$RESP" | grep -q '"locked": *true'; then
    FAIL_COUNT=0
    if [ ! -f "$FLAG" ]; then
      touch "$FLAG"
      pkill -9 -x mpv 2>/dev/null || true
      pkill -9 -f sanctuary_screensaver 2>/dev/null || true
    fi
  elif echo "$RESP" | grep -q '"locked": *false'; then
    FAIL_COUNT=0
    if [ -f "$FLAG" ]; then
      rm -f "$FLAG"
    fi
  else
    FAIL_COUNT=$((FAIL_COUNT + 1))
    if [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && [ ! -f "$FLAG" ]; then
      touch "$FLAG"
      pkill -9 -x mpv 2>/dev/null || true
      pkill -9 -f sanctuary_screensaver 2>/dev/null || true
    fi
  fi
  sleep 4
done
