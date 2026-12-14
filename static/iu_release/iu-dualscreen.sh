#!/usr/bin/env bash
export DISPLAY=:0
export XAUTHORITY=$(ls /home/*/.Xauthority /run/user/*/gdm/Xauthority /tmp/serverauth.* 2>/dev/null | head -n1)
[ -r "$XAUTHORITY" ] || exit 0

PRIMARY=$(xrandr --current 2>/dev/null | awk '/ connected primary/{print $1; exit}')
if [ -z "$PRIMARY" ]; then
  PRIMARY=$(xrandr --current 2>/dev/null | awk '/ connected/{print $1; exit}')
fi
[ -n "$PRIMARY" ] || exit 0

PREV="$PRIMARY"
for OUT in $(xrandr --current 2>/dev/null | awk '/ connected/{print $1}'); do
  [ "$OUT" = "$PRIMARY" ] && continue
  xrandr --output "$OUT" --auto --right-of "$PREV" 2>/dev/null || true
  PREV="$OUT"
done
