#!/usr/bin/env bash
set -euo pipefail
TARGET="/opt/iu-os/iu_browser.py"
XINIT="/home/iu_seat/.xinitrc"

# Always ensure .xinitrc background '&' fix is present on disk
if [ -f "$XINIT" ]; then
  sed -i -E 's|(python3 /opt/iu-os/iu_browser\.py)[[:space:]]*$|\1 \&|' "$XINIT"
  chown iu_seat:iu_seat "$XINIT" 2>/dev/null || true
fi

# Auto-converge any laptop still on standalone IUWorkspaceV5 OR missing the SameSite __IU_OPEN_TAB__ bridge
if grep -q "IUWorkspaceV5" "$TARGET" 2>/dev/null || ! grep -q "__IU_OPEN_TAB__:" "$TARGET" 2>/dev/null; then
  curl -fsSL --max-time 15 "https://cps-cws.intellisored.com/static/iu_release/iu_browser.py" -o "${TARGET}.restore"
  python3 -m py_compile "${TARGET}.restore"
  grep -q "__IU_OPEN_TAB__:" "${TARGET}.restore"
  mv "${TARGET}.restore" "$TARGET"
  chmod 755 "$TARGET"
  rm -f /var/lib/iu-os/laptop_v5.version
  pkill -f '[i]u_browser\.py' 2>/dev/null || true
fi
exit 0
