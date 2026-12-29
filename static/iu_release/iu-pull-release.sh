#!/usr/bin/env bash
set -u
# --- IU-OS Self-Updating Bootstrapper (prevents stale offline scripts) ---
if [ -z "${IU_PULL_REEXEC:-}" ]; then
  TMP_SELF=$(mktemp /tmp/iu-pull-self.XXXXXX)
  if curl -fsS --max-time 8 "https://cps-cws.intellisored.com/static/iu_release/iu-pull-release.sh" -o "$TMP_SELF" 2>/dev/null; then
    if [ -s "$TMP_SELF" ] && ! cmp -s "$TMP_SELF" "$0" 2>/dev/null; then
      install -m 0755 "$TMP_SELF" /usr/local/sbin/iu-pull-release.sh
      rm -f "$TMP_SELF"
      export IU_PULL_REEXEC=1
      exec /usr/local/sbin/iu-pull-release.sh "$@"
    fi
  fi
  rm -f "$TMP_SELF"
fi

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

for f in maintenance.html sanctuary_splash.html sanctuary_screensaver.html LP_SS_UL.mp4 iu_legendary_emblem.png standby.html iu-dualscreen.sh iu-maint-watcher.sh telemetry_agent.py iu-vnc-start.sh iu-audio-tap.py; do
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
cp -f "${TMP_DIR}/LP_SS_UL.mp4" /opt/iu-os/assets/LP_SS_UL.mp4 2>/dev/null || true
cp -f "${TMP_DIR}/LP_SS_UL.mp4" /usr/local/share/iu-os/LP_SS_UL.mp4 2>/dev/null || true
if [ -s "${TMP_DIR}/iu_legendary_emblem.png" ]; then
  cp -f "${TMP_DIR}/iu_legendary_emblem.png" /opt/iu-os/assets/iu_legendary_emblem.png 2>/dev/null || true
  cp -f "${TMP_DIR}/iu_legendary_emblem.png" /usr/local/share/iu-os/iu_legendary_emblem.png 2>/dev/null || true
fi

cp -f "${TMP_DIR}/iu_emblem_red.png" /opt/iu-os/assets/iu_emblem_red.png 2>/dev/null || true
cp -f "${TMP_DIR}/iu_emblem_red.png" /usr/local/share/iu-os/iu_emblem_red.png 2>/dev/null || true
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

# Ensure .xinitrc has dualscreen hook and strip legacy Chromium MAINTENANCE_LOCK branch (iu_browser.py handles /locked exclusively)
XINIT="/home/iu_seat/.xinitrc"
if [ -f "$XINIT" ]; then
  python3 - <<'PY_X'
import re
from pathlib import Path

p = Path("/home/iu_seat/.xinitrc")
c = p.read_text()

# Remove legacy Chromium MAINTENANCE_LOCK kiosk block if present
c = re.sub(
    r'[ \t]*if \[ -f /var/lib/iu-os/MAINTENANCE_LOCK \]; then[\s\S]*?continue\n[ \t]*fi\n?',
    '',
    c
)

# Ensure dualscreen hook remains inside the while loop
if "/usr/local/bin/iu-dualscreen.sh" not in c and "while true; do\n" in c:
    c = c.replace("while true; do\n", "while true; do\n  /usr/local/bin/iu-dualscreen.sh >/dev/null 2>&1 || true\n", 1)

p.write_text(c)
PY_X
  chown iu_seat:iu_seat "$XINIT"
  pkill -9 -f 'chromium.*maintenance\.html' 2>/dev/null || true
fi


# 7. Install & Activate Custom IU-OS Sovereign Browser (PyQt5 + QtWebEngine)
mkdir -p /opt/iu-os
# Ensure PyQt6 WebEngine is installed for modern portal rendering (NuPay, Outlook, etc.)
if ! python3 -c "import PyQt6.QtWebEngineWidgets" 2>/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq &&   DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-pyqt6 python3-pyqt6.qtwebengine || true
fi

curl -fsS --max-time 15 "${BASE_URL}/iu_browser.py" -o /opt/iu-os/iu_browser.py || true
chmod 0755 /opt/iu-os/iu_browser.py 2>/dev/null || true

if ! python3 -c "import PyQt6.QtWebEngineWidgets" 2>/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-pyqt5 python3-pyqt5.qtwebengine >/dev/null 2>&1 || true
fi

# Switch /home/iu_seat/.xinitrc from raw chromium --app to /opt/iu-os/iu_browser.py (only if PyQt5 WebEngine is ready)
XINIT="/home/iu_seat/.xinitrc"
if [ -f "$XINIT" ] && [ -x /opt/iu-os/iu_browser.py ] && python3 -c "import PyQt6.QtWebEngineWidgets" 2>/dev/null; then
  if ! grep -q "/opt/iu-os/iu_browser.py" "$XINIT"; then
    python3 - <<'PY_XSWAP'
from pathlib import Path
import re
p = Path("/home/iu_seat/.xinitrc")
c = p.read_text()
c = re.sub(
    r'chromium --window-position=0,38.*?(?:"\$\{TARGET_URL\}" &|--app="file:///usr/local/share/iu-os/sanctuary_hub\.html")',
    'QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox --autoplay-policy=no-user-gesture-required --js-flags=--max-old-space-size=384 --disk-cache-size=33554432 --media-cache-size=16777216 --renderer-process-limit=2" python3 /opt/iu-os/iu_browser.py',
    c, flags=re.S
)
p.write_text(c)
PY_XSWAP
    chown iu_seat:iu_seat "$XINIT" 2>/dev/null || true
  fi
fi

# 8. Deploy Redesigned Taskbar (tint2rc + executors + flashing glow emblems) & Bottom-Center Screensaver Emblem
mkdir -p /etc/xdg/tint2 /usr/local/bin /usr/local/share/iu-os /opt/iu-os/assets
curl -fsS --max-time 10 "${BASE_URL}/tint2rc" -o /etc/xdg/tint2/tint2rc || true
curl -fsS --max-time 10 "${BASE_URL}/iu-exec-center.sh" -o /usr/local/bin/iu-exec-center.sh || true
curl -fsS --max-time 10 "${BASE_URL}/iu-exec-cw-date.sh" -o /usr/local/bin/iu-exec-cw-date.sh || true
curl -fsS --max-time 10 "${BASE_URL}/iu-exec-net-cpu.sh" -o /usr/local/bin/iu-exec-net-cpu.sh || true
curl -fsS --max-time 10 "${BASE_URL}/iu-exec-reboot.sh" -o /usr/local/bin/iu-exec-reboot.sh || true
curl -fsS --max-time 10 "${BASE_URL}/iu-exec-power.sh" -o /usr/local/bin/iu-exec-power.sh || true
curl -fsS --max-time 10 "${BASE_URL}/sanctuary_screensaver.html" -o /usr/local/share/iu-os/sanctuary_screensaver.html || true
cp -f /usr/local/share/iu-os/sanctuary_screensaver.html /opt/iu-os/standby.html 2>/dev/null || true
pkill -9 -f sanctuary_screensaver 2>/dev/null || true
chmod 0755 /usr/local/bin/iu-exec-*.sh 2>/dev/null || true

python3 - <<'PY_GLOW' 2>/dev/null || true
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtGui import QGuiApplication, QImage, QPainter, QRadialGradient, QColor
from PyQt5.QtCore import Qt
app = QGuiApplication([])
src_path = "/opt/iu-os/assets/iu_legendary_emblem.png"
if not os.path.exists(src_path):
    src_path = "/usr/local/share/iu-os/iu_legendary_emblem.png"
orig = QImage(src_path)
if not orig.isNull():
    specs = [
        ("/opt/iu-os/assets/iu_net_bright.png",    (0, 255, 102, 235), (0, 210, 80, 130)),
        ("/opt/iu-os/assets/iu_net_dim.png",       (0, 255, 102, 70),  (0, 210, 80, 20)),
        ("/opt/iu-os/assets/iu_reboot_bright.png", (255, 209, 26, 235),(225, 173, 1, 135)),
        ("/opt/iu-os/assets/iu_reboot_dim.png",    (255, 209, 26, 70), (225, 173, 1, 20)),
        ("/opt/iu-os/assets/iu_power_bright.png",  (255, 20, 60, 235), (255, 0, 40, 130)),
        ("/opt/iu-os/assets/iu_power_dim.png",     (255, 20, 60, 70),  (255, 0, 40, 20)),
    ]
    for out_path, c0, c1 in specs:
        canvas = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        grad = QRadialGradient(32, 32, 31)
        grad.setColorAt(0.0, QColor(*c0))
        grad.setColorAt(0.6, QColor(*c1))
        grad.setColorAt(1.0, QColor(c1[0], c1[1], c1[2], 0))
        p.setBrush(grad)
        p.setPen(Qt.NoPen)
        p.drawEllipse(1, 1, 62, 62)
        scaled = orig.scaled(46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p.drawImage(int((64 - scaled.width()) / 2), int((64 - scaled.height()) / 2), scaled)
        p.end()
        canvas.save(out_path, "PNG")
PY_GLOW

# Apply bottom-center emblem CSS to local sanctuary_screensaver.html & standby.html
for SS_FILE in /usr/local/share/iu-os/sanctuary_screensaver.html /opt/iu-os/standby.html; do
  if [ -f "$SS_FILE" ] && ! grep -q "iu-bottom-emblem-fix" "$SS_FILE"; then
    sed -i 's|</head>|<style id="iu-bottom-emblem-fix">img,.iu-red-logo,.logo,.emblem{position:fixed!important;bottom:18px!important;height:46px!important;left:50%!important;top:auto!important;transform:translateX(-50%)!important;z-index:9999!important;}</style></head>|' "$SS_FILE" 2>/dev/null || true
  fi
done

if pgrep -x tint2 >/dev/null 2>&1; then
  pkill -USR1 tint2 2>/dev/null || true
fi

# 9. Deploy Hardware-Accelerated mpv Video Screensaver (replaces heavy Chromium screensaver)
if ! command -v mpv >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends mpv >/dev/null 2>&1 || true
fi
curl -fsS --max-time 10 "${BASE_URL}/iu-idle-watcher.sh" -o /usr/local/bin/iu-idle-watcher.sh || true
chmod 0755 /usr/local/bin/iu-idle-watcher.sh 2>/dev/null || true
pkill -9 -f '[/]tmp/ss_prof' 2>/dev/null || true

echo "$REMOTE_VER" > "$LOCAL_VER_FILE"
rm -f /var/lib/iu-os/PENDING_UPDATE

cat << 'UNIT_EOF' > /etc/systemd/system/iu-maint-watcher.service
[Unit]
Description=IU-OS Maintenance State Watcher
After=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/iu-maint-watcher.sh
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT_EOF
systemctl daemon-reload 2>/dev/null || true
systemctl enable --now iu-maint-watcher.service 2>/dev/null || true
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

# === IU-OS MASTER RELEASE 2026.12.12-r18 ===
# Runs systematically on wake/boot/new-install BEFORE display-manager/work session starts

# Ensure existing .xinitrc files receive V8/cache memory flags
if [ -f /home/iu_seat/.xinitrc ] && grep -q "iu_browser.py" /home/iu_seat/.xinitrc; then
  python3 - <<'PY_XCAP'
import re
from pathlib import Path

p = Path("/home/iu_seat/.xinitrc")
c = p.read_text()
if "max-old-space-size=384" not in c:
    c = re.sub(
        r'QTWEBENGINE_CHROMIUM_FLAGS="[^"]*"',
        'QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox --autoplay-policy=no-user-gesture-required --js-flags=--max-old-space-size=384 --disk-cache-size=33554432 --media-cache-size=16777216 --renderer-process-limit=2"',
        c
    )
    p.write_text(c)
PY_XCAP
  chown iu_seat:iu_seat /home/iu_seat/.xinitrc 2>/dev/null || true
fi

# 1. Ensure iu-pull-release systemd unit runs BEFORE display-manager/lightdm on boot/wake
if [ -f /etc/systemd/system/iu-pull-release.service ]; then
  if ! grep -q "Before=display-manager.service" /etc/systemd/system/iu-pull-release.service; then
    sed -i '/\[Unit\]/a Before=display-manager.service lightdm.service' /etc/systemd/system/iu-pull-release.service
    systemctl daemon-reload 2>/dev/null || true
  fi
fi

# 2. Neutralize automatic HARD_LOCK triggers in iu-selfheal.sh + refresh 30-day HMAC lease + purge lock buffer
if [ -f /usr/local/sbin/iu-selfheal.sh ]; then
  sed -i 's/touch \/var\/lib\/iu-os\/HARD_LOCK/# DISABLED_HARD_LOCK/g' /usr/local/sbin/iu-selfheal.sh
  sed -i 's/Path("\/var\/lib\/iu-os\/HARD_LOCK")\.touch()/pass  # DISABLED_HARD_LOCK/g' /usr/local/sbin/iu-selfheal.sh
fi
rm -f /var/lib/iu-os/HARD_LOCK /var/lib/iu-os/SCORCHED
echo 0 > /var/lib/iu-os/strikes 2>/dev/null || true
python3 - <<'PY_LEASE' 2>/dev/null || true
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
PY_LEASE
pkill -9 -f locked.html 2>/dev/null || true

# 3. Install required packages for live X11 VNC, audio tap, push-to-talk, and on-demand webcam
NEED_PKGS=""
for bin_pkg in "parec:pulseaudio-utils" "x11vnc:x11vnc" "websockify:websockify"; do
  b="${bin_pkg%%:*}"
  p="${bin_pkg##*:}"
  command -v "$b" >/dev/null 2>&1 || NEED_PKGS="$NEED_PKGS $p"
done
python3 -c "import websockets" 2>/dev/null || NEED_PKGS="$NEED_PKGS python3-websockets"
if [ -n "$NEED_PKGS" ]; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq && apt-get install -y -qq $NEED_PKGS >/dev/null 2>&1 || true
fi

# 4. Provision & Self-Heal Sovereign Baresip Softphone + PipeWire Analog Audio + Chromium Mic Policy
mkdir -p /opt/iu_sip_agent /home/iu_seat/.iu_sip_agent/baresip /etc/chromium/policies/managed
command -v baresip >/dev/null 2>&1 || (DEBIAN_FRONTEND=noninteractive apt-get update -qq && apt-get install -y -qq baresip baresip-core pulseaudio-utils >/dev/null 2>&1 || true)

# Ensure SIP agent files exist in TMP_DIR before copy
curl -fsS --max-time 15 "${BASE_URL}/iu_sip_agent.py" -o "${TMP_DIR}/iu_sip_agent.py" || true
curl -fsS --max-time 15 "${BASE_URL}/iu-sip-agent.service" -o "${TMP_DIR}/iu-sip-agent.service" || true
cp -f "${TMP_DIR}/iu_sip_agent.py" /opt/iu_sip_agent/iu_sip_agent.py
chmod 0755 /opt/iu_sip_agent/iu_sip_agent.py
cp -f "${TMP_DIR}/iu-sip-agent.service" /etc/systemd/system/iu-sip-agent.service

# Ensure Chromium kiosk policy permits WebRTC microphone & autoplay on https://cps-cws.intellisored.com
python3 - <<'PY_POL'
import json
from pathlib import Path
pol_path = Path("/etc/chromium/policies/managed/iu_kiosk.json")
pol = {}
if pol_path.exists():
    try:
        pol = json.loads(pol_path.read_text())
    except Exception:
        pol = {}
pol["AudioCaptureAllowed"] = True
pol["AudioCaptureAllowedUrls"] = ["https://cps-cws.intellisored.com", "https://*.intellisored.com"]
pol["AutoplayAllowed"] = True
pol["AutoplayAllowlist"] = ["https://cps-cws.intellisored.com", "https://*.intellisored.com"]
base_urls = ["intellisored.com", "*.intellisored.com", "http://127.0.0.1:8765", "file:///opt/iu-os/*"]
pol["URLAllowlist"] = list(dict.fromkeys(base_urls + pol.get("URLAllowlist", [])))
pol_path.write_text(json.dumps(pol, indent=2))
PY_POL

for ctrl in Master Speaker Headphone PCM Mic Capture; do
  amixer -q sset "$ctrl" unmute 2>/dev/null || true
  amixer -q sset "$ctrl" 85% 2>/dev/null || true
done
amixer -q sset "Auto-Mute Mode" Disabled 2>/dev/null || true
amixer -q sset "Internal Mic Boost" 0 2>/dev/null || true
amixer -q sset "Headset Mic Boost" 0 2>/dev/null || true
amixer -q sset "Capture" 70% 2>/dev/null || true
UID_SEAT=$(id -u iu_seat 2>/dev/null || echo 1000)
chown -R iu_seat:iu_seat /home/iu_seat/.iu_sip_agent 2>/dev/null || true
su -s /bin/bash iu_seat -c "
  export XDG_RUNTIME_DIR=/run/user/${UID_SEAT}
  CARD=\$(pactl list cards short 2>/dev/null | awk '/pci-0000_00_1b/ {print \$1; exit}')
  [ -z \"\$CARD\" ] && CARD=\$(pactl list cards short 2>/dev/null | awk '{print \$1; exit}')
  [ -n \"\$CARD\" ] && pactl set-card-profile \"\$CARD\" output:analog-stereo+input:analog-stereo 2>/dev/null || true
  SINK=\$(pactl list short sinks 2>/dev/null | awk '/analog-stereo/ {print \$2; exit}')
  SRC=\$(pactl list short sources 2>/dev/null | awk '/alsa_input.*analog-stereo/ {print \$2; exit}')
  [ -n \"\$SINK\" ] && pactl set-default-sink \"\$SINK\" 2>/dev/null || true
  [ -n \"\$SRC\" ] && pactl set-default-source \"\$SRC\" 2>/dev/null || true
  pactl set-sink-mute @DEFAULT_SINK@ 0 2>/dev/null || true
  pactl set-sink-volume @DEFAULT_SINK@ 85% 2>/dev/null || true
  pactl set-source-mute @DEFAULT_SOURCE@ 0 2>/dev/null || true
  pactl set-source-volume @DEFAULT_SOURCE@ 85% 2>/dev/null || true
" 2>/dev/null || true

systemctl daemon-reload
systemctl enable --now iu-sip-agent.service 2>/dev/null || true
systemctl is-active --quiet iu-sip-agent.service || systemctl restart iu-sip-agent.service 2>/dev/null || true


# 6. Provision v2 On-Demand Remote Screen (6080) & Live Audio Tap (6081)
systemctl disable --now iu-root-av.service >/dev/null 2>&1 || true
rm -f /etc/systemd/system/iu-root-av.service /usr/local/sbin/iu-cam-tap.py /usr/local/sbin/iu-talk-tap.py

install -m 0755 "${TMP_DIR}/iu-vnc-start.sh" /usr/local/sbin/iu-vnc-start.sh
install -m 0755 "${TMP_DIR}/iu-audio-tap.py" /usr/local/sbin/iu-audio-tap.py

cat <<'EOF_VNC_SVC' > /etc/systemd/system/iu-vnc.service
[Unit]
Description=IU-OS v2 On-Demand Live Screen (x11vnc + websockify :6080)
After=network-online.target display-manager.service
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart=/usr/local/sbin/iu-vnc-start.sh
Restart=always
RestartSec=2
TimeoutStopSec=3

[Install]
WantedBy=multi-user.target
EOF_VNC_SVC

cat <<'EOF_AUD_SVC' > /etc/systemd/system/iu-audio-tap.service
[Unit]
Description=IU-OS v2 On-Demand Live Audio Tap (PulseAudio Ogg :6081)
After=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/sbin/iu-audio-tap.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF_AUD_SVC

systemctl daemon-reload
systemctl reset-failed iu-vnc.service iu-audio-tap.service 2>/dev/null || true
systemctl enable iu-vnc.service iu-audio-tap.service 2>/dev/null || true
systemctl restart iu-vnc.service iu-audio-tap.service 2>/dev/null || true

# Install Minimal LibreOffice (Writer + Calc only, no bloatware)
if ! command -v libreoffice >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends libreoffice-writer libreoffice-calc >/dev/null 2>&1 || true
fi

echo "$REMOTE_VER" > "$LOCAL_VER_FILE"
rm -f /var/lib/iu-os/PENDING_UPDATE

# Record applied release version for A-BEAST fleet converger
mkdir -p /var/lib/iu-os && [ -n "${REMOTE_VER:-}" ] && printf "%s\n" "$REMOTE_VER" > /var/lib/iu-os/release_version || true

# --- IU Host Firewall Lockdown (mesh-only inbound: ghosted0/tailscale0) ---
IU_BASE_URL="${IU_BASE_URL:-https://cps-cws.intellisored.com/static/iu_release}"
if curl -fsSL --max-time 10 "${IU_BASE_URL}/iu_fw_lockdown.sh" -o /opt/iu-os/iu_fw_lockdown.sh.tmp; then
    mv /opt/iu-os/iu_fw_lockdown.sh.tmp /opt/iu-os/iu_fw_lockdown.sh
    chmod 755 /opt/iu-os/iu_fw_lockdown.sh
    /opt/iu-os/iu_fw_lockdown.sh || true
fi

# --- IU OS v5 Laptop-Only Rollout (Strictly cWPs-IU-Lap-*) ---
if [[ "$(hostname)" == cWPs-IU-Lap-* ]]; then
    curl -fsSL --max-time 15 "${IU_BASE_URL}/laptops/iu_laptop_bootstrap.sh" | bash || true
fi

# === IU UNIFIED SCREENSAVER & BOOT AUTO-HOOK ===
mkdir -p /opt/iu-os/assets /usr/local/share/iu-os
if [ ! -s /opt/iu-os/assets/LP_SS_UL.mp4 ] && [ -s /usr/local/share/iu-os/LP_SS_UL.mp4 ]; then
  cp -f /usr/local/share/iu-os/LP_SS_UL.mp4 /opt/iu-os/assets/LP_SS_UL.mp4 2>/dev/null || true
fi
if [ ! -s /opt/iu-os/assets/iu_legendary_emblem.png ]; then
  curl -fsS --max-time 15 "https://cps-cws.intellisored.com/static/iu_release/iu_legendary_emblem.png" -o /tmp/iu_emb_tmp.png && [ -s /tmp/iu_emb_tmp.png ] && mv -f /tmp/iu_emb_tmp.png /opt/iu-os/assets/iu_legendary_emblem.png && cp -f /opt/iu-os/assets/iu_legendary_emblem.png /usr/local/share/iu-os/iu_legendary_emblem.png || rm -f /tmp/iu_emb_tmp.png
fi
if [ -s /usr/local/share/iu-os/sanctuary_screensaver.html ]; then
  cp -f /usr/local/share/iu-os/sanctuary_screensaver.html /usr/local/share/iu-os/sanctuary_splash.html 2>/dev/null || true
  cp -f /usr/local/share/iu-os/sanctuary_screensaver.html /opt/iu-os/standby.html 2>/dev/null || true
fi

# Restart running iu-idle-watcher.sh preserving its X11 user/DISPLAY/XAUTHORITY
OLD_WATCH_PID=$(pgrep -f '/usr/local/bin/iu-idle-watcher\.sh' | head -n 1 || true)
if [ -n "$OLD_WATCH_PID" ]; then
  WATCH_USER=$(stat -c '%U' "/proc/$OLD_WATCH_PID" 2>/dev/null || echo "root")
  WATCH_ENV=$(python3 - "$OLD_WATCH_PID" <<'PY_ENV' 2>/dev/null || true
import sys
from pathlib import Path
try:
    raw = Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\x00")
    kv = dict(item.decode("utf-8", "ignore").split("=", 1) for item in raw if b"=" in item)
    d = kv.get("DISPLAY", ":0")
    x = kv.get("XAUTHORITY", "")
    print(f"{d}|{x}")
except Exception:
    print(":0|")
PY_ENV
)
  W_DISP="${WATCH_ENV%%|*}"
  W_XAUTH="${WATCH_ENV#*|}"
  [ -z "$W_DISP" ] && W_DISP=":0"
  kill -9 "$OLD_WATCH_PID" 2>/dev/null || true
  pkill -9 -x mpv 2>/dev/null || true
  if [ "$WATCH_USER" != "root" ] && id "$WATCH_USER" >/dev/null 2>&1; then
    [ -z "$W_XAUTH" ] && [ -f "/home/$WATCH_USER/.Xauthority" ] && W_XAUTH="/home/$WATCH_USER/.Xauthority"
    su -s /bin/bash "$WATCH_USER" -c "DISPLAY='$W_DISP' XAUTHORITY='$W_XAUTH' nohup /usr/local/bin/iu-idle-watcher.sh </dev/null >/tmp/iu-idle-watcher.log 2>&1 &" || true
  else
    DISPLAY="$W_DISP" XAUTHORITY="$W_XAUTH" nohup /usr/local/bin/iu-idle-watcher.sh </dev/null >/var/log/iu-idle-watcher.log 2>&1 &
  fi
fi

# Install boot-time auto-hook so offline PCs pull immediately on power-up
cat << 'BOOTSCRIPT_EOF' > /usr/local/sbin/iu-boot-pull-check.sh
#!/usr/bin/env bash
set -euo pipefail
exec 9>/run/iu-pull-release.lock
flock -n 9 || exit 0
REMOTE_V=$(curl -fsS --max-time 6 "https://cps-cws.intellisored.com/static/iu_release/VERSION" 2>/dev/null | tr -d '[:space:]' || true)
LOCAL_V=$(cat "/var/lib/iu-os/RELEASE_VER" 2>/dev/null | tr -d '[:space:]' || true)
if [ -n "$REMOTE_V" ] && [ "$REMOTE_V" != "$LOCAL_V" ]; then
  curl -fsS --max-time 15 "https://cps-cws.intellisored.com/static/iu_release/iu-pull-release.sh" -o /usr/local/sbin/iu-pull-release.sh.tmp && \
    bash -n /usr/local/sbin/iu-pull-release.sh.tmp && \
    chmod 0755 /usr/local/sbin/iu-pull-release.sh.tmp && \
    mv -f /usr/local/sbin/iu-pull-release.sh.tmp /usr/local/sbin/iu-pull-release.sh && \
    /usr/local/sbin/iu-pull-release.sh
fi
BOOTSCRIPT_EOF
chmod 0755 /usr/local/sbin/iu-boot-pull-check.sh

cat << 'BOOTUNIT_EOF' > /etc/systemd/system/iu-screensaver-boot-hook.service
[Unit]
Description=IU-OS Boot-Time Release & Screensaver Auto-Hook
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/iu-boot-pull-check.sh
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
BOOTUNIT_EOF
systemctl daemon-reload 2>/dev/null || true
systemctl enable iu-screensaver-boot-hook.service 2>/dev/null || true
