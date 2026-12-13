#!/usr/bin/env bash
if [ -f /opt/iu-os/assets/iu_legendary_emblem.png ]; then
  echo "/opt/iu-os/assets/iu_legendary_emblem.png"
else
  echo "/usr/local/share/iu-os/iu_legendary_emblem.png"
fi
date "+%a %d %b  %H:%M"
