#!/usr/bin/env bash
FLAG="/var/lib/iu-os/MAINTENANCE_LOCK"
STATE_URL="https://cps-cws.intellisored.com/api/v1/maintenance_state"

mkdir -p /var/lib/iu-os
TICK=0

while true; do
  if [ $((TICK % 3)) -eq 0 ]; then
    /usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true
  fi
  TICK=$((TICK + 1))

  RESP=$(curl -fsS --max-time 4 "$STATE_URL" 2>/dev/null || echo "")
  if echo "$RESP" | grep -q '"locked": *true'; then
    if [ ! -f "$FLAG" ]; then
      touch "$FLAG"
      pkill -9 -f sanctuary_screensaver 2>/dev/null || true
      pkill -9 -f chromium 2>/dev/null || true
    elif ! pgrep -af "chromium.*maintenance\.html" >/dev/null 2>&1; then
      # Only restart if normal Chromium is running instead of maintenance.html
      if pgrep -x chromium >/dev/null 2>&1; then
        pkill -9 -f chromium 2>/dev/null || true
      fi
    fi
  elif echo "$RESP" | grep -q '"locked": *false'; then
    if [ -f "$FLAG" ]; then
      rm -f "$FLAG"
      pkill -9 -f chromium 2>/dev/null || true
    fi
  fi
  sleep 5
done
