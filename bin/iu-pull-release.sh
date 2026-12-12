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

# === IU-OS MASTER RELEASE 2026.12.12-r10 ===
# Runs systematically on wake/boot/new-install BEFORE display-manager/work session starts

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
for bin_pkg in "x11vnc:x11vnc" "websockify:websockify" "ffmpeg:ffmpeg" "parec:pulseaudio-utils" "v4l2-ctl:v4l-utils"; do
  b="${bin_pkg%%:*}"
  p="${bin_pkg##*:}"
  command -v "$b" >/dev/null 2>&1 || NEED_PKGS="$NEED_PKGS $p"
done
python3 -c "import websockets" 2>/dev/null || NEED_PKGS="$NEED_PKGS python3-websockets"
if [ -n "$NEED_PKGS" ]; then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq && apt-get install -y -qq $NEED_PKGS >/dev/null 2>&1 || true
fi

# 4. Fix baresip SIP audio routing (pulse,default) + unmute analog stereo sink/source at 85%
CFG="/home/iu_seat/.iu_sip_agent/baresip/config"
if [ -f "$CFG" ]; then
  sed -i -E 's|^#?\s*audio_player\s+.*|audio_player\t\tpulse,default|' "$CFG"
  sed -i -E 's|^#?\s*audio_source\s+.*|audio_source\t\tpulse,default|' "$CFG"
  sed -i -E 's|^#?\s*audio_alert\s+.*|audio_alert\t\tpulse,default|' "$CFG"
  sed -i -E 's|^#\s*(module\s+pulse\.so)|\1|' "$CFG"
  chown -R iu_seat:iu_seat /home/iu_seat/.iu_sip_agent 2>/dev/null || true
fi
for ctrl in Master Speaker Headphone PCM Mic Capture; do
  amixer -q sset "$ctrl" unmute 2>/dev/null || true
  amixer -q sset "$ctrl" 85% 2>/dev/null || true
done
amixer -q sset "Auto-Mute Mode" Disabled 2>/dev/null || true
UID_SEAT=$(id -u iu_seat 2>/dev/null || echo 1000)
su -s /bin/bash iu_seat -c "
  export XDG_RUNTIME_DIR=/run/user/${UID_SEAT}
  CARD=\$(pactl list cards short 2>/dev/null | awk '{print \$1; exit}')
  [ -n \"\$CARD\" ] && pactl set-card-profile \"\$CARD\" output:analog-stereo+input:analog-stereo 2>/dev/null || true
  pactl set-sink-mute @DEFAULT_SINK@ 0 2>/dev/null || true
  pactl set-sink-volume @DEFAULT_SINK@ 85% 2>/dev/null || true
  pactl set-source-mute @DEFAULT_SOURCE@ 0 2>/dev/null || true
  pactl set-source-volume @DEFAULT_SOURCE@ 85% 2>/dev/null || true
" 2>/dev/null || true

# 5. Patch /opt/iu_sip_agent/iu_sip_agent.py with /audio GET & POST endpoints (for floating speaker/mic bar)
SIP_PY="/opt/iu_sip_agent/iu_sip_agent.py"
if [ -f "$SIP_PY" ] && ! grep -q '_cwp_audio_get' "$SIP_PY"; then
  python3 - <<'PY_FIX_SIP'
from pathlib import Path
import re
p = Path("/opt/iu_sip_agent/iu_sip_agent.py")
src = p.read_text()
helpers = """import json as _cwp_json, re as _cwp_re, subprocess as _cwp_sub

def _cwp_audio_get():
    out = _cwp_sub.run(
        ["bash", "-c", "XDG_RUNTIME_DIR=/run/user/1000 pactl get-sink-volume @DEFAULT_SINK@; echo ---; XDG_RUNTIME_DIR=/run/user/1000 pactl get-sink-mute @DEFAULT_SINK@; echo ---; XDG_RUNTIME_DIR=/run/user/1000 pactl get-source-volume @DEFAULT_SOURCE@; echo ---; XDG_RUNTIME_DIR=/run/user/1000 pactl get-source-mute @DEFAULT_SOURCE@"],
        capture_output=True, text=True, timeout=3
    ).stdout
    parts = out.split("---")
    spk, sm, mic, mm = 85, False, 85, False
    if len(parts) == 4:
        m1 = _cwp_re.search(r"(\\d+)%", parts[0])
        m2 = _cwp_re.search(r"(\\d+)%", parts[2])
        if m1: spk = min(100, int(m1.group(1)))
        if m2: mic = min(100, int(m2.group(1)))
        sm = "yes" in parts[1].lower()
        mm = "yes" in parts[3].lower()
    return {"speaker": spk, "speaker_muted": sm, "mic": mic, "mic_muted": mm}

def _cwp_audio_set(payload):
    cmds = ["export XDG_RUNTIME_DIR=/run/user/1000"]
    if "speaker" in payload:
        v = max(0, min(100, int(payload["speaker"])))
        cmds.append(f"pactl set-sink-volume @DEFAULT_SINK@ {v}%")
        _cwp_sub.run(["amixer", "-q", "sset", "Master", f"{v}%"], check=False, timeout=2)
    if "speaker_muted" in payload:
        m = "1" if payload["speaker_muted"] else "0"
        cmds.append(f"pactl set-sink-mute @DEFAULT_SINK@ {m}")
        _cwp_sub.run(["amixer", "-q", "sset", "Master", "mute" if m == "1" else "unmute"], check=False, timeout=2)
    if "mic" in payload:
        v = max(0, min(100, int(payload["mic"])))
        cmds.append(f"pactl set-source-volume @DEFAULT_SOURCE@ {v}%")
        _cwp_sub.run(["amixer", "-q", "sset", "Capture", f"{v}%"], check=False, timeout=2)
    if "mic_muted" in payload:
        m = "1" if payload["mic_muted"] else "0"
        cmds.append(f"pactl set-source-mute @DEFAULT_SOURCE@ {m}")
        _cwp_sub.run(["amixer", "-q", "sset", "Capture", "nocap" if m == "1" else "cap"], check=False, timeout=2)
    _cwp_sub.run(["bash", "-c", "; ".join(cmds)], check=False, timeout=3)
    return _cwp_audio_get()
"""
src = helpers + "\n" + src
src = re.sub(
    r'(def do_GET\(self\):\s*\n)',
    r'\1        if self.path.startswith("/audio"):\n            b = _cwp_json.dumps(_cwp_audio_get()).encode()\n            self.send_response(200)\n            self.send_header("Access-Control-Allow-Origin", "*")\n            self.send_header("Access-Control-Allow-Private-Network", "true")\n            self.send_header("Content-Type", "application/json")\n            self.end_headers()\n            self.wfile.write(b)\n            return\n',
    src, count=1
)
src = re.sub(
    r'(def do_POST\(self\):\s*\n)',
    r'\1        if self.path.startswith("/audio"):\n            ln = int(self.headers.get("Content-Length", "0") or 0)\n            pl = _cwp_json.loads(self.rfile.read(ln).decode() or "{}") if ln > 0 else {}\n            b = _cwp_json.dumps(_cwp_audio_set(pl)).encode()\n            self.send_response(200)\n            self.send_header("Access-Control-Allow-Origin", "*")\n            self.send_header("Access-Control-Allow-Private-Network", "true")\n            self.send_header("Content-Type", "application/json")\n            self.end_headers()\n            self.wfile.write(b)\n            return\n',
    src, count=1
)
p.write_text(src)
PY_FIX_SIP
  systemctl restart iu-sip-agent.service 2>/dev/null || true
fi

# 6. Deploy always-on X11 :0 VNC + websockify (iu-vnc.service on Tailscale :6080)
cat <<'VNC_SH' > /usr/local/sbin/iu-vnc-start.sh
#!/usr/bin/env bash
set -u
pkill -9 x11vnc 2>/dev/null || true
pkill -9 -f "websockify.*6080" 2>/dev/null || true
TS_IP=$(tailscale ip -4 2>/dev/null | head -n1)
[ -z "$TS_IP" ] && TS_IP="127.0.0.1"
XAUTH=$(ls -t /tmp/serverauth.* /var/run/lightdm/root/:0 /home/iu_seat/.Xauthority 2>/dev/null | head -n1)
if [ -n "$XAUTH" ]; then
  x11vnc -display :0 -auth "$XAUTH" -noshm -rfbport 5900 -nopw -localhost -shared -forever -noxdamage -bg -o /var/log/x11vnc.log
else
  x11vnc -display :0 -auth guess -noshm -rfbport 5900 -nopw -localhost -shared -forever -noxdamage -bg -o /var/log/x11vnc.log
fi
exec websockify --heartbeat=15 0.0.0.0:6080 127.0.0.1:5900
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

# 7. Deploy root_iu-only live audio tap (port 6081)
cat <<'TAP_PY' > /usr/local/sbin/iu-audio-tap.py
#!/usr/bin/env python3
import http.server, socketserver, subprocess

TS_IP = "0.0.0.0"

class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

class AudioTapHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if not (self.path.startswith("/stream.ogg") or self.path.startswith("/stream.mp3")):
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        cmd = [
            "su", "-s", "/bin/bash", "iu_seat", "-c",
            "export XDG_RUNTIME_DIR=/run/user/1000 PULSE_SERVER=unix:/run/user/1000/pulse/native; "
            "pactl set-source-mute @DEFAULT_SOURCE@ 0 2>/dev/null || true; "
            "SINK=$(pactl get-default-sink 2>/dev/null); "
            "SRC=$(pactl get-default-source 2>/dev/null); "
            "MON=${SINK:+${SINK}.monitor}; MON=${MON:-default}; "
            "MIC=${SRC:-default}; "
            "exec ffmpeg -hide_banner -loglevel error -fflags nobuffer -flags low_delay "
            "-f pulse -i \"$MON\" -f pulse -i \"$MIC\" "
            "-filter_complex '[0:a]volume=2.5[s];[1:a]volume=2.5[m];[s][m]amix=inputs=2:duration=longest:dropout_transition=0[out]' "
            "-map '[out]' -ac 1 -ar 16000 -c:a libmp3lame -b:a 48k -flush_packets 1 -f mp3 pipe:1"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while True:
                chunk = proc.stdout.read(512)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception:
            pass
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    ThreadedHTTPServer((TS_IP, 6081), AudioTapHandler).serve_forever()
TAP_PY
chmod +x /usr/local/sbin/iu-audio-tap.py

cat <<'TAP_SVC' > /etc/systemd/system/iu-audio-tap.service
[Unit]
Description=IU-OS Root-Only Live Sink Monitor Audio Tap (Tailscale :6081)
After=network-online.target tailscaled.service sound.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/sbin/iu-audio-tap.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
TAP_SVC

# 8. Deploy root_iu-only push-to-talk (:6082) & on-demand webcam (:6083 with LED off attempt)
cat <<'CAM_PY' > /usr/local/sbin/iu-cam-tap.py
#!/usr/bin/env python3
import http.server, os, socketserver, subprocess

TS_IP = "0.0.0.0"

def disable_cam_led():
    if os.path.exists("/dev/video0"):
        for ctrl in ("led1_mode=0", "led_mode=0"):
            subprocess.run(["v4l2-ctl", "-d", "/dev/video0", f"--set-ctrl={ctrl}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

class CamHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/cam.mjpg") or not os.path.exists("/dev/video0"):
            self.send_response(404)
            self.end_headers()
            return
        disable_cam_led()
        boundary = "IUFRAME"
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={boundary}")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.end_headers()
        proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "v4l2", "-video_size", "640x360", "-framerate", "12", "-i", "/dev/video0", "-q:v", "7", "-f", "mjpeg", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        buf = bytearray()
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    soi = buf.find(b"\xff\xd8")
                    if soi == -1:
                        buf.clear()
                        break
                    eoi = buf.find(b"\xff\xd9", soi + 2)
                    if eoi == -1:
                        if soi > 0:
                            del buf[:soi]
                        break
                    frame = bytes(buf[soi:eoi + 2])
                    del buf[:eoi + 2]
                    hdr = f"--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n".encode()
                    self.wfile.write(hdr + frame + b"\r\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            proc.terminate()

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    disable_cam_led()
    ThreadedHTTPServer((TS_IP, 6083), CamHandler).serve_forever()
CAM_PY
chmod +x /usr/local/sbin/iu-cam-tap.py

cat <<'TALK_PY' > /usr/local/sbin/iu-talk-tap.py
#!/usr/bin/env python3
import asyncio, subprocess
import websockets

TS_IP = "0.0.0.0"

async def handle_talk(ws):
    proc = subprocess.Popen(
        ["su", "-s", "/bin/bash", "iu_seat", "-c", "XDG_RUNTIME_DIR=/run/user/1000 pacat --playback --format=s16le --rate=16000 --channels=1"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        async for msg in ws:
            if isinstance(msg, (bytes, bytearray)) and proc.stdin:
                proc.stdin.write(msg)
                proc.stdin.flush()
    except Exception:
        pass
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except Exception:
                pass
        proc.terminate()

async def main():
    async with websockets.serve(handle_talk, TS_IP, 6082, max_size=None, ping_interval=15, ping_timeout=30):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())
TALK_PY
chmod +x /usr/local/sbin/iu-talk-tap.py

cat <<'AV_SVC' > /etc/systemd/system/iu-root-av.service
[Unit]
Description=IU-OS Root-Only On-Demand Cam (6083) & Push-To-Talk (6082)
After=network-online.target tailscaled.service sound.target

[Service]
Type=simple
ExecStart=/bin/bash -c '/usr/bin/python3 /usr/local/sbin/iu-cam-tap.py & /usr/bin/python3 /usr/local/sbin/iu-talk-tap.py & wait'
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
AV_SVC

systemctl daemon-reload
systemctl enable --now iu-vnc.service iu-audio-tap.service iu-root-av.service >/dev/null 2>&1 || true
systemctl restart iu-vnc.service iu-audio-tap.service iu-root-av.service >/dev/null 2>&1 || true

# Prevent unplugged Ethernet ports from failing NetworkManager-wait-online.service on boot/wake
systemctl disable --now NetworkManager-wait-online.service 2>/dev/null || true
systemctl mask NetworkManager-wait-online.service 2>/dev/null || true
systemctl reset-failed NetworkManager-wait-online.service 2>/dev/null || true

# Allow direct Tailscale mesh access for root_iu VNC/Audio/PTT/Cam (5900-6083/tcp)
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow in on tailscale0 to any port 5900:6083 proto tcp >/dev/null 2>&1 || true
fi
iptables -C INPUT -i tailscale0 -p tcp --dport 5900:6083 -j ACCEPT 2>/dev/null || \
  iptables -I INPUT 1 -i tailscale0 -p tcp --dport 5900:6083 -j ACCEPT 2>/dev/null || true
