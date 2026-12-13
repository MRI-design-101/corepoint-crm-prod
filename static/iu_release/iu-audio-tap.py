#!/usr/bin/env python3
import http.server
import os
import pwd
import socketserver
import subprocess

PORT = 6081

def get_seat_env():
    pw = pwd.getpwnam("iu_seat")
    env = os.environ.copy()
    env["HOME"] = pw.pw_dir
    env["USER"] = "iu_seat"
    env["XDG_RUNTIME_DIR"] = f"/run/user/{pw.pw_uid}"
    return pw.pw_uid, pw.pw_gid, env

class OnDemandAudioHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if not self.path.startswith("/stream.ogg"):
            self.send_response(404)
            self.end_headers()
            return

        uid, gid, env = get_seat_env()
        cmd = [
            "/usr/bin/ffmpeg",
            "-hide_banner", "-loglevel", "error",
            "-f", "pulse", "-i", "@DEFAULT_MONITOR@",
            "-ac", "1", "-ar", "24000",
            "-c:a", "libopus", "-b:a", "32k", "-application", "lowdelay",
            "-f", "ogg", "pipe:1"
        ]

        def demote():
            os.setgid(gid)
            os.setuid(uid)

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            preexec_fn=demote,
            bufsize=0
        )

        self.send_response(200)
        self.send_header("Content-Type", "audio/ogg")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Connection", "close")
        self.end_headers()

        try:
            while True:
                chunk = proc.stdout.read(2048)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), OnDemandAudioHandler)
    srv.serve_forever()
