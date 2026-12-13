import os
import time
import socket
import sqlite3
import subprocess
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRIMARY_URL = os.environ.get("CRM_TELEMETRY_PRIMARY", "https://cps-cws.intellisored.com/api/v1/telemetry/ingest")
FALLBACK_URL = os.environ.get("CRM_TELEMETRY_FALLBACK", "http://100.124.218.27/api/v1/telemetry/ingest")
BUFFER_DB = "/var/lib/iu_telemetry/buffer.db"
MAX_BUFFER_ROWS = 10000


def get_primary_mac() -> str:
    net_dir = "/sys/class/net"
    for iface in sorted(os.listdir(net_dir)):
        if iface == "lo" or iface.startswith(("tailscale", "docker", "br-", "veth")):
            continue
        addr_file = os.path.join(net_dir, iface, "address")
        if os.path.exists(addr_file):
            try:
                mac = open(addr_file).read().strip().lower()
                if mac and mac != "00:00:00:00:00:00":
                    return mac
            except Exception:
                pass
    return ""


def detect_station_faults(cpu: float, ram: float, disk: float) -> list[str]:
    faults = []
    if disk >= 95.0:
        faults.append(f"CRITICAL DISK FULL ({disk}%) - PURGE REQUIRED")
    elif disk >= 85.0:
        faults.append(f"HIGH DISK USAGE ({disk}%)")
    if ram >= 95.0:
        faults.append(f"CRITICAL RAM EXHAUSTION ({ram}%)")
    if cpu >= 92.0:
        faults.append(f"SUSTAINED HIGH CPU ({cpu}%)")
    if os.path.exists("/var/lib/iu-os/HARD_LOCK"):
        faults.append("SECURITY HARD_LOCK TRIGGERED ON WORKSTATION")
    try:
        out = subprocess.check_output(
            ["systemctl", "--type=service", "--failed", "--no-legend", "--plain"], text=True, timeout=2
        ).strip()
        if out:
            units = [line.split()[0] for line in out.splitlines() if line.strip()]
            if units:
                faults.append("FAILED SERVICES: " + ", ".join(units[:4]))
    except Exception:
        pass
    try:
        x_up = subprocess.run(["pgrep", "-x", "Xorg"], stdout=subprocess.DEVNULL).returncode == 0
        if not x_up:
            faults.append("X11 DISPLAY SERVER OFFLINE")
    except Exception:
        pass
    return faults


def get_tailscale_ip() -> str:
    try:
        out = subprocess.check_output(["tailscale", "ip", "-4"], text=True, timeout=2).strip()
        if out:
            return out.splitlines()[0].strip()
    except Exception:
        pass
    return ""


def get_board_serial() -> str:
    for p in ("/sys/class/dmi/id/product_serial", "/sys/class/dmi/id/board_serial"):
        try:
            if os.path.exists(p):
                val = open(p).read().strip()
                if val and val.lower() not in ("none", "default string", "to be filled by o.e.m."):
                    return val
        except Exception:
            pass
    return socket.gethostname().split("-")[-1].upper()



def _run_seat_audio(cmd_str: str) -> str:
    import pwd
    try:
        uid = pwd.getpwnam("iu_seat").pw_uid
        full = f"su -s /bin/bash iu_seat -c 'export XDG_RUNTIME_DIR=/run/user/{uid}; {cmd_str}'"
    except Exception:
        full = cmd_str
    r = subprocess.run(["bash", "-c", full], capture_output=True, text=True, timeout=4)
    return (r.stdout or "").strip()

def get_audio_state() -> dict:
    import re
    spk_vol, spk_mute, mic_vol, mic_mute = 85, False, 85, False
    out = _run_seat_audio("pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null; echo ---; pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null; echo ---; pactl get-source-volume @DEFAULT_SOURCE@ 2>/dev/null; echo ---; pactl get-source-mute @DEFAULT_SOURCE@ 2>/dev/null")
    parts = out.split("---")
    if len(parts) == 4 and "%" in parts[0]:
        m1 = re.search(r"(\d+)%", parts[0])
        m2 = re.search(r"(\d+)%", parts[2])
        if m1: spk_vol = min(150, int(m1.group(1)))
        if m2: mic_vol = min(150, int(m2.group(1)))
        spk_mute = "yes" in parts[1].lower()
        mic_mute = "yes" in parts[3].lower()
    else:
        a_out = subprocess.run(["amixer", "get", "Master"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"\[(\d+)%\]", a_out)
        if m: spk_vol = int(m.group(1))
        spk_mute = "[off]" in a_out.lower()
    return {"speaker": spk_vol, "speaker_muted": spk_mute, "mic": mic_vol, "mic_muted": mic_mute}

def set_audio_state(payload: dict) -> dict:
    cmds = []
    if "speaker" in payload:
        v = max(0, min(120, int(payload["speaker"])))
        cmds.append(f"pactl set-sink-volume @DEFAULT_SINK@ {v}% 2>/dev/null || true")
        subprocess.run(["amixer", "-q", "sset", "Master", f"{min(100, v)}%"], check=False, timeout=2)
    if "speaker_muted" in payload:
        m = "1" if payload["speaker_muted"] else "0"
        cmds.append(f"pactl set-sink-mute @DEFAULT_SINK@ {m} 2>/dev/null || true")
        subprocess.run(["amixer", "-q", "sset", "Master", "mute" if m == "1" else "unmute"], check=False, timeout=2)
    if "mic" in payload:
        v = max(0, min(120, int(payload["mic"])))
        cmds.append(f"pactl set-source-volume @DEFAULT_SOURCE@ {v}% 2>/dev/null || true")
        subprocess.run(["amixer", "-q", "sset", "Capture", f"{min(100, v)}%"], check=False, timeout=2)
    if "mic_muted" in payload:
        m = "1" if payload["mic_muted"] else "0"
        cmds.append(f"pactl set-source-mute @DEFAULT_SOURCE@ {m} 2>/dev/null || true")
        subprocess.run(["amixer", "-q", "sset", "Capture", "nocap" if m == "1" else "cap"], check=False, timeout=2)
    if cmds:
        _run_seat_audio("; ".join(cmds))
    return get_audio_state()

class LocalIdentityHandler(BaseHTTPRequestHandler):

    def do_POST(self):
        if self.path.startswith("/audio"):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                payload = {}
            body = json.dumps(set_audio_state(payload)).encode()
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self._send_cors()
        self.end_headers()

    def log_message(self, format, *args):
        return

    def _send_cors(self, code=200):
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Type", "application/json")
        self.end_headers()

    def do_OPTIONS(self):
        self._send_cors(204)

    def do_GET(self):
        if self.path.startswith("/audio"):
            body = json.dumps(get_audio_state()).encode()
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/identity"):
            self._send_cors(200)
            payload = {
                "hostname": socket.gethostname(),
                "serial": get_board_serial(),
                "tailscale_ip": get_tailscale_ip(),
                "seat_user": detect_desktop_user(),
            }
            self.wfile.write(json.dumps(payload).encode("utf-8"))
        else:
            self._send_cors(404)
            self.wfile.write(b'{"error":"not_found"}')


def start_identity_server() -> None:
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", 8765), LocalIdentityHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
    except Exception:
        pass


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
    time.sleep(0.3)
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
    return "iu_seat"


def get_x11_env() -> dict:
    env = os.environ.copy()
    env["DISPLAY"] = ":0"
    for candidate in ("/home/iu_seat/.Xauthority",):
        if os.path.exists(candidate):
            env["XAUTHORITY"] = candidate
            return env
    try:
        for fn in os.listdir("/tmp"):
            if fn.startswith("serverauth."):
                env["XAUTHORITY"] = os.path.join("/tmp", fn)
                return env
    except Exception:
        pass
    return env


def get_active_window_and_idle() -> tuple[str, int]:
    env = get_x11_env()
    win_title = ""
    idle_sec = 0
    try:
        win_title = subprocess.check_output(
            ["xdotool", "getactivewindow", "getwindowname"],
            env=env, text=True, stderr=subprocess.DEVNULL, timeout=2
        ).strip()
    except Exception:
        try:
            wid = subprocess.check_output(
                ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
                env=env, text=True, stderr=subprocess.DEVNULL, timeout=2
            ).strip().split()[-1]
            if wid and wid != "0x0":
                out = subprocess.check_output(
                    ["xprop", "-id", wid, "WM_NAME"],
                    env=env, text=True, stderr=subprocess.DEVNULL, timeout=2
                ).strip()
                if "=" in out:
                    win_title = out.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass
    try:
        ms = int(subprocess.check_output(
            ["xprintidle"], env=env, text=True, stderr=subprocess.DEVNULL, timeout=2
        ).strip())
        idle_sec = max(0, ms // 1000)
    except Exception:
        pass
    return win_title[:240], idle_sec


def run_loop() -> None:
    init_buffer()
    start_identity_server()
    last_win = ""
    while True:
        win_title, idle_sec = get_active_window_and_idle()
        ts_ip = get_tailscale_ip()
        cpu_v = read_cpu_percent()
        ram_v = read_ram_percent()
        disk_v = read_disk_percent()
        payload = {
            "hostname": socket.gethostname(),
            "tailscale_ip": ts_ip,
            "mac_addr": get_primary_mac(),
            "active_user": detect_desktop_user(),
            "active_window": win_title,
            "window_changed": bool(win_title and win_title != last_win),
            "idle_seconds": idle_sec,
            "cpu_load": cpu_v,
            "ram_usage": ram_v,
            "disk_usage": disk_v,
            "nic_speed_mbps": read_nic_speed_mbps(),
            "gateway_ping_ms": read_gateway_ping_ms(),
            "faults": detect_station_faults(cpu_v, ram_v, disk_v),
        }
        if win_title:
            last_win = win_title
        payload_str = json.dumps(payload)
        if post_json(payload_str):
            flush_buffer()
        else:
            queue_payload(payload_str)
        time.sleep(20)


if __name__ == "__main__":
    run_loop()
