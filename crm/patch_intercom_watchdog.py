with open("/opt/corepoint_crm/app.py", "r") as f:
    code = f.read()

# A. Set presence_status = 'BUSY' immediately on login
login_anchor = 'user.last_login = datetime.utcnow()'
login_patch = '''user.last_login = datetime.utcnow()
            db.session.execute(
                text("UPDATE users SET presence_status = 'BUSY', last_interaction_at = NOW() WHERE id = :uid"),
                {"uid": user.id}
            )'''
if "presence_status = 'BUSY'" not in code and login_anchor in code:
    code = code.replace(login_anchor, login_patch, 1)

# B. Inject WebRTC Intercom & Idle Watchdog routes
intercom_module = '''

# ==========================================
# INTERNAL WEBRTC VOICE INTERCOM & PC IDLE WATCHDOG
# ==========================================
DIRECTOR_CALL_ALLOWED_ROLES = {"HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT"}


@app.route("/api/intercom/directory", methods=["GET"])
def api_intercom_directory() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    rows = db.session.execute(text("""
        SELECT id, username, role, COALESCE(presence_status, 'BUSY')
        FROM users WHERE is_active = TRUE AND id != :uid ORDER BY role, username
    """), {"uid": user.id}).fetchall()
    directory = []
    for r in rows:
        target_role = (r[2] or "").upper()
        if target_role == "DIRECTORS" and user.role.upper() not in DIRECTOR_CALL_ALLOWED_ROLES:
            continue
        directory.append({"id": r[0], "username": r[1], "role": r[2], "status": r[3]})
    return jsonify({"users": directory})


@app.route("/api/intercom/call", methods=["POST"])
def api_intercom_call() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    callee_id = int(data.get("callee_id", 0))
    offer_sdp = data.get("offer_sdp", "")
    callee = db.session.execute(text("SELECT id, username, role FROM users WHERE id = :cid AND is_active = TRUE"), {"cid": callee_id}).fetchone()
    if not callee:
        return jsonify({"error": "Target user not found"}), 404
    if (callee[2] or "").upper() == "DIRECTORS" and user.role.upper() not in DIRECTOR_CALL_ALLOWED_ROLES:
        return jsonify({"error": "Access Denied: Only HR and Top Management may call Directors."}), 403

    res = db.session.execute(text("""
        INSERT INTO intercom_calls (caller_id, callee_id, status, offer_sdp)
        VALUES (:cid, :tid, 'RINGING', :sdp) RETURNING id
    """), {"cid": user.id, "tid": callee_id, "sdp": offer_sdp}).fetchone()
    db.session.execute(text("UPDATE users SET presence_status = 'IN_CALL' WHERE id = :uid"), {"uid": user.id})
    db.session.commit()
    return jsonify({"call_id": res[0], "status": "RINGING"})


@app.route("/api/intercom/poll", methods=["GET"])
def api_intercom_poll() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    # Check incoming ringing calls
    incoming = db.session.execute(text("""
        SELECT c.id, u.username, u.role, c.offer_sdp, c.status
        FROM intercom_calls c JOIN users u ON u.id = c.caller_id
        WHERE c.callee_id = :uid AND c.status = 'RINGING'
          AND c.created_at >= NOW() - INTERVAL '90 seconds'
        ORDER BY c.id DESC LIMIT 1
    """), {"uid": user.id}).fetchone()

    # Check active call updates (for caller waiting on answer)
    active = db.session.execute(text("""
        SELECT id, status, answer_sdp FROM intercom_calls
        WHERE (caller_id = :uid OR callee_id = :uid)
          AND status IN ('RINGING', 'ANSWERED')
          AND updated_at >= NOW() - INTERVAL '2 minutes'
        ORDER BY id DESC LIMIT 1
    """), {"uid": user.id}).fetchone()

    # For FM/Directors/HR: check open idle tickets
    open_idle = []
    if user.role.upper() in {"FLOOR_MANAGER", "HR", "DIRECTORS", "ROOT"}:
        trows = db.session.execute(text("""
            SELECT id, username, role, idle_minutes, created_at
            FROM idle_tickets WHERE status = 'OPEN' ORDER BY created_at DESC LIMIT 10
        """)).fetchall()
        open_idle = [{"id": r[0], "username": r[1], "role": r[2], "idle_minutes": r[3], "created_at": str(r[4])[:16]} for r in trows]

    return jsonify({
        "incoming": {"call_id": incoming[0], "caller": incoming[1], "role": incoming[2], "offer_sdp": incoming[3]} if incoming else None,
        "active": {"call_id": active[0], "status": active[1], "answer_sdp": active[2]} if active else None,
        "open_idle_tickets": open_idle,
    })


@app.route("/api/intercom/answer", methods=["POST"])
def api_intercom_answer() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    call_id = int(data.get("call_id", 0))
    answer_sdp = data.get("answer_sdp", "")
    db.session.execute(text("""
        UPDATE intercom_calls SET status = 'ANSWERED', answer_sdp = :sdp, updated_at = NOW()
        WHERE id = :id AND callee_id = :uid
    """), {"sdp": answer_sdp, "id": call_id, "uid": user.id})
    db.session.execute(text("UPDATE users SET presence_status = 'IN_CALL' WHERE id = :uid"), {"uid": user.id})
    db.session.commit()
    return jsonify({"status": "ANSWERED"})


@app.route("/api/intercom/hangup", methods=["POST"])
def api_intercom_hangup() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    call_id = int(data.get("call_id", 0))
    db.session.execute(text("UPDATE intercom_calls SET status = 'ENDED', updated_at = NOW() WHERE id = :id"), {"id": call_id})
    db.session.execute(text("UPDATE users SET presence_status = 'BUSY' WHERE id = :uid"), {"uid": user.id})
    db.session.commit()
    return jsonify({"status": "ENDED"})


@app.route("/api/presence/status", methods=["POST"])
def api_presence_status() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    new_status = (data.get("status") or "BUSY").upper()
    if new_status not in {"BUSY", "AVAILABLE", "IN_CALL"}:
        new_status = "BUSY"
    db.session.execute(
        text("UPDATE users SET presence_status = :st, last_interaction_at = NOW() WHERE id = :uid"),
        {"st": new_status, "uid": user.id}
    )
    db.session.commit()
    return jsonify({"status": new_status})


@app.route("/api/presence/idle-alert", methods=["POST"])
def api_presence_idle_alert() -> Any:
    user = get_current_user()
    if not user or user.role.upper() in {"ROOT", "DIRECTORS"}:
        return jsonify({"status": "IGNORED"})
    data = request.get_json(silent=True) or {}
    idle_mins = int(data.get("idle_minutes", 5))

    db.session.execute(text("UPDATE users SET presence_status = 'IDLE_ALERT' WHERE id = :uid"), {"uid": user.id})

    # Deduplicate: only log a new ticket if no OPEN idle ticket exists for this user in the last 15 mins
    existing = db.session.execute(text("""
        SELECT id FROM idle_tickets
        WHERE user_id = :uid AND status = 'OPEN' AND created_at >= NOW() - INTERVAL '15 minutes'
        LIMIT 1
    """), {"uid": user.id}).fetchone()

    if not existing:
        db.session.execute(text("""
            INSERT INTO idle_tickets (user_id, username, role, idle_minutes, status)
            VALUES (:uid, :uname, :role, :mins, 'OPEN')
        """), {"uid": user.id, "uname": user.username, "role": user.role, "mins": idle_mins})
        log_audit(user.id, user.role, "IDLE_WATCHDOG_TICKET", details=f"No PC interaction for {idle_mins}m — FM alerted & ticket logged for Top Management/Directors.")
    db.session.commit()
    return jsonify({"status": "TICKET_LOGGED"})


@app.route("/idle-tickets/resolve/<int:ticket_id>", methods=["POST"])
@require_role("FLOOR_MANAGER", "HR", "DIRECTORS")
def resolve_idle_ticket(ticket_id: int) -> Any:
    user = get_current_user()
    note = request.form.get("resolution_note", "Addressed by management").strip()
    db.session.execute(text("""
        UPDATE idle_tickets SET status = 'RESOLVED', resolution_note = :n, resolved_by = :rb, resolved_at = NOW()
        WHERE id = :id
    """), {"n": note, "rb": user.username, "id": ticket_id})
    db.session.commit()
    flash("Idle inactivity ticket marked as RESOLVED.", "success")
    return redirect(request.referrer or url_for("floor_manager_view"))
'''

if "def api_intercom_call" not in code:
    code = code.replace('@app.route("/api/v1/health")', intercom_module + '\n\n@app.route("/api/v1/health")')

# C. Expose idle_tickets & idle_timeout_minutes in context processor
ctx_anchor = 'data = {"iu_sip": get_iu_sip_status(), "my_metrics": None, "pending_tips": []}'
ctx_patch = '''cfg_idle = SystemConfig.get_all_dict()
    data = {
        "iu_sip": get_iu_sip_status(),
        "my_metrics": None,
        "pending_tips": [],
        "idle_timeout_minutes": int(cfg_idle.get("idle_timeout_minutes", "5") or 5),
        "idle_tickets_open": [],
    }
    if user and user.role.upper() in {"FLOOR_MANAGER", "HR", "DIRECTORS", "ROOT"}:
        try:
            it_rows = db.session.execute(text("""
                SELECT id, username, role, idle_minutes, status, resolution_note, resolved_by, created_at
                FROM idle_tickets ORDER BY CASE WHEN status='OPEN' THEN 0 ELSE 1 END, created_at DESC LIMIT 25
            """)).fetchall()
            data["idle_tickets_open"] = [
                {"id": r[0], "username": r[1], "role": r[2], "idle_minutes": r[3], "status": r[4], "note": r[5], "resolved_by": r[6], "created_at": str(r[7])[:16]}
                for r in it_rows
            ]
        except Exception:
            db.session.rollback()'''

if 'idle_tickets_open' not in code and ctx_anchor in code:
    code = code.replace(ctx_anchor, ctx_patch, 1)

with open("/opt/corepoint_crm/app.py", "w") as f:
    f.write(code)
print("[+] Patched app.py with Auto-BUSY login, WebRTC Voice Intercom, and PC Idle Watchdog.")
