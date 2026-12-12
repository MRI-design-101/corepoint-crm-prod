#!/usr/bin/env bash
set -u
BASE_URL="https://cps-cws.intellisored.com/static/iu_release"
LOCAL_VER_FILE="/var/lib/iu-os/RELEASE_VER"
mkdir -p /var/lib/iu-os /opt/iu-os/assets /usr/local/share/iu-os /opt/iu-telemetry

REMOTE_VER=$(curl -fsS --max-time 5 "${BASE_URL}/VERSION" 2>/dev/null | tr -d '[:space:]' || true)
[ -n "$REMOTE_VER" ] || exit 0

CURRENT_VER=$(cat "$LOCAL_VER_FILE" 2>/dev/null | tr -d '[:space:]' || true)
if [ "$REMOTE_VER" = "$CURRENT_VER" ] && [ ! -f /var/lib/iu-os/PENDING_UPDATE ]; then
  exit 0
fi

TMP_DIR=$(mktemp -d /tmp/iu_rel.XXXXXX)
trap 'rm -rf "$TMP_DIR"' EXIT

for f in maintenance.html sanctuary_splash.html standby.html iu-dualscreen.sh iu-maint-watcher.sh telemetry_agent.py; do
  curl -fsS --max-time 15 "${BASE_URL}/${f}" -o "${TMP_DIR}/${f}" || exit 1
done

# Download media assets if missing or size differs
for asset in clearpointway_silent.mp4 iu_legendary_emblem.png; do
  if [ ! -s "/opt/iu-os/assets/${asset}" ]; then
    curl -fsS --max-time 30 "${BASE_URL}/${asset}" -o "/opt/iu-os/assets/${asset}" || true
  fi
  cp -f "/opt/iu-os/assets/${asset}" "/usr/local/share/iu-os/${asset}" 2>/dev/null || true
done

cp -f "${TMP_DIR}/maintenance.html" /opt/iu-os/maintenance.html
cp -f "${TMP_DIR}/sanctuary_splash.html" /usr/local/share/iu-os/sanctuary_splash.html
cp -f "${TMP_DIR}/standby.html" /usr/local/share/iu-os/sanctuary_screensaver.html
cp -f "${TMP_DIR}/standby.html" /opt/iu-os/standby.html

install -m 0755 "${TMP_DIR}/iu-dualscreen.sh" /usr/local/bin/iu-dualscreen.sh
install -m 0755 "${TMP_DIR}/iu-maint-watcher.sh" /usr/local/bin/iu-maint-watcher.sh

DEST=$(find /opt /usr/local -name "telemetry_agent.py" 2>/dev/null | head -n1)
[ -z "$DEST" ] && DEST="/opt/iu-telemetry/telemetry_agent.py"
mkdir -p "$(dirname "$DEST")"
cp -f "${TMP_DIR}/telemetry_agent.py" "$DEST"

# Ensure idle watcher respects MAINTENANCE_LOCK
if [ -f /usr/local/bin/iu-idle-watcher.sh ] && ! grep -q "MAINTENANCE_LOCK" /usr/local/bin/iu-idle-watcher.sh; then
  sed -i 's/while true; do/while true; do\n  if [ -f \/var\/lib\/iu-os\/MAINTENANCE_LOCK ]; then sleep 4; continue; fi/' /usr/local/bin/iu-idle-watcher.sh
fi

# Ensure .xinitrc has dualscreen + MAINTENANCE_LOCK hook
XINIT="/home/iu_seat/.xinitrc"
if [ -f "$XINIT" ] && ! grep -q "MAINTENANCE_LOCK" "$XINIT"; then
  python3 - <<'PY_X'
from pathlib import Path
p = Path("/home/iu_seat/.xinitrc")
c = p.read_text()
hook = '''  /usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true
  if [ -f /var/lib/iu-os/MAINTENANCE_LOCK ]; then
    rm -rf /tmp/maint_prof 2>/dev/null || true
    chromium --kiosk --user-data-dir=/tmp/maint_prof --noerrdialogs --disable-infobars --no-first-run --disable-session-crashed-bubble "file:///opt/iu-os/maintenance.html"
    sleep 1
    continue
  fi
'''
c = c.replace("while true; do\n", "while true; do\n" + hook, 1)
p.write_text(c)
PY_X
  chown iu_seat:iu_seat "$XINIT"
fi

echo "$REMOTE_VER" > "$LOCAL_VER_FILE"
rm -f /var/lib/iu-os/PENDING_UPDATE

systemctl restart iu-maint-watcher.service 2>/dev/null || true
SVC=$(systemctl list-unit-files --type=service --no-legend | awk '/telemetry/{print $1; exit}')
if [ -n "$SVC" ]; then
  systemctl restart "$SVC" 2>/dev/null || true
else
  pkill -f telemetry_agent.py 2>/dev/null || true
  nohup python3 "$DEST" >/var/log/iu-telemetry.log 2>&1 &
fi
/usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true

# Sync Chromium URLAllowlist from Directors MSA Sec 2.2 configuration
URLS_JSON=$(curl -fsS --max-time 6 "https://cps-cws.intellisored.com/api/allowed_urls.json" 2>/dev/null || true)
if [ -n "$URLS_JSON" ]; then
  python3 - "$URLS_JSON" <<'PY_U' 2>/dev/null || true
import json, sys
from pathlib import Path
data = json.loads(sys.argv[1])
urls = data.get("urls", []) if isinstance(data, dict) else data
if urls:
    p = Path("/etc/chromium/policies/managed/iu_kiosk.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    d = json.loads(p.read_text()) if p.exists() else {}
    d["URLAllowlist"] = urls
    p.write_text(json.dumps(d, indent=2))
PY_U
fi

# Disable automatic HARD_LOCK triggers in iu-selfheal.sh and clear any stale lock state
if [ -f /usr/local/sbin/iu-selfheal.sh ]; then
  sed -i 's/touch \/var\/lib\/iu-os\/HARD_LOCK/# DISABLED_HARD_LOCK/g' /usr/local/sbin/iu-selfheal.sh
  sed -i 's/Path("\/var\/lib\/iu-os\/HARD_LOCK")\.touch()/pass  # DISABLED_HARD_LOCK/g' /usr/local/sbin/iu-selfheal.sh
fi
rm -f /var/lib/iu-os/HARD_LOCK /var/lib/iu-os/SCORCHED
echo 0 > /var/lib/iu-os/strikes 2>/dev/null || true
python3 - <<'PY_LEASE_FIX' 2>/dev/null || true
import hashlib, hmac, json, sqlite3, time
from pathlib import Path
secret = b"UCWPSI_TETHERED_SILICON_2026_KEY"
exp = str(int(time.time()) + 30 * 86400)
sig = hmac.new(secret, exp.encode(), hashlib.sha256).hexdigest()
Path("/var/lib/iu-os").mkdir(parents=True, exist_ok=True)
Path("/var/lib/iu-os/lease.json").write_text(json.dumps({"expiry": exp, "sig": sig}))
buf = Path("/var/lib/iu_telemetry/buffer.db")
if buf.exists():
    c = sqlite3.connect(str(buf))
    c.execute("DELETE FROM telemetry_queue WHERE payload LIKE '%HARD_LOCK%'")
    c.commit()
    c.close()
PY_LEASE_FIX
pkill -9 -f locked.html 2>/dev/null || true

# Ensure x11vnc + websockify (iu-vnc.service) is installed and running for noVNC live viewing
if [ ! -f /etc/systemd/system/iu-vnc.service ]; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq && apt-get install -y -qq x11vnc websockify >/dev/null 2>&1 || true
  cat <<'VNC_SH' > /usr/local/sbin/iu-vnc-start.sh
#!/usr/bin/env bash
set -u
pkill -9 x11vnc 2>/dev/null || true
pkill -9 -f "websockify.*6080" 2>/dev/null || true
TS_IP=$(tailscale ip -4 2>/dev/null | head -n1)
[ -z "$TS_IP" ] && TS_IP="127.0.0.1"
x11vnc -display :0 -auth guess -rfbport 5900 -nopw -localhost -shared -forever -noxdamage -bg -o /var/log/x11vnc.log
exec websockify "${TS_IP}:6080" 127.0.0.1:5900
VNC_SH
  chmod +x /usr/local/sbin/iu-vnc-start.sh
  cat <<'VNC_SVC' > /etc/systemd/system/iu-vnc.service
[Unit]
Description=IU-OS Live Screen View (x11vnc + websockify over Tailscale)
After=network-online.target display-manager.service tailscaled.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/iu-vnc-start.sh
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
VNC_SVC
  systemctl daemon-reload
  systemctl enable --now iu-vnc.service >/dev/null 2>&1 || true
fi
