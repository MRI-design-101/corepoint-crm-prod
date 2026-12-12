#!/usr/bin/env python3
import json
import os
import re
import subprocess

MAP_PATH = "/opt/corepoint_crm/desk_rustdesk_map.json"

existing = {}
if os.path.exists(MAP_PATH):
    try:
        with open(MAP_PATH, "r") as f:
            existing = json.load(f)
    except Exception:
        existing = {}

ts_raw = subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=6)
ts_data = json.loads(ts_raw)

probe_cmd = (
    "rustdesk --get-id 2>/dev/null "
    "|| grep -hE '^id\\s*=' /home/iu_seat/.config/rustdesk/RustDesk.toml /root/.config/rustdesk/RustDesk.toml 2>/dev/null | head -n 1"
)

harvested = 0
for peer in ts_data.get("Peer", {}).values():
    host = peer.get("HostName", "")
    if not host.lower().startswith("cwps-iu-desk-"):
        continue
    ips = peer.get("TailscaleIPs", [])
    ip = ips[0] if ips else ""
    online = bool(peer.get("Online", False))
    key = host.lower()

    if not online or not ip:
        print(f"[SKIP] {host:<26} ({ip or 'no-ip'}) offline")
        continue

    try:
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
             "-o", "StrictHostKeyChecking=no", f"root@{ip}", probe_cmd],
            capture_output=True, text=True, timeout=8
        )
        m = re.search(r"(\d{7,12})", res.stdout)
        if m:
            rd_id = m.group(1)
            existing[key] = rd_id
            harvested += 1
            print(f"[OK]   {host:<26} ({ip}) -> RustDesk ID: {rd_id}")
        else:
            print(f"[WARN] {host:<26} ({ip}) -> No ID found (stdout={res.stdout.strip()!r})")
    except Exception as e:
        print(f"[ERR]  {host:<26} ({ip}) -> {e}")

with open(MAP_PATH, "w") as f:
    json.dump(existing, f, indent=2, sort_keys=True)

print(f"\nSaved {len(existing)} total RustDesk desktop IDs ({harvested} refreshed live) to {MAP_PATH}")
