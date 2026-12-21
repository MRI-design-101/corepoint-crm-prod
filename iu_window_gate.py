import datetime
import hmac
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
from flask import Blueprint, abort, current_app, jsonify, request, session

iu_window_bp = Blueprint("iu_window_bp", __name__)
SAST = ZoneInfo("Africa/Johannesburg")
API_KEY_PATH = Path("/etc/iu-vault/api.key")


def _db():
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI") or os.environ.get("DATABASE_URL") or "dbname=corepoint_crm user=postgres"
    uri = re.sub(r"^postgresql\+[^:]+://", "postgresql://", uri)
    return psycopg2.connect(uri)


def _verify_node_or_session():
    if session.get("user_id"):
        return
    supplied = (request.headers.get("X-IU-Vault-Key") or "").strip()
    if supplied and API_KEY_PATH.exists():
        expected = API_KEY_PATH.read_text(encoding="utf-8").strip()
        if hmac.compare_digest(supplied, expected):
            return
    # Also permit Tailscale 100.64.0.0/10 fleet nodes querying window status
    ip = (request.headers.get("X-Real-IP") or request.remote_addr or "").strip()
    if ip.startswith("100."):
        return
    abort(401)


def _parse_hhmm(val: str, default_h: int, default_m: int):
    try:
        parts = val.strip().split(":")
        return int(parts[0]), int(parts[1])
    except Exception:
        return default_h, default_m


def evaluate_window(workstation: str, force_after_hours: bool = False) -> dict:
    now_sast = datetime.datetime.now(SAST)
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT key, value FROM public.system_config WHERE key IN ('window_start_sast', 'window_end_sast', 'window_enforced')"
        )
        cfg = {r["key"]: r["value"] for r in cur.fetchall()}

        enforced = cfg.get("window_enforced", "1") == "1"
        sh, sm = _parse_hhmm(cfg.get("window_start_sast", "07:30"), 7, 30)
        eh, em = _parse_hhmm(cfg.get("window_end_sast", "17:30"), 17, 30)

        start_dt = now_sast.replace(hour=sh, minute=sm, second=0, microsecond=0)
        end_dt = now_sast.replace(hour=eh, minute=em, second=0, microsecond=0)
        in_hours = (start_dt <= now_sast < end_dt) and not force_after_hours

        # Check active root_iu overtime approval grant for this workstation (or ALL_FLEET)
        cur.execute(
            """
            SELECT id, granted_minutes, expires_at, decided_by
            FROM public.overtime_unlocks
            WHERE workstation IN (%s, 'ALL_FLEET')
              AND status = 'APPROVED'
              AND expires_at > NOW()
            ORDER BY expires_at DESC
            LIMIT 1
            """,
            (workstation,),
        )
        grant = cur.fetchone()

        # Check if a request is already pending
        cur.execute(
            """
            SELECT id, created_at
            FROM public.overtime_unlocks
            WHERE workstation = %s AND status = 'PENDING'
              AND created_at > NOW() - INTERVAL '4 hours'
            ORDER BY id DESC
            LIMIT 1
            """,
            (workstation,),
        )
        pending = cur.fetchone()

    unlocked = (not enforced) or in_hours or (grant is not None)
    seconds_to_lock = max(0, int((end_dt - now_sast).total_seconds())) if in_hours else 0
    if grant and not in_hours:
        seconds_to_lock = max(0, int((grant["expires_at"].astimezone(SAST) - now_sast).total_seconds()))

    return {
        "unlocked": unlocked,
        "mode": "OVERTIME_APPROVED" if (grant and not in_hours) else ("OPERATING_WINDOW" if unlocked else "AFTER_HOURS_LOCK"),
        "workstation": workstation,
        "server_time_sast": now_sast.strftime("%Y-%m-%d %H:%M:%S SAST"),
        "window_start": f"{sh:02d}:{sm:02d}",
        "window_end": f"{eh:02d}:{em:02d}",
        "seconds_remaining": seconds_to_lock,
        "pending_request_id": pending["id"] if pending else None,
        "overtime_expires_sast": grant["expires_at"].astimezone(SAST).strftime("%H:%M SAST") if grant else None,
    }


@iu_window_bp.route("/api/v1/fleet/window_status", methods=["GET"])
def api_fleet_window_status():
    _verify_node_or_session()
    ws = (request.args.get("workstation") or "unknown").strip()
    sim = request.args.get("simulate_after_hours") == "1"
    return jsonify(evaluate_window(ws, force_after_hours=sim))


@iu_window_bp.route("/api/v1/fleet/overtime_request", methods=["POST"])
def api_fleet_overtime_request():
    _verify_node_or_session()
    data = request.get_json(force=True) or {}
    ws = (data.get("workstation") or "unknown").strip()
    agent = (data.get("agent_username") or "iu_seat").strip()
    reason = (data.get("reason") or "After-hours operational access requested").strip()[:240]

    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id FROM public.overtime_unlocks
            WHERE workstation = %s AND status = 'PENDING'
              AND created_at > NOW() - INTERVAL '2 hours'
            ORDER BY id DESC LIMIT 1
            """,
            (ws,),
        )
        existing = cur.fetchone()
        if existing:
            return jsonify({"ok": True, "request_id": existing["id"], "status": "PENDING"})

        cur.execute(
            """
            INSERT INTO public.overtime_unlocks (workstation, agent_username, reason, status)
            VALUES (%s, %s, %s, 'PENDING')
            RETURNING id, status
            """,
            (ws, agent, reason),
        )
        row = cur.fetchone()
    return jsonify({"ok": True, "request_id": row["id"], "status": row["status"]})


# ── root_iu OVERTIME APPROVAL ENDPOINTS (AUTO-GEOFENCED BY /api/v1/root) ────────
@iu_window_bp.route("/api/v1/root/fleet/overtime_pending", methods=["GET"])
def api_root_overtime_pending():
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, workstation, agent_username, reason, created_at
            FROM public.overtime_unlocks
            WHERE status = 'PENDING'
            ORDER BY created_at ASC
            """
        )
        rows = cur.fetchall()
    return jsonify([dict(r, created_at=r["created_at"].isoformat()) for r in rows])


@iu_window_bp.route("/api/v1/root/fleet/overtime_decide", methods=["POST"])
def api_root_overtime_decide():
    data = request.get_json(force=True) or {}
    req_id = int(data["request_id"])
    decision = (data.get("decision") or "DENIED").upper()
    minutes = max(15, min(720, int(data.get("minutes") or 60)))
    decided_by = (data.get("decided_by") or "root_iu").strip()

    with _db() as conn, conn.cursor() as cur:
        if decision == "APPROVED":
            cur.execute(
                """
                UPDATE public.overtime_unlocks
                SET status = 'APPROVED', granted_minutes = %s, decided_by = %s,
                    expires_at = NOW() + (%s || ' minutes')::interval
                WHERE id = %s
                """,
                (minutes, decided_by, minutes, req_id),
            )
        else:
            cur.execute(
                """
                UPDATE public.overtime_unlocks
                SET status = 'DENIED', decided_by = %s
                WHERE id = %s
                """,
                (decided_by, req_id),
            )
    return jsonify({"ok": True, "request_id": req_id, "status": decision, "minutes": minutes})
