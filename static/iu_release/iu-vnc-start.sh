#!/usr/bin/env python3
import os, re, signal, subprocess, sys, time

def find_xauth():
    try:
        out = subprocess.check_output(["ps", "-ef"], text=True)
        for line in out.splitlines():
            if "Xorg" in line and "-auth" in line:
                m = re.search(r"-auth\s+(\S+)", line)
                if m and os.path.exists(m.group(1)):
                    return m.group(1)
    except Exception:
        pass
    for p in ("/home/iu_seat/.Xauthority",):
        if os.path.exists(p):
            return p
    return ""

env = os.environ.copy()
xauth = find_xauth()
if xauth:
    env["XAUTHORITY"] = xauth

vnc = subprocess.Popen(
    [
        "/usr/bin/x11vnc", "-display", ":0", "-localhost", "-forever", "-shared",
        "-rfbport", "5900", "-noshm", "-noxdamage", "-noxfixes",
        "-wait", "50", "-defer", "50", "-no6", "-nopw", "-quiet"
    ],
    env=env
)
time.sleep(0.6)
ws = subprocess.Popen(["/usr/bin/websockify", "0.0.0.0:6080", "127.0.0.1:5900"])

def shutdown(*_):
    for p in (ws, vnc):
        try:
            p.terminate()
        except Exception:
            pass
    time.sleep(0.3)
    for p in (ws, vnc):
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass
    sys.exit(0)

signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT, shutdown)

while True:
    if vnc.poll() is not None or ws.poll() is not None:
        shutdown()
    time.sleep(1)
