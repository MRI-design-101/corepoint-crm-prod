#!/usr/bin/env bash
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <director_tailscale_ip_or_hostname>"
  exit 1
fi

TARGET="$1"
C2_IP="139.84.242.215"
C2_KEY="fb4gDbTrM5VLty4w5Zy3NfdGv2QrKo+7no1PBQVo42c="
DESK_PASSWORD="IU_Desk_View2026!"
LAP_PASSWORD="IU_Lap_Director2026!"
DIRECTOR_PASSWORD="IU_Director_Root2026!"

MAP_FILE="/opt/rustdesk-server/fleet_mapping.json"
if [ ! -f "$MAP_FILE" ]; then
  echo "[!] Fleet mapping file not found on C2."
  exit 1
fi

echo "[*] Provisioning Director Workstation: $TARGET..."

ssh -o BatchMode=yes -o StrictHostKeyChecking=no "root@$TARGET" "
export DEBIAN_FRONTEND=noninteractive
if ! command -v rustdesk >/dev/null 2>&1; then
  curl -fsSL https://cps-cws.intellisored.com/static/rustdesk.deb -o /tmp/rustdesk.deb
  apt-get install -y -qq /tmp/rustdesk.deb || apt-get install -f -y -qq
  rm -f /tmp/rustdesk.deb
fi

if ! command -v zenity >/dev/null 2>&1; then
  apt-get install -y -qq zenity || true
fi

mkdir -p /root/.config/rustdesk /home/iu_seat/.config/rustdesk /usr/local/bin

cat << 'TOML' > /root/.config/rustdesk/RustDesk2.toml
rendezvous_server = '$C2_IP:21116'
nat_type = 1
serial = 0
unlock_pin = ''
trusted_devices = ''

[options]
custom-rendezvous-server = '$C2_IP'
relay-server = '$C2_IP'
key = '$C2_KEY'
verification-method = 'use-permanent-password'
allow-linux-headless = 'Y'
allow-remote-config-modification = 'Y'
TOML

cp /root/.config/rustdesk/RustDesk2.toml /home/iu_seat/.config/rustdesk/RustDesk2.toml
chown -R iu_seat:iu_seat /home/iu_seat/.config/rustdesk

systemctl daemon-reload
systemctl enable --now rustdesk.service
systemctl restart rustdesk.service
sleep 2

# Set Director password (Root only access)
rustdesk --password $DIRECTOR_PASSWORD >/dev/null 2>&1 || true

# Block ALL incoming connections from any fleet desktop or laptop (Only C2 and A-BEAST allowed)
ufw allow from 100.124.218.27 to any port 21118 >/dev/null 2>&1 || true
ufw allow from 100.104.70.126 to any port 21118 >/dev/null 2>&1 || true
ufw deny from 100.64.0.0/10 to any port 21118 >/dev/null 2>&1 || true
ufw deny from 192.168.10.0/24 to any port 21118 >/dev/null 2>&1 || true
"

# Copy Director master picker script
python3 - << PY_EOF
import json, subprocess

with open("$MAP_FILE") as f:
    mapping = json.load(f)

entries = []
for name, data in sorted(mapping.items(), key=lambda x: (x[1]["tier"], x[0])):
    tier = data["tier"]
    clean_name = name.replace("cWPs-IU-Desk-", "DESK: ").replace("cWPs-IU-Lap-", "LAPTOP: ")
    pwd = "$DESK_PASSWORD" if tier == "DESKTOP" else "$LAP_PASSWORD"
    entries.append(f"{tier}|{clean_name}|{data['rustdesk_id']}|{data['ip']}|{pwd}")

script_content = f'''#!/usr/bin/env bash
export DISPLAY=:0

FLEET_LIST=(
{chr(10).join(f'  "{e}"' for e in entries)}
)

ITEMS=()
for entry in "${{FLEET_LIST[@]}}"; do
  IFS='|' read -r tier name id ip pwd <<< "$entry"
  ITEMS+=("$tier" "$name" "$id" "$ip")
done

SELECTED=$(zenity --list \\
  --title="Director Command Center - Complete Fleet Visibility" \\
  --text="Select any Desktop or Laptop to view / monitor live:" \\
  --column="Tier" --column="Endpoint" --column="RustDesk ID" --column="IP" \\
  "${{ITEMS[@]}}" \\
  --height=550 --width=680 2>/dev/null)

if [ -n "$SELECTED" ]; then
  for entry in "${{FLEET_LIST[@]}}"; do
    IFS='|' read -r tier name id ip pwd <<< "$entry"
    if [ "$name" = "$SELECTED" ]; then
      echo -n "$pwd" | xclip -selection clipboard 2>/dev/null || true
      rustdesk --connect "$id" &
      break
    fi
  done
fi
'''

with open("/tmp/director_picker.sh", "w") as f:
    f.write(script_content)
PY_EOF

scp -o BatchMode=yes -o StrictHostKeyChecking=no /tmp/director_picker.sh "root@$TARGET:/usr/local/bin/iu-director-fleet.sh"
ssh -o BatchMode=yes -o StrictHostKeyChecking=no "root@$TARGET" "
chmod +x /usr/local/bin/iu-director-fleet.sh
TINT2_CFG='/etc/xdg/tint2/tint2rc'
if [ -f \"\$TINT2_CFG\" ]; then
  python3 -c '
p = \"/etc/xdg/tint2/tint2rc\"
try:
    with open(p) as f:
        c = f.read()
    if \"👑 Fleet Viewer\" not in c:
        btn = \"\"\"button = new
button_text =  👑 Fleet Viewer 
button_tooltip = View Any Desktop or Laptop
button_lclick_command = su - iu_seat -c \"DISPLAY=:0 /usr/local/bin/iu-director-fleet.sh &\"
button_font = Sans Bold 10
button_font_color = #06d6a0 100
button_background_id = 2
button_padding = 6 2

\"\"\"
        c = c.replace(\"button = new\\nbutton_text =  ↻\", btn + \"button = new\\nbutton_text =  ↻\")
        with open(p, \"w\") as f:
            f.write(c)
except Exception:
    pass
'
  killall -SIGUSR1 tint2 2>/dev/null || true
fi
"

echo "[+] Director Workstation $TARGET successfully configured with complete fleet visibility & anti-snoop lockdown."
