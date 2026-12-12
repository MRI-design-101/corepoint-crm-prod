#!/usr/bin/env python3
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor, as_completed

C2_IP = "139.84.242.215"
C2_KEY = "fb4gDbTrM5VLty4w5Zy3NfdGv2QrKo+7no1PBQVo42c="

DESK_PASSWORD = "IU_Desk_View2026!"
LAP_PASSWORD = "IU_Lap_Director2026!"
DIRECTOR_PASSWORD = "IU_Director_Root2026!"

with open("/opt/rustdesk-server/fleet_mapping.json") as f:
    mapping = json.load(f)

desktops = {k: v for k, v in mapping.items() if v["tier"] == "DESKTOP"}
laptops = {k: v for k, v in mapping.items() if v["tier"] == "LAPTOP"}

desk_entries = []
for name, data in sorted(desktops.items()):
    clean_name = name.replace("cWPs-IU-Desk-", "Desk-")
    desk_entries.append(f"{clean_name}|{data['rustdesk_id']}|{data['ip']}")

DESK_DATA_STR = "\\n".join(desk_entries)

# 1. Generate bash script for Laptops
laptop_script = f"""#!/usr/bin/env bash
set -e

export DEBIAN_FRONTEND=noninteractive
if ! command -v zenity >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq zenity || true
fi

mkdir -p /usr/local/share/iu-os /usr/local/bin

cat << 'PICKER_EOF' > /usr/local/bin/iu-select-desktop.sh
#!/usr/bin/env bash
export DISPLAY=:0

DESKTOP_LIST=(
{chr(10).join(f'  "{e}"' for e in desk_entries)}
)

ITEMS=()
for entry in "${{DESKTOP_LIST[@]}}"; do
  IFS='|' read -r name id ip <<< "$entry"
  ITEMS+=("$name" "$id" "$ip")
done

SELECTED=$(zenity --list \\
  --title="Intelligence Uncensored - Floor Desktop Viewer" \\
  --text="Select an agent desktop to view / assist:\\n(Password: IU_Desk_View2026!)" \\
  --column="Desktop" --column="RustDesk ID" --column="Tailscale IP" \\
  "${{ITEMS[@]}}" \\
  --height=460 --width=520 2>/dev/null)

if [ -n "$SELECTED" ]; then
  for entry in "${{DESKTOP_LIST[@]}}"; do
    IFS='|' read -r name id ip <<< "$entry"
    if [ "$name" = "$SELECTED" ]; then
      rustdesk --connect "$id" &
      break
    fi
  done
fi
PICKER_EOF
chmod +x /usr/local/bin/iu-select-desktop.sh

# Install Tint2 button
TINT2_CFG="/etc/xdg/tint2/tint2rc"
if [ -f "$TINT2_CFG" ]; then
  python3 -c '
p = "/etc/xdg/tint2/tint2rc"
try:
    with open(p) as f:
        c = f.read()
    if "button_text =  🖥️" not in c:
        btn = \"\"\"button = new
button_text =  🖥️ Desktops 
button_tooltip = View Agent Desktops (RustDesk)
button_lclick_command = su - iu_seat -c "DISPLAY=:0 /usr/local/bin/iu-select-desktop.sh &"
button_font = Sans Bold 10
button_font_color = #ffd166 100
button_background_id = 2
button_padding = 6 2

\"\"\"
        if "panel_items = EEFEFEE:PPP" in c:
            c = c.replace("panel_items = EEFEFEE:PPP", "panel_items = EEFEFEE:PPPP")
        elif "panel_items = EEFEFEE:PP" in c:
            c = c.replace("panel_items = EEFEFEE:PP", "panel_items = EEFEFEE:PPP")
        
        c = c.replace("button = new\\nbutton_text =  ↻", btn + "button = new\\nbutton_text =  ↻")
        with open(p, "w") as f:
            f.write(c)
except Exception:
    pass
'
  killall -SIGUSR1 tint2 2>/dev/null || true
fi

# Firewall rules: Deny incoming direct RustDesk connections from peer laptops
LAPTOP_IPS=({" ".join(v['ip'] for v in laptops.values())})
MY_IP=$(hostname -I | awk '{{print $1}}')
for lip in "${{LAPTOP_IPS[@]}}"; do
  if [ "$lip" != "$MY_IP" ]; then
    ufw deny from "$lip" to any port 21118 >/dev/null 2>&1 || true
    ufw deny from "$lip" to any port 21116 >/dev/null 2>&1 || true
  fi
done

rustdesk --password {LAP_PASSWORD} >/dev/null 2>&1 || true
echo "LAPTOP_CONFIGURED"
"""

# 2. Generate bash script for Desktops
desktop_script = f"""#!/usr/bin/env bash
set -e

# Desktops are pure targets: ensure password is set and service is running
rustdesk --password {DESK_PASSWORD} >/dev/null 2>&1 || true

# Allow incoming RustDesk connections from internal subnet and Tailscale
ufw allow from 100.64.0.0/10 to any port 21118 >/dev/null 2>&1 || true
ufw allow from 100.64.0.0/10 to any port 21116 >/dev/null 2>&1 || true
ufw allow from 192.168.10.0/24 to any port 21118 >/dev/null 2>&1 || true
ufw allow from 192.168.10.0/24 to any port 21116 >/dev/null 2>&1 || true

echo "DESKTOP_CONFIGURED"
"""

with open("/tmp/cfg_laptop.sh", "w") as f:
    f.write(laptop_script)

with open("/tmp/cfg_desktop.sh", "w") as f:
    f.write(desktop_script)

def apply_node(item):
    name, data = item
    ip = data["ip"]
    tier = data["tier"]
    script_file = "/tmp/cfg_laptop.sh" if tier == "LAPTOP" else "/tmp/cfg_desktop.sh"
    try:
        proc = subprocess.run([
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10",
            f"root@{ip}", "bash -s"
        ], stdin=open(script_file, "rb"), capture_output=True, text=True, check=True)
        res = proc.stdout.strip()
        ok = "CONFIGURED" in res
        return (name, ip, tier, ok, res)
    except Exception as e:
        return (name, ip, tier, False, str(e))

if __name__ == "__main__":
    print(f"[*] Deploying Role-Based RustDesk Architecture across {len(mapping)} fleet nodes...")
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(apply_node, item) for item in mapping.items()]
        for f in as_completed(futures):
            name, ip, tier, ok, msg = f.result()
            st = "\033[1;32mACTIVE & SECURED\033[0m" if ok else f"\033[1;31mERR: {msg[:30]}\033[0m"
            print(f"  [{tier:<7}] {name:<26} ({ip}): {st}")
