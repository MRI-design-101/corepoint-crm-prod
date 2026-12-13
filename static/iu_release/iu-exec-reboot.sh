#!/usr/bin/env bash
BRIGHT="/opt/iu-os/assets/iu_reboot_bright.png"
DIM="/opt/iu-os/assets/iu_reboot_dim.png"
FALLBACK="/opt/iu-os/assets/iu_legendary_emblem.png"
if [ ! -f "$BRIGHT" ] || [ ! -f "$DIM" ]; then
  echo "$FALLBACK"
  exit 0
fi
if [ $(( ( $(date +%s) / 3 ) % 2 )) -eq 0 ]; then
  echo "$BRIGHT"
else
  echo "$DIM"
fi
