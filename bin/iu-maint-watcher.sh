#!/usr/bin/env bash
FLAG="/var/lib/iu-os/MAINTENANCE_LOCK"
STATE_URL="https://cps-cws.intellisored.com/api/v1/maintenance_state"
LOCAL_URL="http://100.124.218.27:5050/api/v1/maintenance_state"

mkdir -p /var/lib/iu-os
TICK=0

while true; do
  # Re-verify dual-screen layout every ~15s so any port (HDMI/DP/VGA) works seamlessly
  if [ $((TICK % 3)) -eq 0 ]; then
    /usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true
  fi
  TICK=$((TICK + 1))

  RESP=$(curl -fsS --max-time 3 "$STATE_URL" 2>/dev/null || curl -fsS --max-time 3 "$LOCAL_URL" 2>/dev/null || echo "")
  if echo "$RESP" | grep -q '"locked": *true'; then
    if [ ! -f "$FLAG" ]; then
      touch "$FLAG"
      pkill -9 -f sanctuary_screensaver 2>/dev/null || true
      pkill -9 -f chromium 2>/dev/null || true
    elif ! pgrep -af chromium | grep -q "maintenance.html"; then
      pkill -9 -f sanctuary_screensaver 2>/dev/null || true
      pkill -9 -f chromium 2>/dev/null || true
    fi
  elif echo "$RESP" | grep -q '"locked": *false'; then
    if [ -f "$FLAG" ]; then
      rm -f "$FLAG"
      pkill -9 -f chromium 2>/dev/null || true
    fi
  fi
  sleep 5
done
