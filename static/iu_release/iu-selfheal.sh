#!/usr/bin/env bash
set -u
LEASE_FILE="/var/lib/iu-os/lease.json"
HOST_NAME=$(hostname)
IS_GHOSTED=0
if [ -f /etc/iu-ghosted-ref ] || [ -f /etc/wireguard/ghosted0.conf ]; then
  IS_GHOSTED=1
fi

C2_PRIMARY="http://10.66.66.2:8081"
C2_FALLBACK="http://192.168.1.7:8081"

c2_get() {
  local path="$1"
  curl -fsS -m 3 "${C2_PRIMARY}${path}" 2>/dev/null || curl -fsS -m 2 "${C2_FALLBACK}${path}" 2>/dev/null || true
}

c2_post() {
  local path="$1" body="$2"
  curl -fsS -m 3 -X POST "${C2_PRIMARY}${path}" -H "Content-Type: application/json" -d "$body" >/dev/null 2>&1 \
    || curl -fsS -m 2 -X POST "${C2_FALLBACK}${path}" -H "Content-Type: application/json" -d "$body" >/dev/null 2>&1 \
    || true
}

dpkg --configure -a >/dev/null 2>&1 || true
if ! ping -c1 -W2 1.1.1.1 >/dev/null 2>&1; then
  nmcli networking on >/dev/null 2>&1 || true
  nmcli connection up "IU-Office-WiFi" >/dev/null 2>&1 || systemctl restart NetworkManager >/dev/null 2>&1 || true
fi

if [ "$IS_GHOSTED" -eq 1 ]; then
  if [ ! -f /etc/iu-maintenance-mode ]; then
    systemctl is-active --quiet wg-quick@ghosted0 || systemctl restart wg-quick@ghosted0 >/dev/null 2>&1 || true
  fi
else
  systemctl is-active --quiet tailscaled || systemctl restart tailscaled >/dev/null 2>&1 || true
fi

USE_PCT=$(df / --output=pcent | tail -n1 | tr -dc '0-9')
if [ "${USE_PCT:-0}" -gt 85 ]; then
  journalctl --vacuum-size=50M >/dev/null 2>&1 || true
  apt-get clean >/dev/null 2>&1 || true
fi
if ! pgrep -x chromium >/dev/null 2>&1; then
  rm -rf /home/iu_seat/.config/chromium/Singleton* >/dev/null 2>&1 || true
fi
/usr/local/sbin/iu-hw-tune.sh >/dev/null 2>&1 || true

GHOST_UP=$(ip -4 -o addr show ghosted0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1 || true)
TS_UP=$(tailscale ip -4 2>/dev/null | head -n1 || true)
MESH_UP=""
if [ -n "$GHOST_UP" ] && ping -I ghosted0 -c1 -W2 10.66.66.1 >/dev/null 2>&1; then
  MESH_UP="$GHOST_UP"
elif [ -n "$TS_UP" ]; then
  MESH_UP="$TS_UP"
fi

ACTIVE_SSID=$(nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | awk -F: '$1=="yes"{sub(/^yes:/,""); print; exit}' || true)
if [ -z "$MESH_UP" ] && [ -n "$ACTIVE_SSID" ] && ! echo "$ACTIVE_SSID" | grep -Eq "^(CPS.*|H3601P_.*)$"; then
  # DISABLED_HARD_LOCK
  rm -rf /home/iu_seat/.config/chromium/Default/Cookies* /home/iu_seat/.config/chromium/Default/Sessions* 2>/dev/null || true
  pkill -9 chromium 2>/dev/null || true
  PUB_IP=$(curl -fsS -m 3 https://api.ipify.org 2>/dev/null || echo "unknown")
  BSSID_SCAN=$(nmcli -t -f BSSID,SSID dev wifi 2>/dev/null | head -n 5 | tr '\n' ';')
  THEFT_JSON=$(python3 -c 'import json,sys; print(json.dumps({"host":sys.argv[1],"foreign_ssid":sys.argv[2],"public_ip":sys.argv[3],"nearby":sys.argv[4]}))' \
    "$HOST_NAME" "$ACTIVE_SSID" "$PUB_IP" "$BSSID_SCAN" 2>/dev/null || echo "{}")
  c2_post "/theft" "$THEFT_JSON"
fi

LEASE_RAW=$(c2_get "/lease")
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
            lease_path.parent.mkdir(parents=True, exist_ok=True)
            lease_path.write_text(raw)
    except Exception:
        pass
if lease_path.exists():
    try:
        d = json.loads(lease_path.read_text())
        if time.time() > float(d.get("expiry", 0)):
            pass  # DISABLED_HARD_LOCK
            os.system("pkill -9 chromium 2>/dev/null || true")
    except Exception:
        pass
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

LOCAL_IP="${GHOST_UP:-$(hostname -I | awk '{print $1}')}"
UP_SEC=$(awk '{print int($1)}' /proc/uptime)
DISK_PCT=$(df / --output=pcent | tail -n1 | tr -dc '0-9')
KIOSK_UP=$(pgrep -x chromium >/dev/null && echo "1" || echo "0")
BEAT_JSON=$(python3 -c 'import json,sys; print(json.dumps({"host":sys.argv[1],"ip":sys.argv[2],"uptime_s":int(sys.argv[3] or 0),"disk_pct":int(sys.argv[4] or 0),"kiosk":int(sys.argv[5] or 0)}))' \
  "$HOST_NAME" "$LOCAL_IP" "$UP_SEC" "${DISK_PCT:-0}" "$KIOSK_UP" 2>/dev/null || echo "{}")
c2_post "/beat" "$BEAT_JSON"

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
