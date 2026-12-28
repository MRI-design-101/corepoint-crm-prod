from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from flask import Blueprint, Response, jsonify

iu_layout_bp = Blueprint("iu_layout_bp", __name__)
LIVE_JSON = Path("/var/lib/iu-os/seat_layout_live.json")
BUILDER = "/usr/local/sbin/iu-seat-layout-build"


def _load_live(max_age_s: int = 120) -> dict:
    stale = (not LIVE_JSON.exists()) or ((time.time() - LIVE_JSON.stat().st_mtime) > max_age_s)
    if stale and Path(BUILDER).exists():
        try:
            subprocess.run([BUILDER], timeout=15, check=False, stdin=subprocess.DEVNULL)
        except Exception:
            pass
    if LIVE_JSON.exists():
        try:
            return json.loads(LIVE_JSON.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"tables": [], "unassigned": [], "summary": {}, "pillars": {}, "generated_at": ""}


@iu_layout_bp.route("/api/iu/seat-layout", methods=["GET"])
def api_seat_layout():
    return jsonify(_load_live())


@iu_layout_bp.route("/root_iu/floor-plan", methods=["GET"])
def page_floor_plan():
    live = _load_live()
    html = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>root_iu Floor Plan</title></head>"
        "<body style=\"background:#0b0f14;color:#e6edf6;font-family:monospace;padding:16px;\">"
        "<h2>root_iu Floor Plan (Tables 0-4)</h2>"
        "<pre id=\"out\"></pre>"
        "<script>document.getElementById(\"out\").textContent = JSON.stringify("
        + json.dumps(live)
        + ", null, 2);</script></body></html>"
    )
    return Response(html, mimetype="text/html; charset=utf-8")
