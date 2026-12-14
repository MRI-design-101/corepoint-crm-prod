#!/usr/bin/env bash
set -u
LEASE_FILE="/var/lib/iu-os/lease.json"
HOST_NAME=$(hostname)

dpkg --configure -a >/dev/null 2>&1 || true
if ! ping -c1 -W2 1.1.1.1 >/dev/null 2>&1; then
  nmcli networking on >/dev/null 2>&1 || true
  nmcli connection up "IU-Office-WiFi" >/dev/null 2>&1 || systemctl restart NetworkManager >/dev/null 2>&1 || true
fi
systemctl is-active --quiet tailscaled || systemctl restart tailscaled >/dev/null 2>&1 || true
USE_PCT=$(df / --output=pcent | tail -n1 | tr -dc '0-9')
if [ "${USE_PCT:-0}" -gt 85 ]; then
  journalctl --vacuum-size=50M >/dev/null 2>&1 || true
  apt-get clean >/dev/null 2>&1 || true
fi
if ! pgrep -x chromium >/dev/null 2>&1; then
  rm -rf /home/iu_seat/.config/chromium/Singleton* >/dev/null 2>&1 || true
fi
/usr/local/sbin/iu-hw-tune.sh >/dev/null 2>&1 || true

TS_UP=$(tailscale ip -4 2>/dev/null | head -n1)
ACTIVE_SSID=$(nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | awk -F: '$1=="yes"{print $2}' | head -n1)
if [ -z "$TS_UP" ] && [ -n "$ACTIVE_SSID" ] && ! echo "$ACTIVE_SSID" | grep -Eq "^(CPS.*|H3601P_.*)$"; then
  # DISABLED_HARD_LOCK
  rm -rf /home/iu_seat/.config/chromium/Default/Cookies* /home/iu_seat/.config/chromium/Default/Sessions* 2>/dev/null || true
  pkill -9 chromium 2>/dev/null || true
  PUB_IP=$(curl -fsS -m 3 https://api.ipify.org 2>/dev/null || echo "unknown")
  BSSID_SCAN=$(nmcli -t -f BSSID,SSID dev wifi 2>/dev/null | head -n 5 | tr '\n' ';')
  curl -fsS -m 4 -X POST "http://192.168.1.7:8081/theft"     -H "Content-Type: application/json"     -d "{\"host\":\"$HOST_NAME\",\"foreign_ssid\":\"$ACTIVE_SSID\",\"public_ip\":\"$PUB_IP\",\"nearby\":\"$BSSID_SCAN\"}" >/dev/null 2>&1 || true
fi

LEASE_RAW=$(curl -fsS -m 4 "http://192.168.1.7:8081/lease" 2>/dev/null || true)
python3 - "$LEASE_RAW" <<'PY_LEASE' 2>/dev/null || true
import hashlib, hmac, json, os, sys, time
from pathlib import Path
secret = b"UCWPSI_TETHERED_SILICON_2026_KEY"
lease_path = Path("/var/lib/iu-os/lease.json")
raw = sys.argv[1].strip()
if raw:
    try:
        d = json.loads(raw)
        exp = str(d["expiry"])
        expected = hmac.new(secret, exp.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, str(d["sig"])):
            lease_path.write_text(raw)
    except Exception:
        pass
if lease_path.exists():
    d = json.loads(lease_path.read_text())
    if time.time() > float(d.get("expiry", 0)):
        pass  # DISABLED_HARD_LOCK
        os.system("pkill -9 chromium 2>/dev/null || true")
PY_LEASE

DASH_URLS=$(curl -fsS -m 4 "https://cps-cws.intellisored.com/api/allowed_urls.json" 2>/dev/null || true)
if [ -n "$DASH_URLS" ]; then
  python3 - "$DASH_URLS" <<'PY_SYNC' 2>/dev/null || true
import json, sys
from pathlib import Path
extra = json.loads(sys.argv[1])
if isinstance(extra, dict): extra = extra.get("urls", [])
if not isinstance(extra, list): sys.exit(0)
base = ["intellisored.com", "*.intellisored.com", "http://127.0.0.1:8765", "file:///opt/iu-os/*"]
merged = list(dict.fromkeys(base + [str(u).strip() for u in extra if str(u).strip()]))
pol_path = Path("/etc/chromium/policies/managed/iu_kiosk.json")
pol = json.loads(pol_path.read_text())
if pol.get("URLAllowlist") != merged:
    pol["URLAllowlist"] = merged
    pol_path.write_text(json.dumps(pol, indent=2))
PY_SYNC
fi

LOCAL_IP=$(hostname -I | awk '{print $1}')
UP_SEC=$(awk '{print int($1)}' /proc/uptime)
DISK_PCT=$(df / --output=pcent | tail -n1 | tr -dc '0-9')
KIOSK_UP=$(pgrep -x chromium >/dev/null && echo "1" || echo "0")
curl -fsS -m 3 -X POST "http://192.168.1.7:8081/beat"   -H "Content-Type: application/json"   -d "{\"host\":\"$HOST_NAME\",\"ip\":\"$LOCAL_IP\",\"uptime_s\":$UP_SEC,\"disk_pct\":${DISK_PCT:-0},\"kiosk\":$KIOSK_UP}"   >/dev/null 2>&1 || true

# --- IU-OS Sovereign Softphone (127.0.0.1:8765) & Chromium Mic Self-Heal ---
if [ ! -f /opt/iu_sip_agent/iu_sip_agent.py ] || ! systemctl is-active --quiet iu-sip-agent.service; then
  mkdir -p /opt/iu_sip_agent /home/iu_seat/.iu_sip_agent/baresip /etc/chromium/policies/managed
  if ! command -v baresip >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq baresip baresip-core pulseaudio-utils >/dev/null 2>&1 || true
  fi
  if [ ! -f /opt/iu_sip_agent/iu_sip_agent.py ]; then
    curl -fsS --max-time 8 "https://cps-cws.intellisored.com/static/iu_release/iu_sip_agent.py" -o /opt/iu_sip_agent/iu_sip_agent.py 2>/dev/null || true
    chmod 0755 /opt/iu_sip_agent/iu_sip_agent.py 2>/dev/null || true
  fi
  if [ ! -f /etc/systemd/system/iu-sip-agent.service ]; then
    curl -fsS --max-time 8 "https://cps-cws.intellisored.com/static/iu_release/iu-sip-agent.service" -o /etc/systemd/system/iu-sip-agent.service 2>/dev/null || true
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  systemctl enable --now iu-sip-agent.service >/dev/null 2>&1 || true
  systemctl is-active --quiet iu-sip-agent.service || systemctl restart iu-sip-agent.service >/dev/null 2>&1 || true
fi

# Ensure Chromium kiosk policy permits microphone & autoplay on C2
python3 - <<'PY_MIC_POL' 2>/dev/null || true
import json
from pathlib import Path
pol_path = Path("/etc/chromium/policies/managed/iu_kiosk.json")
pol_path.parent.mkdir(parents=True, exist_ok=True)
pol = json.loads(pol_path.read_text()) if pol_path.exists() else {}
changed = False
if pol.get("AudioCaptureAllowed") is not True:
    pol["AudioCaptureAllowed"] = True
    changed = True
if pol.get("AudioCaptureAllowedUrls") != ["https://cps-cws.intellisored.com", "https://*.intellisored.com"]:
    pol["AudioCaptureAllowedUrls"] = ["https://cps-cws.intellisored.com", "https://*.intellisored.com"]
    changed = True
if pol.get("AutoplayAllowed") is not True:
    pol["AutoplayAllowed"] = True
    changed = True
if changed:
    pol_path.write_text(json.dumps(pol, indent=2))
PY_MIC_POL

# --- Trigger Release Sync on Every 60s Self-Heal Cycle ---
if [ -x /usr/local/sbin/iu-pull-release.sh ]; then
  /usr/local/sbin/iu-pull-release.sh >/dev/null 2>&1 || true
fi
