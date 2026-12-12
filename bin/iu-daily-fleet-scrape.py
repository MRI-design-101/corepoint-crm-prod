#!/usr/bin/env python3
import argparse, datetime, json, os, subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OUT_BASE = Path("/var/log/iu-fleet-audit")
MAP_FILE = Path("/opt/rustdesk-server/fleet_mapping.json")

# Fallback static operator map (override or extend from CRM DB once inspected)
USER_MAP = {
    "cwps-iu-lap-r90l7vcg": "Saafiyah Abrahams",
    "cwps-iu-lap-5cg52120g5": "Intisar Gabier",
    "cwps-iu-lap-r90k3lqr": "Aneeqah Johnson",
    "cwps-iu-lap-pc0b3c1a": "Darren Ohlsson",
    "cwps-iu-lap-r90l7vaw": "Fadia Sassman",
    "cwps-iu-lap-5cg7401y64": "Taryn Robyn Bloys",
    "cwps-iu-lap-5cg71130tq": "Leethan Dlabhleli",
    "cwps-iu-lap-r90l7vcr": "Management Reserve",
}

def get_online_nodes(target_filter=None):
    raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
    peers = json.loads(raw).get("Peer", {})
    nodes = []
    for p in peers.values():
        h = p.get("HostName", "")
        if not h.lower().startswith("cwps-iu-") or not p.get("Online", False):
            continue
        ips = p.get("TailscaleIPs", [])
        if not ips:
            continue
        if target_filter and target_filter.lower() not in (h.lower(), ips[0]):
            continue
        user = USER_MAP.get(h.lower(), h)
        nodes.append((h, ips[0], user))
    return nodes

def scrape_node(node, out_dir, grab_screen=False):
    host, ip, user = node
    safe_user = "".join(c if c.isalnum() or c in "._-" else "_" for c in user)
    user_dir = out_dir / safe_user
    user_dir.mkdir(parents=True, exist_ok=True)

    remote_cmd = r"""
echo "=== HOST: $(hostname -s) | TIME: $(date -Is) ==="
echo "--- UPTIME & WHO ---"
uptime; who
echo "--- ACTIVE WINDOWS ---"
DISPLAY=:0 XAUTHORITY=$(ls /home/*/.Xauthority /run/user/*/gdm/Xauthority /tmp/serverauth.* 2>/dev/null | head -n1) wmctrl -l 2>/dev/null || true
echo "--- CHROMIUM / APP PROCESSES ---"
ps -eo pid,etime,cmd | grep -iE "chromium|libreoffice|rustdesk" | grep -v grep | head -n 25
echo "--- TODAY JOURNAL (AUTH / SYSTEM / ERRORS) ---"
journalctl --since today --no-pager -p 0..5 2>/dev/null | tail -n 120
"""
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no", f"root@{ip}", remote_cmd],
            capture_output=True, text=True, timeout=20
        )
        log_file = user_dir / f"{host}_{ip}.log"
        log_file.write_text(proc.stdout or proc.stderr or "NO_OUTPUT")

        screen_status = "skipped"
        if grab_screen:
            img_path = user_dir / f"{host}_screen.png"
            snap_cmd = (
                "export DISPLAY=:0; "
                "export XAUTHORITY=$(ls /home/*/.Xauthority /run/user/*/gdm/Xauthority /tmp/serverauth.* 2>/dev/null | head -n1); "
                "if command -v scrot >/dev/null 2>&1; then scrot -o /tmp/iu_snap.png && cat /tmp/iu_snap.png && rm -f /tmp/iu_snap.png; "
                "elif command -v import >/dev/null 2>&1; then import -window root png:-; fi"
            )
            sp = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no", f"root@{ip}", snap_cmd],
                capture_output=True, timeout=15
            )
            if sp.stdout:
                img_path.write_bytes(sp.stdout)
                screen_status = str(img_path)
            else:
                screen_status = "no_scrot_or_import"

        return {"host": host, "ip": ip, "user": user, "ok": True, "log": str(log_file), "screen": screen_status}
    except Exception as e:
        return {"host": host, "ip": ip, "user": user, "ok": False, "error": str(e)}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", help="Single hostname or Tailscale IP to scrape")
    ap.add_argument("--screen", action="store_true", help="Also capture live X11 screenshot")
    args = ap.parse_args()

    day = datetime.date.today().isoformat()
    out_dir = OUT_BASE / day
    out_dir.mkdir(parents=True, exist_ok=True)

    nodes = get_online_nodes(args.target)
    results = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(lambda n: scrape_node(n, out_dir, args.screen), nodes):
            results.append(res)

    summary_file = out_dir / "summary_by_user.json"
    summary_file.write_text(json.dumps(results, indent=2))
    print(f"Scraped {len(results)} node(s) -> {out_dir}")
    for r in results:
        status = "OK" if r["ok"] else f"ERR: {r.get('error')}"
        print(f"  [{r['user']:<24}] {r['host']:<26} ({r['ip']}) -> {status}")

if __name__ == "__main__":
    main()
