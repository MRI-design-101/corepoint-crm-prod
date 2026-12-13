#!/usr/bin/env bash
set -euo pipefail

pkill -9 -f "x11vnc.*5900|websockify.*6080" 2>/dev/null || true
sleep 0.5

XAUTH=$(ps -ef | awk '/Xorg/ {for(i=1;i<=NF;i++) if($i=="-auth") print $(i+1); exit}')
[ -n "${XAUTH:-}" ] && [ -f "$XAUTH" ] && export XAUTHORITY="$XAUTH"

x11vnc -display :0 -localhost -forever -shared -rfbport 5900 \
  -noxdamage -noxfixes -wait 50 -defer 50 -no6 -nopw -quiet &
VNC_PID=$!

trap 'kill -TERM "$VNC_PID" 2>/dev/null || true' EXIT INT TERM
exec /usr/bin/websockify 0.0.0.0:6080 127.0.0.1:5900
