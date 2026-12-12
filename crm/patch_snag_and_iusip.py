with open("/opt/corepoint_crm/app.py", "r") as f:
    code = f.read()

# A. Enable SQLAlchemy pool_pre_ping so idle Gunicorn workers never throw first-load errors
if "SQLALCHEMY_ENGINE_OPTIONS" not in code:
    code = code.replace(
        'app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False',
        'app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False\napp.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}'
    )

# B. Inject IU-SIP Probability Scorer, Personal Metrics, & FM-Approved Coaching Tip helpers + routes
iu_sip_module = '''

# ==========================================
# IU-SIP PROBABILITY SCORER, PERSONAL METRICS & FM-APPROVED COACHING TIPS
# ==========================================
def compute_lead_probability(id_number: str = "", phone: str = "") -> int:
    """Scores a prospect 0-100 using SA ID age demographics + SAST peak-hour/day CDR weights."""
    score = 50
    digits = "".join(ch for ch in (id_number or "") if ch.isdigit())
    if len(digits) == 13:
        yy = int(digits[:2])
        year = (1900 + yy) if yy >= 30 else (2000 + yy)
        age = datetime.utcnow().year - year
        if 28 <= age <= 52:
            score += 22  # Highest debt-review/removal conversion bracket
        elif 23 <= age <= 60:
            score += 10
        else:
            score -= 10
        if digits[10] == "0":
            score += 5  # SA Citizen
    sast = get_sast_now()
    if sast.weekday() in (2, 3):  # Wed/Thu peak from 284k CDR analysis
        score += 8
    if sast.hour in (17, 18):     # 17:00-18:59 peak (23.4% conv)
        score += 12
    elif sast.hour in (11, 12, 13, 14):  # Midday dead zone
        score -= 5
    return max(5, min(99, score))


def get_iu_sip_status() -> dict[str, Any]:
    cfg = SystemConfig.get_all_dict()
    lic = cfg.get("iu_sip_license", "TRIAL").upper()
    mode = cfg.get("iu_sip_mode", "DUAL_TRIAL").upper()
    exp_str = cfg.get("iu_sip_expiry", "")
    days_left = 0
    expired = False
    if exp_str:
        try:
            exp_dt = datetime.strptime(exp_str, "%Y-%m-%d %H:%M:%S")
            delta = (exp_dt - datetime.utcnow()).total_seconds()
            days_left = max(0, int(delta // 86400))
            if delta <= 0 and lic == "TRIAL":
                expired = True
                lic = "LOCKED"
        except Exception:
            pass
    active = (lic in {"TRIAL", "ACTIVE_RENTAL"}) and not expired
    return {"license": lic, "mode": mode, "days_left": days_left, "active": active, "expiry": exp_str}


def get_user_live_metrics_and_tip(user: User) -> dict[str, Any]:
    """Computes unique per-user live metrics and auto-generates a coaching tip pending Floor Manager approval."""
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    actions_today = AuditLog.query.filter(AuditLog.user_id == user.id, AuditLog.created_at >= today_start).count()
    passed_green = SalesLead.query.filter(
        (SalesLead.lead_gen_id == user.id) | (SalesLead.closer_id == user.id),
        SalesLead.updated_at >= today_start,
        (SalesLead.staging_status == "SALES_ACTIVE") | (SalesLead.closer_disposition == "ACCEPT")
    ).count()
    declined_red = SalesLead.query.filter(
        (SalesLead.lead_gen_id == user.id) | (SalesLead.closer_id == user.id),
        SalesLead.updated_at >= today_start,
        SalesLead.staging_status == "CLOSED_LOST"
    ).count()
    total_dispo = passed_green + declined_red
    conv_pct = round((passed_green / total_dispo * 100.0), 1) if total_dispo > 0 else 0.0
    active_hrs = round((user.active_seconds_today or 0) / 3600.0, 2)

    # Auto-generate a coaching tip once per day if none exists today (status=PENDING until FM approves)
    existing_today = db.session.execute(
        text("SELECT id, tip_text, status FROM coaching_tips WHERE user_id = :uid AND created_at >= :ts ORDER BY id DESC LIMIT 1"),
        {"uid": user.id, "ts": today_start}
    ).fetchone()
    if not existing_today and total_dispo >= 3:
        if conv_pct < 15.0:
            gen_tip = f"Your pass rate today is {conv_pct}% ({passed_green} Green / {declined_red} Red). Slow down the first 10 seconds of your intro and confirm the client's name before pitching."
        elif declined_red > passed_green * 3:
            gen_tip = f"High decline volume ({declined_red} Red). Try asking one qualifying question about monthly instalment relief before asking for a transfer."
        else:
            gen_tip = f"Strong pace ({conv_pct}% pass rate, {passed_green} Green). Prioritize scheduled callbacks between 16:30 and 18:00 to lock in higher-converting transfers."
        db.session.execute(
            text("INSERT INTO coaching_tips (user_id, metric_snapshot, tip_text, status) VALUES (:uid, :snap, :tip, 'PENDING')"),
            {"uid": user.id, "snap": f"Green={passed_green} | Red={declined_red} | Conv={conv_pct}%", "tip": gen_tip}
        )
        db.session.commit()

    approved_tip = db.session.execute(
        text("SELECT tip_text, approved_at FROM coaching_tips WHERE user_id = :uid AND status = 'APPROVED' ORDER BY approved_at DESC LIMIT 1"),
        {"uid": user.id}
    ).fetchone()

    return {
        "actions_today": actions_today,
        "passed_green": passed_green,
        "declined_red": declined_red,
        "conv_pct": conv_pct,
        "active_hrs": active_hrs,
        "approved_tip": approved_tip[0] if approved_tip else None,
    }


@app.context_processor
def inject_iu_sip_and_metrics() -> dict[str, Any]:
    user = get_current_user()
    data = {"iu_sip": get_iu_sip_status(), "my_metrics": None}
    if user:
        try:
            data["my_metrics"] = get_user_live_metrics_and_tip(user)
        except Exception:
            db.session.rollback()
    return data


@app.route("/floor-manager/tips/approve/<int:tip_id>", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS")
def approve_coaching_tip(tip_id: int) -> Any:
    user = get_current_user()
    edited_text = request.form.get("tip_text", "").strip()
    if edited_text:
        db.session.execute(
            text("UPDATE coaching_tips SET tip_text = :t, status = 'APPROVED', approved_by_id = :uid, approved_at = NOW() WHERE id = :id"),
            {"t": edited_text, "uid": user.id, "id": tip_id}
        )
    else:
        db.session.execute(
            text("UPDATE coaching_tips SET status = 'APPROVED', approved_by_id = :uid, approved_at = NOW() WHERE id = :id"),
            {"uid": user.id, "id": tip_id}
        )
    db.session.commit()
    flash("Coaching tip approved and pushed to agent's live dashboard.", "success")
    return redirect(request.referrer or url_for("floor_manager_view"))


@app.route("/root/iu-sip-control", methods=["POST"])
@require_role("ROOT")
def root_iu_sip_control() -> Any:
    lic = request.form.get("iu_sip_license", "TRIAL").strip().upper()
    mode = request.form.get("iu_sip_mode", "DUAL_TRIAL").strip().upper()
    days = request.form.get("extend_days", "").strip()
    if lic in {"TRIAL", "ACTIVE_RENTAL", "LOCKED"}:
        SystemConfig.set_val("iu_sip_license", lic)
    if mode in {"VICIDIAL_ONLY", "DUAL_TRIAL", "IU_SIP_ONLY"}:
        SystemConfig.set_val("iu_sip_mode", mode)
    if days.isdigit() and int(days) > 0:
        new_exp = (datetime.utcnow() + timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
        SystemConfig.set_val("iu_sip_expiry", new_exp)
    db.session.commit()
    flash(f"IU-SIP Engine updated: License={lic} | Mode={mode}", "success")
    return redirect(request.referrer or url_for("directors_view"))
'''

if "def compute_lead_probability" not in code:
    code = code.replace('from sqlalchemy import', 'from sqlalchemy import text,') if 'text' not in code.split('\n')[:40] else code
    code = code.replace('@app.route("/api/v1/health")', iu_sip_module + '\n\n@app.route("/api/v1/health")')

with open("/opt/corepoint_crm/app.py", "w") as f:
    f.write(code)
print("[+] Patched app.py with pool_pre_ping, IU-SIP Probability Scorer, Personal Metrics, FM-Approved Tips, and Root Kill-Switch.")
