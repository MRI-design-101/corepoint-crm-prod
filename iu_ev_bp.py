from __future__ import annotations

import sqlite3
from pathlib import Path
from flask import Blueprint, jsonify, request, session

import iu_ev_scorer as ev

iu_ev_bp = Blueprint("iu_ev_bp", __name__)
DB_PATH = Path("/opt/corepoint_crm/instance/corepoint_system_b.db")


def _require_auth():
    if not session.get("user_id"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


def _get_rescue_leads_payload() -> list[dict]:
    con = sqlite3.connect(str(DB_PATH), timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT e.lead_id, e.balance_due, e.expected_margin_rate, e.segment
            FROM ev_lead_scores e
            JOIN sales_leads s ON s.id = e.lead_id
            WHERE UPPER(COALESCE(s.campaign, '')) NOT LIKE '%CANCEL%'
            """
        ).fetchall()
        return [
            {
                "lead_id": int(r["lead_id"]),
                "balance_due": float(r["balance_due"]),
                "expected_margin_rate": float(r["expected_margin_rate"]),
                "segment": str(r["segment"] or "default"),
            }
            for r in rows
        ]
    finally:
        con.close()


@iu_ev_bp.route("/api/v1/ev/mandate-rescue", methods=["GET"])
def api_ev_mandate_rescue():
    auth_err = _require_auth()
    if auth_err:
        return auth_err

    tier = (request.args.get("tier") or "").strip().upper()
    limit = min(max(int(request.args.get("limit", 50)), 1), 250)

    con = sqlite3.connect(str(DB_PATH), timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        where = "WHERE e.queue_tier = ?" if tier in ("DIAL_TOP", "DIAL_STD", "AUTO_ONLY") else ""
        params = [tier, limit] if where else [limit]
        rows = con.execute(
            f"""
            SELECT e.lead_id, s.prospect_name, s.prospect_surname, s.contact_number,
                   s.campaign, s.closer_disposition,
                   e.balance_due, e.segment, e.best_time_bucket,
                   e.p_connect, e.p_close_given_connect, e.est_handle_min,
                   e.ev_per_minute, e.queue_tier, e.recommended_frame,
                   e.recommended_reason, e.total_touches, e.last_scored_at
            FROM ev_lead_scores e
            JOIN sales_leads s ON s.id = e.lead_id
            {where}
            ORDER BY e.ev_per_minute DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        tiers = con.execute(
            """
            SELECT queue_tier, COUNT(*) AS cnt, ROUND(AVG(ev_per_minute), 2) AS avg_ev
            FROM ev_lead_scores
            GROUP BY queue_tier
            """
        ).fetchall()

        return jsonify({
            "ok": True,
            "count": len(rows),
            "tiers": [dict(t) for t in tiers],
            "queue": [dict(r) for r in rows],
        })
    finally:
        con.close()


@iu_ev_bp.route("/api/v1/ev/frame-stats", methods=["GET"])
def api_ev_frame_stats():
    auth_err = _require_auth()
    if auth_err:
        return auth_err

    con = sqlite3.connect(str(DB_PATH), timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT segment, opener_frame, connects, ptps, paid_outcomes,
                   total_minutes, total_cash, cash_per_minute,
                   conversion_rate_shrunk, updated_at
            FROM ev_frame_stats
            ORDER BY cash_per_minute DESC, conversion_rate_shrunk DESC
            """
        ).fetchall()
        return jsonify({
            "ok": True,
            "frames": list(ev.OPENER_FRAMES),
            "stats": [dict(r) for r in rows],
        })
    finally:
        con.close()


@iu_ev_bp.route("/api/v1/ev/log-event", methods=["POST"])
def api_ev_log_event():
    auth_err = _require_auth()
    if auth_err:
        return auth_err

    data = request.get_json(silent=True) or {}
    if "lead_id" not in data:
        return jsonify({"ok": False, "error": "lead_id is required"}), 400

    event_id = ev.record_event(
        lead_id=int(data["lead_id"]),
        time_bucket=str(data.get("time_bucket") or "midday"),
        opener_frame=str(data.get("opener_frame") or "control_options"),
        connected=bool(data.get("connected", False)),
        duration_sec=int(data.get("duration_sec", 0)),
        ptp_made=bool(data.get("ptp_made", False)),
        ptp_due_date=data.get("ptp_due_date"),
        cash_collected=float(data.get("cash_collected", 0.0)),
        segment=str(data.get("segment") or "default"),
        agent_username=str(data.get("agent_username") or session.get("username") or ""),
        db_path=DB_PATH,
    )
    ev.recompute_frame_stats(db_path=DB_PATH)
    return jsonify({"ok": True, "event_id": event_id})


@iu_ev_bp.route("/api/v1/ev/verify-payment", methods=["POST"])
def api_ev_verify_payment():
    auth_err = _require_auth()
    if auth_err:
        return auth_err

    data = request.get_json(silent=True) or {}
    if "event_id" not in data or "amount" not in data:
        return jsonify({"ok": False, "error": "event_id and amount are required"}), 400

    ev.record_verified_payment(
        event_id=int(data["event_id"]),
        amount=float(data["amount"]),
        db_path=DB_PATH,
    )
    summary = ev.rescore_all_leads(_get_rescue_leads_payload(), db_path=DB_PATH)
    return jsonify({"ok": True, "rescore": summary})


@iu_ev_bp.route("/api/v1/ev/rescore", methods=["POST"])
def api_ev_rescore():
    auth_err = _require_auth()
    if auth_err:
        return auth_err

    summary = ev.rescore_all_leads(_get_rescue_leads_payload(), db_path=DB_PATH)
    return jsonify({"ok": True, "rescore": summary})
