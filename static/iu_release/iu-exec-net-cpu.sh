#!/usr/bin/env bash
BRIGHT="/opt/iu-os/assets/iu_net_bright.png"
DIM="/opt/iu-os/assets/iu_net_dim.png"
FALLBACK="/opt/iu-os/assets/iu_legendary_emblem.png"

if [ -f "$BRIGHT" ] && [ -f "$DIM" ]; then
  if [ $(( ( $(date +%s) / 3 ) % 2 )) -eq 0 ]; then
    echo "$BRIGHT"
  else
    echo "$DIM"
  fi
else
  echo "$FALLBACK"
fi

IFACE=$(ip route 2>/dev/null | awk '/^default/ {print $5; exit}')
if [ -z "$IFACE" ] || [ ! -r "/sys/class/net/${IFACE}/statistics/rx_bytes" ]; then
  echo '<span foreground="#ff6b6b" weight="bold">Offline</span>'
  exit 0
fi

RX=$(cat "/sys/class/net/${IFACE}/statistics/rx_bytes" 2>/dev/null || echo 0)
TX=$(cat "/sys/class/net/${IFACE}/statistics/tx_bytes" 2>/dev/null || echo 0)
NOW=$(date +%s)
CUR=$((RX + TX))
STATE="/tmp/iu_net_speed_${IFACE}"

SPEED_STR="0 Kbps"
if [ -f "$STATE" ]; then
  read -r PREV_TS PREV_BYTES < "$STATE" || true
  DT=$((NOW - PREV_TS))
  if [ "$DT" -gt 0 ] && [ "$CUR" -ge "${PREV_BYTES:-0}" ]; then
    BPS=$(( (CUR - PREV_BYTES) * 8 / DT ))
    if [ "$BPS" -ge 1000000 ]; then
      SPEED_STR=$(awk -v b="$BPS" 'BEGIN {printf "%.1f Mbps", b/1000000}')
    else
      SPEED_STR="$((BPS / 1000)) Kbps"
    fi
  fi
fi
echo "${NOW} ${CUR}" > "$STATE"
echo "<span foreground=\"#00ff66\" weight=\"bold\">${SPEED_STR}</span>"
