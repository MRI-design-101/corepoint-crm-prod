#!/usr/bin/env python3
import json, os, subprocess, time
from concurrent.futures import ThreadPoolExecutor

C2_IP = "139.84.242.215"
C2_KEY = "fb4gDbTrM5VLty4w5Zy3NfdGv2QrKo+7no1PBQVo42c="
DESK_PASSWORD = "IU_Desk_View2026!"
LAP_PASSWORD = "IU_Lap_Director2026!"
MAP_FILE = "/opt/rustdesk-server/fleet_mapping.json"

LAPTOP_B64_RC = "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiPz4KPG9wZW5ib3hfY29uZmlnIHhtbG5zPSJodHRwOi8vb3BlbmJveC5vcmcvMy40L3JjIj4KICA8cmVzaXN0YW5jZT48c3RyZW5ndGg+MTA8L3N0cmVuZ3RoPjxzY3JlZW5fZWRnZV9zdHJlbmd0aD4yMDwvc2NyZWVuX2VkZ2Vfc3RyZW5ndGg+PC9yZXNpc3RhbmNlPgogIDxmb2N1cz48Zm9jdXNOZXc+eWVzPC9mb2N1c05ldz48L2ZvY3VzPgogIDx0aGVtZT4KICAgIDxuYW1lPklVLVNhbmN0dWFyeTwvbmFtZT4KICAgIDxrZWVwQm9yZGVyPm5vPC9rZWVwQm9yZGVyPgogICAgPGJvcmRlcldpZHRoPjA8L2JvcmRlcldpZHRoPgogIDwvdGhlbWU+CiAgPGRlc2t0b3BzPjxudW1iZXI+MTwvbnVtYmVyPjwvZGVza3RvcHM+CiAgPGtleWJvYXJkPgogICAgPGtleWJpbmQga2V5PSJBLVRhYiI+CiAgICAgIDxhY3Rpb24gbmFtZT0iTmV4dFdpbmRvdyIvPgogICAgPC9rZXliaW5kPgogICAgPGtleWJpbmQga2V5PSJBLVMtVGFiIj4KICAgICAgPGFjdGlvbiBuYW1lPSJQcmV2aW91c1dpbmRvdyIvPgogICAgPC9rZXliaW5kPgogICAgPGtleWJpbmQga2V5PSJBLUY0Ij4KICAgICAgPGFjdGlvbiBuYW1lPSJDbG9zZSIvPgogICAgPC9rZXliaW5kPgogIDwva2V5Ym9hcmQ+CiAgPG1hcmdpbnM+CiAgICA8dG9wPjA8L3RvcD4KICAgIDxib3R0b20+MDwvYm90dG9tPgogICAgPGxlZnQ+MDwvbGVmdD4KICAgIDxyaWdodD4wPC9yaWdodD4KICA8L21hcmdpbnM+CiAgPGFwcGxpY2F0aW9ucz4KICAgIDxhcHBsaWNhdGlvbiBjbGFzcz0iVGludDIiIG5hbWU9InRpbnQyIj4KICAgICAgPGRlY29yPm5vPC9kZWNvcj4KICAgICAgPGJvcmRlcj4wPC9ib3JkZXI+CiAgICAgIDxsYXllcj5hYm92ZTwvbGF5ZXI+CiAgICAgIDxza2lwX3BhZ2VyPnllczwvc2tpcF9wYWdlcj4KICAgICAgPHNraXBfdGFza2Jhcj55ZXM8L3NraXBfdGFza2Jhcj4KICAgICAgPHBvc2l0aW9uIGZvcmNlPSJ5ZXMiPjx4PjA8L3g+PHk+MDwveT48L3Bvc2l0aW9uPgogICAgPC9hcHBsaWNhdGlvbj4KICAgIDxhcHBsaWNhdGlvbiB0aXRsZT0iKldpLUZpIENvbm5lY3Rpb24gTWFuYWdlcioiPgogICAgICA8ZGVjb3I+eWVzPC9kZWNvcj4KICAgICAgPGxheWVyPmFib3ZlPC9sYXllcj4KICAgICAgPHBvc2l0aW9uIGZvcmNlPSJ5ZXMiPjx4PmNlbnRlcjwveD48eT5jZW50ZXI8L3k+PC9wb3NpdGlvbj4KICAgIDwvYXBwbGljYXRpb24+CiAgICA8YXBwbGljYXRpb24gY2xhc3M9IioiPgogICAgICA8ZGVjb3I+eWVzPC9kZWNvcj4KICAgICAgPGJvcmRlcj4xPC9ib3JkZXI+CiAgICAgIDxsYXllcj5ub3JtYWw8L2xheWVyPgogICAgICA8bWF4aW1pemVkPnllczwvbWF4aW1pemVkPgogICAgPC9hcHBsaWNhdGlvbj4KICA8L2FwcGxpY2F0aW9ucz4KPC9vcGVuYm94X2NvbmZpZz4K"
LAPTOP_B64_XINIT = "IyEvdXNyL2Jpbi9lbnYgYmFzaApleHBvcnQgWENVUlNPUl9USEVNRT1pdS1zYW5jdHVhcnkKZXhwb3J0IFhDVVJTT1JfU0laRT0xOQp4c2V0cm9vdCAtY3Vyc29yX25hbWUgbGVmdF9wdHIgJgp4c2V0IHMgb2ZmIC1kcG1zIHMgbm9ibGFuayAmCm9wZW5ib3ggLS1jb25maWctZmlsZSAvZXRjL3hkZy9vcGVuYm94L3JjLnhtbCAmCnNsZWVwIDEKdGludDIgLWMgL2V0Yy94ZGcvdGludDIvdGludDJyYyAmCgpwa2lsbCAtOSAtZiBpdS1pZGxlLXdhdGNoZXIuc2ggMj4vZGV2L251bGwgfHwgdHJ1ZQovdXNyL2xvY2FsL2Jpbi9pdS1pZGxlLXdhdGNoZXIuc2ggJgoKVEFSR0VUX1VSTD0iaHR0cHM6Ly9jcHMtY3dzLmludGVsbGlzb3JlZC5jb20vIgoKd2hpbGUgdHJ1ZTsgZG8KICBybSAtcmYgfi8uY29uZmlnL2Nocm9taXVtL1NpbmdsZXRvbiogMj4vZGV2L251bGwgfHwgdHJ1ZQogIGNocm9taXVtIC0td2luZG93LXBvc2l0aW9uPTAsMzggLS1zdGFydC1tYXhpbWl6ZWQgXAogICAgLS1ub2VycmRpYWxvZ3MgLS1kaXNhYmxlLWluZm9iYXJzIC0tZGlzYWJsZS1zZXNzaW9uLWNyYXNoZWQtYnViYmxlIFwKICAgIC0tZm9yY2UtZGFyay1tb2RlIC0tZW5hYmxlLWZlYXR1cmVzPVdlYlVJRGFya01vZGUgXAogICAgIiR7VEFSR0VUX1VSTH0iICYKICBDSFJPTUVfUElEPSQhCgogIHNsZWVwIDEKICBXSUQ9JCh3bWN0cmwgLWwgMj4vZGV2L251bGwgfCBhd2sgJy9TYW5jdHVhcnl8Q29yZVBvaW50fENocm9taXVtfGNwcy1jd3MvIHtwcmludCAkMTsgZXhpdH0nKQogIGlmIFsgLW4gIiRXSUQiIF07IHRoZW4KICAgIHdtY3RybCAtaSAtciAiJFdJRCIgLWIgYWRkLG1heGltaXplZF92ZXJ0LG1heGltaXplZF9ob3J6IDI+L2Rldi9udWxsIHx8IHRydWUKICBmaQoKICB3YWl0ICIkQ0hST01FX1BJRCIgfHwgdHJ1ZQogIFRBUkdFVF9VUkw9Imh0dHBzOi8vY3BzLWN3cy5pbnRlbGxpc29yZWQuY29tLyIKICBzbGVlcCAxCmRvbmUK"

def ensure_release_sync(name: str, ip: str):
    cmd = """
curl -fsS --max-time 8 "https://cps-cws.intellisored.com/static/iu_release/iu-pull-release.sh" -o /usr/local/sbin/iu-pull-release.sh && chmod +x /usr/local/sbin/iu-pull-release.sh && /usr/local/sbin/iu-pull-release.sh
"""
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=4", f"root@{ip}", cmd], capture_output=True, text=True, timeout=25)

def is_node_in_maintenance(hostname: str) -> bool:
    try:
        import urllib.request
        url = f"http://127.0.0.1:5050/api/v1/maintenance_state?host={hostname.lower()}"
        with urllib.request.urlopen(url, timeout=3) as r:
            data = json.loads(r.read().decode())
            return bool(data.get("locked"))
    except Exception:
        return False

def queue_update_until_reboot(name: str, ip: str, tier: str):
    q_cmd = """
mkdir -p /var/lib/iu-os
date -Iseconds > /var/lib/iu-os/PENDING_UPDATE
cat <<'BOOT_UNIT' > /etc/systemd/system/iu-boot-apply.service
[Unit]
Description=IU-OS Apply Queued Maintenance Updates on Reboot
Before=getty@tty1.service

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'rm -f /var/lib/iu-os/PENDING_UPDATE; /usr/local/bin/iu-dualscreen.sh || true'

[Install]
WantedBy=multi-user.target
BOOT_UNIT
systemctl daemon-reload >/dev/null 2>&1 || true
systemctl enable iu-boot-apply.service >/dev/null 2>&1 || true
"""
    try:
        subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=4", f"root@{ip}", q_cmd], capture_output=True, text=True, timeout=15)
        return (name, ip, tier, True, "QUEUED_FOR_REBOOT")
    except Exception as e:
        return (name, ip, tier, False, str(e))

def sync_laptop(name, ip):
    cmd = f"""
export DEBIAN_FRONTEND=noninteractive

# 1. Geofence fix
if grep -q "H3601P_105B" /usr/local/sbin/iu-selfheal.sh 2>/dev/null; then
  sed -i 's/"\\$ACTIVE_SSID" != "H3601P_105B"/! echo "\\$ACTIVE_SSID" | grep -Eq "^(CPS.*|H3601P_.*)\\$"/' /usr/local/sbin/iu-selfheal.sh 2>/dev/null || true
fi
rm -f /var/lib/iu-os/HARD_LOCK /var/lib/iu-os/SCORCHED 2>/dev/null || true


if ! dpkg -s fonts-noto-color-emoji >/dev/null 2>&1; then
  apt-get install -y -qq fonts-noto-color-emoji fonts-font-awesome >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true
fi

# 2. RustDesk package & config

if ! dpkg -s fonts-noto-color-emoji >/dev/null 2>&1; then
  apt-get install -y -qq fonts-noto-color-emoji fonts-font-awesome >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true
fi

if ! command -v rustdesk >/dev/null 2>&1; then
  curl -fsSL https://cps-cws.intellisored.com/static/rustdesk.deb -o /tmp/rustdesk.deb
  apt-get install -y -qq /tmp/rustdesk.deb || apt-get install -f -y -qq
  rm -f /tmp/rustdesk.deb
fi

mkdir -p /root/.config/rustdesk /home/iu_seat/.config/rustdesk
if [ ! -f /root/.config/rustdesk/RustDesk2.toml ] || ! grep -q "{C2_IP}" /root/.config/rustdesk/RustDesk2.toml; then
  cat << 'TOML' > /root/.config/rustdesk/RustDesk2.toml
rendezvous_server = '{C2_IP}:21116'
nat_type = 1
serial = 0
unlock_pin = ''
trusted_devices = ''

[options]
custom-rendezvous-server = '{C2_IP}'
relay-server = '{C2_IP}'
key = '{C2_KEY}'
verification-method = 'use-permanent-password'
allow-linux-headless = 'Y'
allow-remote-config-modification = 'Y'
TOML
  cp /root/.config/rustdesk/RustDesk2.toml /home/iu_seat/.config/rustdesk/RustDesk2.toml
  chown -R iu_seat:iu_seat /home/iu_seat/.config/rustdesk
  systemctl restart rustdesk.service 2>/dev/null || true
  sleep 2
fi

rustdesk --password {LAP_PASSWORD} >/dev/null 2>&1 || true

# 3. Clean Taskbar (EEFEFEE:PP)
TINT2_CFG="/etc/xdg/tint2/tint2rc"
if [ -f "$TINT2_CFG" ] && grep -qE "button_text =  🔍|button_text =  🖥️" "$TINT2_CFG"; then
  python3 - <<'PY_TINT' 2>/dev/null || true
import re
p = "/etc/xdg/tint2/tint2rc"
with open(p, encoding="utf-8", errors="ignore") as f:
    c = f.read()
c = re.sub(r"panel_items\s*=\s*EEFEFEE:P+", "panel_items = EEFEFEE:PP", c)
c = re.sub(r"button\s*=\s*new\s*\nbutton_text\s*=\s*[^\n]*(?:🔍|🖥)[^\n]*\n.*?(?=button\s*=|\Z)", "", c, flags=re.DOTALL)
with open(p, "w", encoding="utf-8") as f:
    f.write(c)
PY_TINT
  killall -SIGUSR1 tint2 2>/dev/null || true
fi

# 4. Openbox and full browser mode
if [ -f /home/iu_seat/.xinitrc ] && grep -q -- "--app=" /home/iu_seat/.xinitrc; then
  echo '{LAPTOP_B64_RC}' | base64 -d > /etc/xdg/openbox/rc.xml
  echo '{LAPTOP_B64_XINIT}' | base64 -d > /home/iu_seat/.xinitrc
  chmod +x /home/iu_seat/.xinitrc
  chown iu_seat:iu_seat /home/iu_seat/.xinitrc
  systemctl restart getty@tty1.service 2>/dev/null || true
fi

R_ID=$(timeout 3 rustdesk --get-id 2>/dev/null || echo "")
echo "ID=$R_ID"
"""
    try:
        proc = subprocess.run([
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=4",
            f"root@{ip}", cmd
        ], capture_output=True, text=True, timeout=20)
        out = proc.stdout.strip()
        rid = ""
        for line in out.splitlines():
            if line.startswith("ID="):
                rid = line.split("ID=")[1].strip()
        return (name, ip, "LAPTOP", True, rid)
    except Exception as e:
        return (name, ip, "LAPTOP", False, str(e))

def sync_desktop(name, ip):
    cmd = f"""
export DEBIAN_FRONTEND=noninteractive


if ! dpkg -s fonts-noto-color-emoji >/dev/null 2>&1; then
  apt-get install -y -qq fonts-noto-color-emoji fonts-font-awesome >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true
fi

if ! command -v rustdesk >/dev/null 2>&1; then
  curl -fsSL https://cps-cws.intellisored.com/static/rustdesk.deb -o /tmp/rustdesk.deb
  apt-get install -y -qq /tmp/rustdesk.deb || apt-get install -f -y -qq
  rm -f /tmp/rustdesk.deb
fi

mkdir -p /root/.config/rustdesk /home/iu_seat/.config/rustdesk
if [ ! -f /root/.config/rustdesk/RustDesk2.toml ] || ! grep -q "{C2_IP}" /root/.config/rustdesk/RustDesk2.toml; then
  cat << 'TOML' > /root/.config/rustdesk/RustDesk2.toml
rendezvous_server = '{C2_IP}:21116'
nat_type = 1
serial = 0
unlock_pin = ''
trusted_devices = ''

[options]
custom-rendezvous-server = '{C2_IP}'
relay-server = '{C2_IP}'
key = '{C2_KEY}'
verification-method = 'use-permanent-password'
allow-linux-headless = 'Y'
allow-remote-config-modification = 'Y'
TOML
  cp /root/.config/rustdesk/RustDesk2.toml /home/iu_seat/.config/rustdesk/RustDesk2.toml
  chown -R iu_seat:iu_seat /home/iu_seat/.config/rustdesk
  systemctl restart rustdesk.service 2>/dev/null || true
  sleep 2
fi

rustdesk --password {DESK_PASSWORD} >/dev/null 2>&1 || true

# Allow incoming from internal network & Tailscale
ufw allow from 100.64.0.0/10 to any port 21118 >/dev/null 2>&1 || true
ufw allow from 100.64.0.0/10 to any port 21116 >/dev/null 2>&1 || true
ufw allow from 192.168.10.0/24 to any port 21118 >/dev/null 2>&1 || true
ufw allow from 192.168.10.0/24 to any port 21116 >/dev/null 2>&1 || true

R_ID=$(timeout 3 rustdesk --get-id 2>/dev/null || echo "")
echo "ID=$R_ID"
"""
    try:
        proc = subprocess.run([
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=4",
            f"root@{ip}", cmd
        ], capture_output=True, text=True, timeout=20)
        out = proc.stdout.strip()
        rid = ""
        for line in out.splitlines():
            if line.startswith("ID="):
                rid = line.split("ID=")[1].strip()
        return (name, ip, "DESKTOP", True, rid)
    except Exception as e:
        return (name, ip, "DESKTOP", False, str(e))

def run_fleet_sync():
    try:
        ts_out = subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
        peers = json.loads(ts_out).get("Peer", {})
    except Exception:
        return

    active_nodes = []
    for k, p in peers.items():
        h = p.get("HostName", "")
        if h.lower().startswith("cwps-iu-") and p.get("Online", False):
            ips = p.get("TailscaleIPs", [])
            if ips:
                is_lap = "lap" in h.lower()
                active_nodes.append((h, ips[0], is_lap))

    if not active_nodes:
        return

    mapping = {}
    if os.path.exists(MAP_FILE):
        try:
            with open(MAP_FILE) as f:
                mapping = json.load(f)
        except Exception:
            mapping = {}

    changed = False
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = []
        for h, ip, is_lap in active_nodes:
            tier_lbl = "LAPTOP" if is_lap else "DESKTOP"
            ensure_release_sync(h, ip)
            if not is_node_in_maintenance(h):
                futures.append(ex.submit(queue_update_until_reboot, h, ip, tier_lbl))
            elif is_lap:
                futures.append(ex.submit(sync_laptop, h, ip))
            else:
                futures.append(ex.submit(sync_desktop, h, ip))

        for f in futures:
            name, ip, tier, ok, rid = f.result()
            if ok and rid:
                if name not in mapping or mapping[name].get("rustdesk_id") != rid:
                    mapping[name] = {"ip": ip, "tier": tier, "rustdesk_id": rid}
                    changed = True

    if changed:
        with open(MAP_FILE, "w") as f:
            json.dump(mapping, f, indent=2)
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Fleet map synchronized: {len(mapping)} verified endpoints.")

if __name__ == "__main__":
    print("[*] Starting IU Autonomous Fleet Synchronizer daemon...")
    run_fleet_sync()
    while True:
        time.sleep(120)
        run_fleet_sync()
