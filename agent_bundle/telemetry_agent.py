import os
import time
import socket
import sqlite3
import subprocess
import json
import urllib.request

PRIMARY_URL = os.environ.get("CRM_TELEMETRY_PRIMARY", "http://100.124.218.27/api/v1/telemetry/ingest")
FALLBACK_URL = os.environ.get("CRM_TELEMETRY_FALLBACK", "http://139.84.242.215/api/v1/telemetry/ingest")
BUFFER_DB = "/var/lib/iu_telemetry/buffer.db"
MAX_BUFFER_ROWS = 10000


def init_buffer() -> None:
    os.makedirs(os.path.dirname(BUFFER_DB), exist_ok=True)
    with sqlite3.connect(BUFFER_DB) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payload TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )


def queue_payload(payload_str: str) -> None:
    with sqlite3.connect(BUFFER_DB) as conn:
        conn.execute(
            "INSERT INTO telemetry_queue (payload, created_at) VALUES (?, ?)",
            (payload_str, int(time.time())),
        )
        conn.execute(
            "DELETE FROM telemetry_queue WHERE id NOT IN "
            "(SELECT id FROM telemetry_queue ORDER BY id DESC LIMIT ?)",
            (MAX_BUFFER_ROWS,),
        )


def post_json(payload_str: str) -> bool:
    data = payload_str.encode("utf-8")
    for url in (PRIMARY_URL, FALLBACK_URL):
        if not url:
            continue
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            continue
    return False


def flush_buffer() -> None:
    with sqlite3.connect(BUFFER_DB) as conn:
        rows = conn.execute(
            "SELECT id, payload FROM telemetry_queue ORDER BY id ASC LIMIT 50"
        ).fetchall()
        if not rows:
            return
        sent_ids = []
        for row_id, payload_str in rows:
            if post_json(payload_str):
                sent_ids.append((row_id,))
            else:
                break
        if sent_ids:
            conn.executemany("DELETE FROM telemetry_queue WHERE id = ?", sent_ids)


def read_cpu_percent() -> float:
    def snap():
        with open("/proc/stat", "r") as f:
            parts = [float(x) for x in f.readline().split()[1:8]]
        return parts[3] + parts[4], sum(parts)

    idle1, total1 = snap()
    time.sleep(0.5)
    idle2, total2 = snap()
    diff = total2 - total1
    return round(100.0 * (1.0 - (idle2 - idle1) / diff), 1) if diff > 0 else 0.0


def read_ram_percent() -> float:
    mem = {}
    with open("/proc/meminfo", "r") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = float(v.strip().split()[0])
    total = mem.get("MemTotal", 1.0)
    avail = mem.get("MemAvailable", 0.0)
    return round(100.0 * (1.0 - avail / total), 1)


def read_disk_percent() -> float:
    st = os.statvfs("/")
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return round(100.0 * (1.0 - free / total), 1) if total > 0 else 0.0


def read_nic_speed_mbps() -> int:
    net_dir = "/sys/class/net"
    for iface in sorted(os.listdir(net_dir)):
        if iface == "lo" or iface.startswith(("wl", "tailscale", "docker", "br-", "veth")):
            continue
        speed_file = os.path.join(net_dir, iface, "speed")
        if os.path.exists(speed_file):
            try:
                with open(speed_file, "r") as f:
                    val = int(f.read().strip())
                return val if val > 0 else 0
            except Exception:
                return 0
    return 0


def read_gateway_ping_ms() -> float:
    try:
        route_out = subprocess.check_output(
            ["ip", "route", "show", "default"], text=True, timeout=3
        ).strip()
        parts = route_out.split()
        if "via" not in parts:
            return -1.0
        gw_ip = parts[parts.index("via") + 1]
        ping_out = subprocess.check_output(
            ["ping", "-c", "1", "-W", "1", gw_ip], text=True, timeout=3
        )
        for token in ping_out.split():
            if token.startswith("time="):
                return round(float(token.split("=")[1]), 2)
    except Exception:
        pass
    return -1.0


def detect_desktop_user() -> str:
    try:
        out = subprocess.check_output(["who"], text=True, timeout=2).strip()
        if out:
            return out.splitlines()[0].split()[0]
    except Exception:
        pass
    return "agent"


def run_loop() -> None:
    init_buffer()
    while True:
        payload_str = json.dumps({
            "hostname": socket.gethostname(),
            "active_user": detect_desktop_user(),
            "cpu_load": read_cpu_percent(),
            "ram_usage": read_ram_percent(),
            "disk_usage": read_disk_percent(),
            "nic_speed_mbps": read_nic_speed_mbps(),
            "gateway_ping_ms": read_gateway_ping_ms(),
        })
        if post_json(payload_str):
            flush_buffer()
        else:
            queue_payload(payload_str)
        time.sleep(60)


if __name__ == "__main__":
    run_loop()
