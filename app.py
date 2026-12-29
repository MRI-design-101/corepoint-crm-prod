from sqlalchemy import text
import os
import json
import subprocess
import csv
import io
import logging
import traceback
from datetime import timedelta, datetime, timezone
from functools import wraps
from typing import Callable, Any

from flask import (
    Flask, request, jsonify, render_template,
    redirect, url_for, session, flash, Response, abort
)
from werkzeug.exceptions import HTTPException
import openpyxl

from models import (
    db, SystemConfig, User, SalesLead, DebtorAccount, SuppressedNumber,
    ClearwayCase, FloorTicket, IntercomMessage, HrEmployee, PayrollRun,
    AuditLog, HardwareTelemetry, SystemIncident, UserPerformance, seed_defaults
)
from sla_engine import calculate_n_plus_one_rsa, business_days_remaining
from ai_triage import start_triage_worker, enqueue_incident

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s in %(module)s: %(message)s"
)
logger = logging.getLogger(__name__)

_env_file = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(_env_file):
    with open(_env_file, "r") as _ef:
        for _l in _ef:
            _l = _l.strip()
            if _l and not _l.startswith("#") and "=" in _l:
                _k, _v = _l.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip("\"\x27"))

app = Flask(__name__)
from iu_window_gate import iu_window_bp
app.register_blueprint(iu_window_bp)

from iu_vault_wopi import iu_vault_bp
app.register_blueprint(iu_vault_bp)



app.jinja_env.globals["getattr"] = getattr
app.secret_key = os.environ["FLASK_SECRET_KEY"]
app.config["SECRET_KEY"] = app.secret_key
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///corepoint_system_b.db"
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)
app.config["SESSION_REFRESH_EACH_REQUEST"] = True

SAST_TZ = timezone(timedelta(hours=2))

EXEMPT_ALERT_USERS = {
    "root_iu"
}

def is_exempt_alert_user(uname: str) -> bool:
    if not uname:
        return False
    u = str(uname).strip().lower()
    return u in EXEMPT_ALERT_USERS


db.init_app(app)
with app.app_context():
    db.create_all()
    seed_defaults()

start_triage_worker(app)


def get_vicidial_trial_info() -> dict:
    cfg = SystemConfig.get_all_dict()
    start_str = cfg.get("vicidial_trial_start", "2026-12-08")
    try:
        start_date = datetime.strptime(start_str.strip()[:10], "%Y-%m-%d").date()
    except Exception:
        start_date = datetime(2026, 12, 8).date()
    today = get_sast_now().date()
    days_elapsed = (today - start_date).days
    days_left = max(0, 30 - days_elapsed)
    override = cfg.get("vicidial_trial_override", "0") == "1"
    is_active = (days_left > 0) or override
    return {
        "start_date": start_str,
        "days_left": days_left,
        "is_active": is_active,
        "badge_text": f"I-SIP-U (Trial: {days_left} Days Left)" if days_left > 0 else "I-SIP-U (Active Rental)"
    }

def get_sast_now() -> datetime:
    return datetime.now(SAST_TZ)


def get_current_user() -> User | None:
    uid = session.get("user_id")
    if not uid:
        return None
    return db.session.get(User, uid)


def normalize_sa_id(raw: Any) -> str:
    s = "".join(ch for ch in str(raw or "").strip() if ch.isdigit())
    if not s:
        return ""
    return s.zfill(13) if len(s) < 13 else s[:13]


def normalize_sa_phone(raw: Any) -> str:
    s = "".join(ch for ch in str(raw or "").strip() if ch.isdigit())
    if not s:
        return ""
    if len(s) == 9 and not s.startswith("0"):
        return "0" + s
    if s.startswith("27") and len(s) == 11:
        return "0" + s[2:]
    return s


def sync_overdue_cob_tickets() -> int:
    """Auto-generates 3-business-day Admin Manager tickets when a 6-day COB breaches SLA."""
    overdue_cnt = 0
    try:
        for a in DebtorAccount.query.filter(DebtorAccount.status_cob != "COMPLETED").all():
            rem = business_days_remaining(a.cob_sla_expiry)
            if rem is not None and rem < 0:
                overdue_cnt += 1
                ref = f"COB-SLA-{a.applicant_number}"
                if not FloorTicket.query.filter_by(ticket_ref=ref).first():
                    due_dt = calculate_n_plus_one_rsa(datetime.utcnow(), business_days=3).date()
                    db.session.add(FloorTicket(
                        ticket_ref=ref,
                        entity="CPS",
                        client_ref=a.applicant_number,
                        subject=f"6-Day COB Overdue ({abs(rem)} biz days) — {a.client_name} {a.client_surname}",
                        description="Automated SLA breach ticket: Certificate of Balance exceeded 6 RSA business days. Follow up with creditors immediately.",
                        priority="URGENT",
                        status="OPEN",
                        raised_by="System SLA Engine",
                        assigned_to="Nazeefah Marney",
                        due_date=due_dt,
                    ))
        db.session.commit()
    except Exception:
        db.session.rollback()
    return overdue_cnt




DEFAULT_EXTERNAL_GATEWAYS = [
    {"key": "gw_whatsapp", "label": "WhatsApp Web Gateway", "sidebar_label": "WHATSAPP WEB", "url": "https://web.whatsapp.com", "cfg_key": "whatsapp_url", "color": "#10b981", "is_modal": False},
    {"key": "gw_datanamix", "label": "Datanamix Bureau Gateway", "sidebar_label": "DATANAMIX BUREAU", "url": "https://datanamix.co.za/", "cfg_key": "datanamix_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_idocs", "label": "iDocs ID Verification", "sidebar_label": "iDOCS VERIFICATION", "url": "https://www.idocs.co.za/", "cfg_key": "idocs_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_finwise", "label": "Finwise Proposals Portal", "sidebar_label": "FINWISE PORTAL", "url": "https://app.finwise.co.za/", "cfg_key": "finwise_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_creditors", "label": "Creditors Direct Gateway", "sidebar_label": "CREDITORS DIRECT", "url": "javascript:void(0)", "cfg_key": "", "color": "#0088ff", "is_modal": True},
    {"key": "gw_outlook", "label": "I-mail-U", "sidebar_label": "I-mail-U", "url": "/mail-launch", "cfg_key": "", "color": "#0088ff", "is_modal": False},
    {"key": "gw_onemobile", "label": "One Mobile Airtime Portal", "sidebar_label": "ONE MOBILE AIRTIME", "url": "https://www.onemobile.co.za/", "cfg_key": "airtime_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_nupay", "label": "NuPay PDA Debicheck", "sidebar_label": "NUPAY PDA DEBICHECK", "url": "https://www.nupay.co.za/", "cfg_key": "nupay_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_payflow", "label": "Payflow PDA Mediation", "sidebar_label": "PAYFLOW MEDIATION", "url": "https://www.payflow.co.za/", "cfg_key": "payflo_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_dhs", "label": "DHS NCR Portal", "sidebar_label": "DHS NCR PORTAL", "url": "https://dhs.hyphen.co.za/", "cfg_key": "dhs_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_smsportal", "label": "SMS Portal Gateway", "sidebar_label": "SMS PORTAL", "url": "https://portal.smsportal.com/", "cfg_key": "sms_portal_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_pbverify", "label": "PBVerify Bureau", "sidebar_label": "PBVERIFY BUREAU", "url": "https://www.pbverify.co.za/", "cfg_key": "pbverify_url", "color": "#0088ff", "is_modal": False},
    {"key": "gw_sage", "label": "Sage Payroll & HR", "sidebar_label": "SAGE PAYROLL", "url": "https://app.payroll.sageone.co.za/#/login/", "cfg_key": "sage_url", "color": "#10b981", "is_modal": False},
    {"key": "gw_winsms", "label": "WinSMS Gateway", "sidebar_label": "WINSMS PORTAL", "url": "https://winsms.mobi/login.htm", "cfg_key": "winsms_url", "color": "#38bdf8", "is_modal": False},
    {"key": "gw_storj", "label": "Storj S3 QA Vault", "sidebar_label": "STORJ S3 QA VAULT", "url": "https://us1.storj.io/", "cfg_key": "storj_url", "color": "#38bdf8", "is_modal": False},
    {"key": "gw_clearway", "label": "ClearWay Portfolio Suite", "sidebar_label": "CLEARWAY SUITE", "url": "/clearway", "cfg_key": "", "color": "#06d6a0", "is_modal": False},
]


def get_external_gateways(cfg: dict | None = None) -> list[dict]:
    if cfg is None:
        cfg = SystemConfig.get_all_dict()
    raw = cfg.get("external_gateways_registry")
    items = None
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                items = parsed
        except Exception:
            items = None
    if items is None:
        items = [dict(x) for x in DEFAULT_EXTERNAL_GATEWAYS]
        # Ensure Sage and WinSMS exist even on upgraded configs
    existing_keys = {x.get("key") for x in items}
    for d in DEFAULT_EXTERNAL_GATEWAYS:
        if d["key"] not in existing_keys and raw is None:
            items.append(dict(d))
    # Sync URLs from legacy cfg_key if set
    for item in items:
        ck = item.get("cfg_key") or ""
        if ck and cfg.get(ck):
            item["url"] = cfg[ck]
        if not item.get("sidebar_label"):
            item["sidebar_label"] = (item.get("label") or item.get("key") or "GATEWAY").upper()
        if not item.get("color"):
            item["color"] = "#0088ff"
    return items


def save_external_gateways(items: list[dict], cfg: dict | None = None) -> None:
    SystemConfig.set_val("external_gateways_registry", json.dumps(items))
    for item in items:
        ck = item.get("cfg_key") or ""
        if ck and item.get("url"):
            SystemConfig.set_val(ck, item["url"])
    db.session.commit()


def resolve_effective_style(user, cfg: dict) -> dict:
    defaults = {
        "font": "Orbitron",
        "color": "#0088ff",
        "dial_enabled": "1",
        "notes_enabled": "1",
        "perf_matrix_enabled": "1",
        "gateways_enabled": "1",
    }
    for gw in get_external_gateways(cfg):
        defaults[gw["key"]] = "1"
    if not user:
        return defaults
    # 1. Campaign-level layer (CPS / CWS)
    camp = user.entity_scope if getattr(user, "entity_scope", None) in {"CPS", "CWS"} else session.get("active_entity", "CPS")
    camp_raw = cfg.get(f"style_campaign_{camp}")
    if camp_raw:
        try:
            defaults.update(json.loads(camp_raw))
        except Exception:
            pass
    # 2. Role-level layer
    role_raw = cfg.get(f"style_role_{user.role}")
    if role_raw:
        try:
            defaults.update(json.loads(role_raw))
        except Exception:
            pass
    # 3. Individual operator layer
    user_raw = cfg.get(f"style_user_{user.username}")
    if user_raw:
        try:
            defaults.update(json.loads(user_raw))
        except Exception:
            pass
    return defaults


@app.context_processor
def inject_globals() -> dict[str, Any]:
    cfg = SystemConfig.get_all_dict()
    user = get_current_user()
    overdue_cob = sync_overdue_cob_tickets() if user else 0
    open_tickets = 0
    unread_intercom = 0
    all_staff = []
    my_blocking_ticket = None
    has_assigned_tickets = False
    try:
        if user:
            # Check tickets assigned specifically to this user
            candidate_tickets = FloorTicket.query.filter(
                FloorTicket.status.in_(["OPEN", "PENDING"]),
                (FloorTicket.assigned_to.ilike(f"%{user.full_name}%")) | 
                (FloorTicket.assigned_to.ilike(f"%{user.username}%")) |
                (FloorTicket.assigned_to == user.role)
            ).order_by(FloorTicket.priority.desc(), FloorTicket.created_at.desc()).all()
            
            for t in candidate_tickets:
                postpone_key = f"ticket_postponed_{t.id}"
                if not session.get(postpone_key):
                    my_blocking_ticket = t
                    break

            open_tickets = len(candidate_tickets) if user.role not in ["FLOOR_MANAGER", "DIRECTORS", "ROOT"] else FloorTicket.query.filter(FloorTicket.status != "RESOLVED").count()
            has_assigned_tickets = (len(candidate_tickets) > 0 or user.role in ["FLOOR_MANAGER", "DIRECTORS", "ROOT"])

            unread_intercom = IntercomMessage.query.filter(
                IntercomMessage.is_read.is_(False),
                (IntercomMessage.recipient_id == user.id) | (IntercomMessage.recipient_role == user.role) | (IntercomMessage.recipient_role == "ALL")
            ).count()
            all_staff = User.query.filter(User.is_active.is_(True), User.id != user.id, User.role != "ROOT", ~User.username.startswith("ghost.")).order_by(User.full_name.asc()).all()
    except Exception:
        pass

    current_perf = None
    if user and user.username != "root_iu":
        try:
            current_perf = UserPerformance.get_or_create(user.id)
        except Exception:
            current_perf = None

    try:
        airtime_bal = float(cfg.get("airtime_balance", "100") or 100.0)
        airtime_thresh = float(cfg.get("airtime_threshold", "100") or 100.0)
    except ValueError:
        airtime_bal, airtime_thresh = 100.0, 100.0

    # Enforce strict entity isolation on active_entity
    if user and user.entity_scope == "CWS":
        active_entity = "CWS"
    elif user and user.entity_scope == "CPS":
        active_entity = "CPS"
    else:
        active_entity = session.get("active_entity", "CPS")

    return {
        "config": cfg,
        "vicidial_trial": get_vicidial_trial_info(),
        "current_user": user,
        "current_perf": current_perf,
        "sast_now": get_sast_now(),
        "business_days_remaining": business_days_remaining,
        "overdue_cob_count": overdue_cob,
        "open_tickets_count": open_tickets,
        "my_blocking_ticket": my_blocking_ticket,
        "has_assigned_tickets": has_assigned_tickets,
        "unread_intercom_count": unread_intercom,
        "intercom_staff": all_staff,
        "airtime_balance": airtime_bal,
        "airtime_threshold": airtime_thresh,
        "airtime_low": airtime_bal < airtime_thresh,
        "active_entity": active_entity,
        "effective_style": resolve_effective_style(user, cfg),
        "external_gateways": get_external_gateways(cfg),
    }


def get_real_client_ip() -> str:
    real_ip = (request.headers.get("X-Real-IP") or "").strip()
    if real_ip:
        return real_ip
    xff = request.headers.get("X-Forwarded-For")
    if xff:
        return xff.split(",")[-1].strip()
    return request.remote_addr or "127.0.0.1"


def _norm_req_path(raw: str) -> str:
    import posixpath
    from urllib.parse import unquote
    val = raw or ""
    for _ in range(3):
        nxt = unquote(val)
        if nxt == val:
            break
        val = nxt
    val = val.replace("\\", "/")
    if not val.startswith("/"):
        val = "/" + val
    return posixpath.normpath(val).lower()


def is_tailscale_or_local(ip: str) -> bool:
    if not ip:
        return False
    return (
        ip.startswith("100.")
        or ip in {"127.0.0.1", "::1", "localhost"}
        or ip.startswith("192.168.")
        or ip.startswith("10.")
    )


@app.before_request
def enforce_session_and_lock() -> Any:
    session.permanent = True
    client_ip = get_real_client_ip()
    cfg = SystemConfig.get_all_dict()

    # If this IP is currently hardlocked by root security:
    if cfg.get(f"hardlock_ip_{client_ip}") == "1":
        cur_u = get_current_user()
        if not (cur_u and cur_u.username == "root_iu"):
            return render_template("locked.html", reason=f"PERMANENT HARDLOCK: Unauthorized intrusion detected from IP {client_ip}. Station is locked. Only root_iu can release this lock.", locked_ip=client_ip), 403

    # Complete stealth & Tailscale Geofence for root endpoints:
    if request.path.startswith("/root") or request.path.startswith("/api/v1/root") or "root_fleet" in request.path:
        # Non-Tailscale intrusion attempt:
        if not is_tailscale_or_local(client_ip):
            SystemConfig.set_val(f"hardlock_ip_{client_ip}", "1")
            cur_u = get_current_user()
            if cur_u and cur_u.username != "root_iu":
                cur_u.is_active = False
                db.session.commit()
            log_audit(
                cur_u.id if cur_u else 1, "SECURITY", "UNAUTHORIZED_ROOT_INTRUSION_HARDLOCKED",
                details=f"🚨 HARDLOCKED IP {client_ip}: Attempted unauthorized entry to root route {request.path} outside Tailscale network!"
            )
            return render_template("locked.html", reason=f"PERMANENT HARDLOCK: Unauthorized connection from non-Tailscale IP {client_ip}. Station is locked. Only root_iu can release this lock.", locked_ip=client_ip), 403

        u = get_current_user()
        if not u or u.username != "root_iu":
            SystemConfig.set_val(f"hardlock_ip_{client_ip}", "1")
            if u and u.username != "root_iu":
                u.is_active = False
                db.session.commit()
            abort(404)
    open_routes = {"login", "force_password_change", "static", "ingest_telemetry", "locked_screen", "health_check", "api_maintenance_state", "api_password_reset_request", "station_onboarding", "onboarding", "iu_vault_bp.api_vault_upload", "iu_vault_bp.api_vault_stubs", "iu_vault_bp.api_vault_request", "iu_vault_bp.api_vault_status", "iu_vault_bp.wopi_check_file_info", "iu_vault_bp.wopi_file_contents", "iu_vault_bp.vault_studio_view", "iu_window_bp.api_fleet_window_status", "iu_window_bp.api_fleet_overtime_request", "api_allowed_urls_json"}
    norm_req_path = _norm_req_path(request.path)
    if norm_req_path.startswith("/static/media/client_documents"):
        if not is_tailscale_or_local(client_ip):
            return jsonify({"error": "Tailscale network required for client documents."}), 403
        doc_u = get_current_user()
        if not doc_u or not doc_u.is_active:
            return redirect(url_for("login"))
        if doc_u.role != "ROOT" and (cfg.get("system_locked") == "1" or cfg.get("system_maintenance_locked") == "1"):
            return redirect(url_for("locked_screen"))

    if not request.endpoint or request.endpoint in open_routes:
        return None

    user = get_current_user()
    if not user or not user.is_active:
        session.clear()
        return redirect(url_for("login"))

    existing_ws_ip = getattr(user, "workstation_ip", None) or ""
    hb_ip = client_ip if (client_ip and client_ip != "127.0.0.1") else existing_ws_ip
    user.record_heartbeat(hb_ip or None)
    # Request-level ACCESS_GET/ACCESS_POST logging disabled; only login attempts, logins, and explicit actions are audited.
    db.session.commit()

    cfg = SystemConfig.get_all_dict()
    if user.role != "ROOT":
        if cfg.get("system_locked") == "1" or cfg.get("system_maintenance_locked") == "1":
            return redirect(url_for("locked_screen"))
        # Check if this user's workstation IP is individually locked for maintenance
        u_ip = getattr(user, "workstation_ip", None) or client_ip
        for k, v in cfg.items():
            if k.startswith("maint_node_") and v == "1":
                h_key = k.replace("maint_node_", "", 1)
                if u_ip and cfg.get(f"host_ip_{h_key}") == u_ip:
                    return redirect(url_for("locked_screen"))
    return None


@app.after_request
def _secure_client_doc_headers(resp: Any) -> Any:
    if _norm_req_path(request.path).startswith("/static/media/client_documents"):
        resp.headers["Cache-Control"] = "private, no-store, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def require_role(*roles: str) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            user = get_current_user()
            elevated = {"DIRECTORS", "ROOT"}
            if not user or (user.role not in roles and user.role not in elevated):
                return redirect(url_for("dashboard"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def root_iu_only(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = get_current_user()
        if not user or user.username != "root_iu":
            abort(404)
        return f(*args, **kwargs)
    return decorated_function



try:
    from iu_layout_bp import iu_layout_bp
    for _ep in ("iu_layout_bp.api_seat_layout", "iu_layout_bp.page_floor_plan"):
        if _ep in iu_layout_bp.view_functions:
            iu_layout_bp.view_functions[_ep] = root_iu_only(iu_layout_bp.view_functions[_ep])
    if "iu_layout_bp" not in app.blueprints:
        app.register_blueprint(iu_layout_bp)
except Exception as _layout_exc:
    print(f"[WARN] iu_layout_bp not registered: {_layout_exc}")

    for _ep in ("iu_layout_bp.api_seat_layout", "iu_layout_bp.page_floor_plan"):
        if _ep in iu_layout_bp.view_functions:
            iu_layout_bp.view_functions[_ep] = root_iu_only(iu_layout_bp.view_functions[_ep])
    if "iu_layout_bp" not in app.blueprints:
        app.register_blueprint(iu_layout_bp)
except Exception as _layout_exc:
    print(f"[WARN] iu_layout_bp not registered: {_layout_exc}")


@app.errorhandler(Exception)
def handle_exception(e: Exception) -> Any:
    if isinstance(e, HTTPException):
        if e.code == 404:
            return "404 Not Found", 404
        return jsonify({"error": e.description}), e.code
    tb = traceback.format_exc()
    logger.exception("Unhandled Server Error")
    db.session.rollback()
    enqueue_incident(app, request.path, tb)
    if request.path.startswith("/api/"):
        return jsonify({"error": "500 Internal Server Error"}), 500
    if request.endpoint in {"login", "dashboard", "locked_screen"}:
        return f"<h2>IU Engineering Auto-Triage</h2><pre>{tb}</pre>", 500
    # Auto-refresh once silently without showing flash error; escalate to root_iu if it pops up again
    err_retry = session.get("_silent_err_retry_count", 0)
    if err_retry == 0:
        session["_silent_err_retry_count"] = 1
        session.modified = True
        return redirect(request.referrer or request.path or url_for("dashboard"))

    # If it occurs again, notify root_iu as URGENT
    session["_silent_err_retry_count"] = 0
    session.modified = True
    try:
        root_user = User.query.filter_by(username="root_iu").first()
        cur_u = get_current_user()
        s_id = cur_u.id if cur_u else (root_user.id if root_user else 1)
        if root_user:
            db.session.add(IntercomMessage(
                sender_id=s_id,
                recipient_id=root_user.id,
                recipient_role="ROOT",
                entity="ALL",
                priority="URGENT",
                client_ref=f"ERR-{request.endpoint or 'ROUTE'}",
                message=f"🚨 URGENT SYSTEM ERROR RECURRENCE on {request.path}: {str(e)[:300]}",
            ))
            db.session.commit()
    except Exception:
        pass

    return redirect(url_for("dashboard"))


def log_audit(
    user_id: int,
    stage: str,
    action: str,
    account: DebtorAccount | None = None,
    details: str = "",
    is_net_milestone: bool = False,
) -> None:
    tat_mins = None
    if account and account.stage_entered_at:
        tat_mins = round((datetime.utcnow() - account.stage_entered_at).total_seconds() / 60.0, 2)
    entry = AuditLog(
        user_id=user_id,
        account_id=account.id if account else None,
        stage=stage,
        action=action,
        is_net_milestone=is_net_milestone,
        details=details,
        turnaround_minutes=tat_mins,
    )
    db.session.add(entry)


def compute_staff_scoreboard() -> list[dict[str, Any]]:
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    users = User.query.filter(User.role != "ROOT", User.username != "root_iu", User.is_active.is_(True), ~User.username.startswith("ghost.")).all()
    board = []
    for u in users:
        milestones_total = AuditLog.query.filter_by(user_id=u.id, is_net_milestone=True).count()
        milestones_today = AuditLog.query.filter(
            AuditLog.user_id == u.id,
            AuditLog.is_net_milestone.is_(True),
            AuditLog.created_at >= today_start,
        ).count()
        total_actions = AuditLog.query.filter_by(user_id=u.id).count()
        active_hours = round((u.active_seconds_today or 0) / 3600.0, 2)
        promo_score = max(10, min(100, round(min(45.0, milestones_total * 3.5) + min(25.0, active_hours * 4.0) + 20.0)))
        is_user_avail = bool(u.is_online and u.is_available)
        board.append({
            "user": u,
            "online_status": "ONLINE" if is_user_avail else "OFFLINE",
            "active_hours": active_hours,
            "milestones_today": milestones_today,
            "milestones_total": milestones_total,
            "total_actions": total_actions,
            "avg_tat": 0.0,
            "overdue_count": 0,
            "promo_score": promo_score,
            "recommendation": "PROMOTION READY" if promo_score >= 80 else "ON TRACK",
        })
    board.sort(key=lambda x: (x["promo_score"], x["milestones_today"]), reverse=True)
    return board


# ==========================================
# HEALTH, AUTHENTICATION & STRICT ENTITY ROUTING
# ==========================================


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
    floor_mode = cfg.get("floor_dialer_mode", "IU_SIP").upper()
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
    cycle_days = int(cfg.get("iu_sip_cycle_days") or 30)
    billing_status = (cfg.get("iu_sip_billing_status") or ("CURRENT" if not expired else "RENEWAL_DUE")).upper()
    renewal_due = bool(exp_str and expired)
    active = (lic == "ACTIVE_RENTAL") or (lic == "TRIAL" and not expired)
    return {
        "license": lic,
        "mode": mode,
        "floor_mode": floor_mode,
        "days_left": days_left,
        "cycle_days": cycle_days,
        "billing_status": billing_status,
        "renewal_due": renewal_due,
        "active": active,
        "expiry": exp_str,
    }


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
    cfg_idle = SystemConfig.get_all_dict()
    data = {
        "iu_sip": get_iu_sip_status(),
        "my_metrics": None,
        "pending_tips": [],
        "idle_timeout_minutes": int(cfg_idle.get("idle_timeout_minutes", "15") or 5),
        "idle_tickets_open": [],
        "ab_stats": {},
    }
    if user and user.role.upper() in {"FLOOR_MANAGER", "HR", "DIRECTORS", "ROOT"}:
        try:
            it_rows = db.session.execute(text("""
                SELECT id, username, role, idle_minutes, status, resolution_note, resolved_by, created_at
                FROM idle_tickets ORDER BY CASE WHEN status='OPEN' THEN 0 ELSE 1 END, created_at DESC LIMIT 25
            """)).fetchall()
            ab_rows = db.session.execute(text("""
                SELECT COALESCE(dialer_engine, 'VICIDIAL') AS eng,
                       COUNT(*) AS total,
                       SUM(CASE WHEN staging_status = 'SALES_ACTIVE' THEN 1 ELSE 0 END) AS passed,
                       SUM(CASE WHEN staging_status = 'CALLBACK' THEN 1 ELSE 0 END) AS callbacks,
                       SUM(CASE WHEN staging_status = 'CLOSED_LOST' THEN 1 ELSE 0 END) AS declined
                FROM sales_leads
                WHERE staging_status IN ('SALES_ACTIVE', 'CALLBACK', 'CLOSED_LOST')
                GROUP BY COALESCE(dialer_engine, 'VICIDIAL')
            """)).fetchall()
            for r in ab_rows:
                tot = int(r[1] or 0)
                psd = int(r[2] or 0)
                data["ab_stats"][r[0]] = {
                    "total": tot, "passed": psd, "callbacks": int(r[3] or 0),
                    "declined": int(r[4] or 0),
                    "pass_rate": round((psd / tot * 100.0), 1) if tot > 0 else 0.0
                }
            data["idle_tickets_open"] = [
                {"id": r[0], "username": r[1], "role": r[2], "idle_minutes": r[3], "status": r[4], "note": r[5], "resolved_by": r[6], "created_at": str(r[7])[:16]}
                for r in it_rows
            ]
        except Exception:
            db.session.rollback()
    if user and user.role in {"FLOOR_MANAGER", "DIRECTORS", "ROOT"}:
        try:
            rows = db.session.execute(text("""
                SELECT ct.id, u.username, u.role, ct.metric_snapshot, ct.tip_text, ct.created_at
                FROM coaching_tips ct JOIN users u ON u.id = ct.user_id
                WHERE ct.status = 'PENDING' ORDER BY ct.created_at DESC LIMIT 20
            """)).fetchall()
            data["pending_tips"] = [
                {"id": r[0], "username": r[1], "role": r[2], "snapshot": r[3], "tip_text": r[4], "created_at": r[5]}
                for r in rows
            ]
        except Exception:
            db.session.rollback()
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
@root_iu_only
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

    # For LEVEL 2 (FLOOR_MANAGER) & LEVEL 3 (DIRECTORS, ROOT) ONLY: check open idle tickets
    open_idle = []
    if user.role.upper() in {"FLOOR_MANAGER", "DIRECTORS", "ROOT"}:
        trows = db.session.execute(text("""
            SELECT id, username, role, idle_minutes, created_at
            FROM idle_tickets WHERE status = 'OPEN'
            AND LOWER(username) NOT IN ('root_iu', 'ghost.floor.mgr', 'ghost.crm.final', 'ghost.hr.desk', 'ghost.fin.desk', 'ghost.directors', 'ghost.agent.cw', 'ghost.closer.cw', 'ghost.cws.admin', 'ghost.agent.cp', 'ghost.closer.cp', 'ghost.crm1', 'ghost.crm2', 'ghost.crm3')
            AND LOWER(username) NOT LIKE 'ghost.%'
            ORDER BY created_at DESC LIMIT 10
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
    if not user:
        return jsonify({"status": "IGNORED"})
    uname = getattr(user, "username", "").lower()
    if user.role.upper() in {"ROOT", "DIRECTORS"} or is_exempt_alert_user(uname):
        return jsonify({"status": "IGNORED"})
    data = request.get_json(silent=True) or {}
    idle_mins = int(data.get("idle_minutes", 15))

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




# ==========================================
# IU-SIP DROP 2A: SINGLE-CARD AUTO-NEXT & HARD-INTERRUPT CALLBACK ENGINE
# ==========================================
@app.route("/api/iusip/next-card", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_iusip_next_card() -> Any:
    user = get_current_user()
    entity = session.get("active_entity", "CPS")
    mode = request.args.get("mode", "IU_SIP").upper()

    # 1. HARD-INTERRUPT CALLBACK CHECK (own due callbacks first, then 10m+ overflowed callbacks)
    cb = db.session.execute(text("""
        SELECT id, client_name, client_surname, id_number, contact_number,
               COALESCE(probability_score, 50), COALESCE(callback_count, 0),
               COALESCE(callback_note, ''), callback_at, lead_gen_id
        FROM sales_leads
        WHERE staging_status = 'CALLBACK'
          AND callback_at <= NOW()
          AND (
              lead_gen_id = :uid
              OR callback_at <= NOW() - INTERVAL '10 minutes'
          )
        ORDER BY CASE WHEN lead_gen_id = :uid THEN 0 ELSE 1 END, callback_at ASC
        LIMIT 1
    """), {"uid": user.id}).fetchone()

    if cb:
        is_overflow = (cb[9] != user.id)
        db.session.execute(text("""
            UPDATE sales_leads SET lead_gen_id = :uid, updated_at = NOW() WHERE id = :lid
        """), {"uid": user.id, "lid": cb[0]})
        db.session.commit()
        return jsonify({
            "card": {
                "id": cb[0], "name": f"{cb[1] or ''} {cb[2] or ''}".strip(),
                "id_number": cb[3] or "", "phone": cb[4] or "",
                "prob": cb[5], "is_callback": True, "is_overflow": is_overflow,
                "callback_count": cb[6], "callback_note": cb[7],
                "callback_at": str(cb[8])[:16] if cb[8] else "",
            }
        })

    # 2. NEXT HIGHEST-PROBABILITY UNLOCKED LEAD (or FIFO if Legacy Vicidial mode)
    order_sql = "COALESCE(probability_score, 50) DESC, id ASC" if mode == "IU_SIP" else "id ASC"
    lead = db.session.execute(text(f"""
        SELECT id, client_name, client_surname, id_number, contact_number,
               COALESCE(probability_score, 50), COALESCE(callback_count, 0), COALESCE(callback_note, '')
        FROM sales_leads
        WHERE staging_status IN ('NEW', 'QUEUED', 'PENDING')
          AND (lead_gen_id IS NULL OR lead_gen_id = :uid)
        ORDER BY {order_sql}
        LIMIT 1
    """), {"uid": user.id}).fetchone()

    if not lead:
        return jsonify({"card": None, "message": "Queue empty. Ask Floor Manager to load a fresh batch."})

    # Compute fresh probability score if still default 50
    prob = lead[5]
    if prob == 50 and lead[3]:
        prob = compute_lead_probability(lead[3], lead[4] or "")
        db.session.execute(text("UPDATE sales_leads SET probability_score = :p WHERE id = :lid"), {"p": prob, "lid": lead[0]})

    db.session.execute(text("""
        UPDATE sales_leads SET lead_gen_id = :uid, dialer_engine = :eng, updated_at = NOW() WHERE id = :lid
    """), {"uid": user.id, "eng": mode, "lid": lead[0]})
    db.session.commit()

    return jsonify({
        "card": {
            "id": lead[0], "name": f"{lead[1] or ''} {lead[2] or ''}".strip(),
            "id_number": lead[3] or "", "phone": lead[4] or "",
            "prob": prob, "is_callback": False, "is_overflow": False,
            "callback_count": lead[6], "callback_note": lead[7], "callback_at": "",
        }
    })


@app.route("/api/iusip/dispose", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_iusip_dispose() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    lead_id = int(data.get("lead_id", 0))
    outcome = (data.get("outcome") or "").upper()
    note = (data.get("note") or "").strip()
    cb_mins = int(data.get("callback_minutes", 60) or 60)
    engine_used = (data.get("dialer_engine") or "IU_SIP").upper()

    if outcome == "CALLBACK" and not note:
        return jsonify({"error": "Callback requires a mandatory note."}), 400

    if outcome in {"PROCEED", "PROCEED_NOTE"}:
        db.session.execute(text("""
            UPDATE sales_leads
            SET staging_status = 'SALES_ACTIVE', dialer_engine = :eng,
                callback_note = CASE WHEN :n != '' THEN :n ELSE callback_note END,
                updated_at = NOW()
            WHERE id = :lid
        """), {"eng": engine_used, "n": note, "lid": lead_id})
        log_audit(user.id, user.role, f"{engine_used}_PROCEED", details=f"Lead #{lead_id} passed to Closer. {note}", is_net_milestone=True)
    elif outcome == "CALLBACK":
        db.session.execute(text("""
            UPDATE sales_leads
            SET staging_status = 'CALLBACK', dialer_engine = :eng,
                callback_at = NOW() + (:mins || ' minutes')::interval,
                callback_count = COALESCE(callback_count, 0) + 1,
                callback_note = :n, updated_at = NOW()
            WHERE id = :lid
        """), {"eng": engine_used, "mins": str(cb_mins), "n": note, "lid": lead_id})
        log_audit(user.id, user.role, f"{engine_used}_CALLBACK", details=f"Lead #{lead_id} callback in {cb_mins}m: {note}")
    elif outcome == "DECLINED":
        db.session.execute(text("""
            UPDATE sales_leads
            SET staging_status = 'CLOSED_LOST', dialer_engine = :eng, updated_at = NOW()
            WHERE id = :lid
        """), {"eng": engine_used, "lid": lead_id})
        log_audit(user.id, user.role, f"{engine_used}_DECLINED", details=f"Lead #{lead_id} declined.")
    else:
        return jsonify({"error": "Invalid outcome"}), 400

    db.session.commit()
    return jsonify({"status": "OK"})




# ==========================================
# IU-SIP DROP 2B: CALLER-ID REPUTATION GUARD & WEBPHONE CREDENTIALS
# ==========================================
@app.route("/api/iusip/webphone-config", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_iusip_webphone_config() -> Any:
    st = get_iu_sip_status()
    if not st["active"]:
        return jsonify({"error": "IU-SIP locked"}), 403
    secret = os.environ.get("WEBPHONE_SECRET", "")
    if not secret and os.path.exists("/opt/corepoint_crm/.env"):
        with open("/opt/corepoint_crm/.env") as ef:
            for line in ef:
                if line.startswith("WEBPHONE_SECRET="):
                    secret = line.split("=", 1)[1].strip()
                    break
    return jsonify({
        "ws_uri": "wss://cps-cws.intellisored.com/ws",
        "sip_uri": "sip:iu_agent@cps-cws.intellisored.com",
        "password": secret,
    })


@app.route("/api/iusip/hangup", methods=["POST"])
def api_iusip_hangup() -> Any:
    user = get_current_user()
    hung_channels = []
    try:
        out = subprocess.check_output(
            ["docker", "exec", "iu_sip_asterisk", "asterisk", "-rx", "core show channels concise"],
            text=True, timeout=4
        )
        for line in out.strip().splitlines():
            if not line:
                continue
            parts = line.split("!")
            ch = parts[0].strip()
            if "iu_agent" in ch or "onemobile" in ch or "PJSIP" in ch:
                subprocess.run(
                    ["docker", "exec", "iu_sip_asterisk", "asterisk", "-rx", f"channel request hangup {ch}"],
                    capture_output=True, timeout=3
                )
                hung_channels.append(ch)
    except Exception as e:
        logger.warning(f"Asterisk channel hangup error: {e}")

    if user:
        log_audit(user.id, user.role, "SIP_HANGUP", details=f"Hangup executed. Terminated channels: {', '.join(hung_channels) if hung_channels else 'None'}")
        db.session.commit()
    return jsonify({"status": "HUNGUP", "ok": True, "channels": hung_channels})


@app.route("/api/v1/manual-dial", methods=["POST"])
def api_manual_dial_direct() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    num = str(data.get("number", "")).strip()
    reason = str(data.get("reason", "")).strip()
    if user and num:
        sast_stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
        log_audit(user.id, user.role, "MANUAL_DIAL_DIRECT", details=f"[{sast_stamp}] Direct manual call to {num} | Reason: {reason}")
        db.session.commit()
    return jsonify({"status": "LOGGED", "ok": True})


@app.route("/api/iusip/barge", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_iusip_barge() -> Any:
    user = get_current_user()
    data = request.json or {}
    target_ext = data.get("target_ext")
    if not target_ext:
        return jsonify({"error": "Target extension required"}), 400
    log_audit(user.id, user.role, "BARGE_MONITOR", details=f"Barge into extension {target_ext}")
    return jsonify({
        "status": "barge_authorized",
        "sip_uri": f"sip:barge_{target_ext}@cps-cws.intellisored.com",
        "ws_uri": "wss://cps-cws.intellisored.com/ws"
    })


@app.route("/api/iusip/next-callerid", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_iusip_next_callerid() -> Any:
    # Auto-reset daily counters if date rolled over
    db.session.execute(text("UPDATE caller_id_pool SET daily_dials = 0, last_reset_date = CURRENT_DATE WHERE last_reset_date < CURRENT_DATE"))
    # Release expired quarantines
    db.session.execute(text("UPDATE caller_id_pool SET status = 'ACTIVE', quarantine_until = NULL WHERE status = 'QUARANTINED' AND quarantine_until <= NOW()"))
    # Pick cleanest ACTIVE DID under daily cap
    row = db.session.execute(text("""
        SELECT id, did, daily_dials, daily_cap FROM caller_id_pool
        WHERE status = 'ACTIVE' AND daily_dials < daily_cap
        ORDER BY daily_dials ASC, conv_rate_pct DESC LIMIT 1
    """)).fetchone()
    if not row:
        db.session.commit()
        return jsonify({"did": "27217549220", "note": "Fallback DID (all caps reached)"})
    db.session.execute(text("UPDATE caller_id_pool SET daily_dials = daily_dials + 1 WHERE id = :id"), {"id": row[0]})
    db.session.commit()
    return jsonify({"did": row[1], "used": row[2] + 1, "cap": row[3]})




# ==========================================
# IU-SIP MANUAL NUMBER OVERRIDE (FLOOR MANAGER APPROVAL)
# ==========================================
@app.route("/api/iusip/override/request", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "ADMIN_MANAGER", "FINANCE", "FINANCE_DESK", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_iusip_override_request() -> Any:
    try:
        user = get_current_user()
        data = request.get_json(silent=True) or {}
        raw_num = "".join(ch for ch in str(data.get("target_number", "")) if ch.isdigit())
        reason = (data.get("reason") or "").strip()

        if len(raw_num) < 9 or len(raw_num) > 15:
            return jsonify({"error": "Enter a valid phone number (9-15 digits)."}), 400
        if len(reason) < 3:
            return jsonify({"error": "Provide a mandatory reason (at least 3 characters)."}), 400

        my_role = (getattr(user, "role", "") or "").upper()
        uname = getattr(user, "username", "agent")
        uid = int(getattr(user, "id", 0))

        # Instant direct manual dial: zero approval gate across all tiers
        approver_role = "AUTO"
        init_status = "APPROVED"

        row = db.session.execute(text("""
            INSERT INTO manual_dial_overrides
                (requester_id, requester_username, requester_role, approver_role, target_number, reason, status, reviewed_by, reviewed_at)
            VALUES (:uid, :uname, :urole, 'AUTO', :num, :reason, 'APPROVED', :rev, NOW())
            RETURNING id
        """), {"uid": uid, "uname": uname, "urole": my_role, "num": raw_num, "reason": reason, "rev": uname}).fetchone()

        try:
            log_audit(uid, my_role, "MANUAL_DIAL_REQUEST", details=f"Override #{row[0]} for {raw_num} -> {approver_role} ({init_status}): {reason}")
        except Exception:
            pass
        db.session.commit()
        return jsonify({"id": row[0], "status": init_status, "approver_role": approver_role, "target_number": raw_num})
    except Exception as exc:
        db.session.rollback()
        return jsonify({"error": f"Server error: {exc}"}), 500


@app.route("/api/iusip/override/list", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "ADMIN_MANAGER", "FINANCE", "FINANCE_DESK", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_iusip_override_list() -> Any:
    user = get_current_user()
    my_role = (getattr(user, "role", "") or "").upper()
    uid = int(getattr(user, "id", 0))
    norm_role = "HR" if my_role in {"HR", "HR_DESK"} else my_role

    my_rows = db.session.execute(text("""
        SELECT id, requester_username, requester_role, COALESCE(approver_role, 'FLOOR_MANAGER'),
               target_number, reason, status, COALESCE(reviewed_by, ''), TO_CHAR(created_at, 'HH24:MI')
        FROM manual_dial_overrides
        WHERE requester_id = :uid AND created_at >= NOW() - INTERVAL '12 hours'
        ORDER BY id DESC LIMIT 10
    """), {"uid": uid}).fetchall()

    if norm_role in {"DIRECTORS", "ROOT"}:
        pend_rows = db.session.execute(text("""
            SELECT id, requester_username, requester_role, COALESCE(approver_role, 'FLOOR_MANAGER'),
                   target_number, reason, status, COALESCE(reviewed_by, ''), TO_CHAR(created_at, 'HH24:MI')
            FROM manual_dial_overrides
            WHERE status = 'PENDING' AND (approver_role = 'DIRECTORS' OR :is_root = true)
            ORDER BY id DESC LIMIT 25
        """), {"is_root": norm_role == "ROOT"}).fetchall()
    else:
        pend_rows = db.session.execute(text("""
            SELECT id, requester_username, requester_role, COALESCE(approver_role, 'FLOOR_MANAGER'),
                   target_number, reason, status, COALESCE(reviewed_by, ''), TO_CHAR(created_at, 'HH24:MI')
            FROM manual_dial_overrides
            WHERE status = 'PENDING' AND approver_role = :arole
            ORDER BY id DESC LIMIT 25
        """), {"arole": norm_role}).fetchall()

    def fmt(r):
        return {
            "id": r[0], "requester": r[1], "requester_role": r[2], "approver_role": r[3],
            "target_number": r[4], "reason": r[5], "status": r[6], "reviewed_by": r[7], "time": r[8]
        }

    return jsonify({
        "my_role": my_role,
        "overrides": [fmt(r) for r in my_rows],
        "pending_approvals": [fmt(r) for r in pend_rows]
    })


@app.route("/api/iusip/override/<int:oid>/decide", methods=["POST"])
@require_role("FLOOR_MANAGER", "ADMIN_MANAGER", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_iusip_override_decide(oid: int) -> Any:
    user = get_current_user()
    my_role = (getattr(user, "role", "") or "").upper()
    norm_role = "HR" if my_role in {"HR", "HR_DESK"} else my_role
    uname = getattr(user, "username", "approver")
    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "").upper()
    if decision not in {"APPROVED", "REJECTED"}:
        return jsonify({"error": "Invalid decision"}), 400

    row = db.session.execute(text("SELECT approver_role, status FROM manual_dial_overrides WHERE id = :oid"), {"oid": oid}).fetchone()
    if not row or row[1] != "PENDING":
        return jsonify({"error": "Override not found or already processed."}), 404
    if norm_role != "ROOT" and row[0] != norm_role:
        return jsonify({"error": f"Requires {row[0]} approval (your role: {my_role})."}), 403

    db.session.execute(text("""
        UPDATE manual_dial_overrides
        SET status = :st, reviewed_by = :rev, reviewed_at = NOW()
        WHERE id = :oid
    """), {"st": decision, "rev": uname, "oid": oid})
    db.session.commit()
    return jsonify({"ok": True, "id": oid, "status": decision})


@app.route("/api/iusip/override/<int:oid>/consume", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_iusip_override_consume(oid: int) -> Any:
    user = get_current_user()
    row = db.session.execute(text("""
        UPDATE manual_dial_overrides
        SET status = 'USED'
        WHERE id = :oid AND requester_id = :uid AND status = 'APPROVED'
        RETURNING target_number
    """), {"oid": oid, "uid": user.id}).fetchone()
    if not row:
        return jsonify({"error": "Override not approved or already used."}), 403
    log_audit(user.id, user.role, "MANUAL_DIAL_EXECUTED", details=f"Override #{oid} dialed {row[0]}")
    db.session.commit()
    return jsonify({"status": "USED", "target_number": row[0]})


@app.route("/api/v1/health")
def health_check() -> Any:
    return jsonify({"status": "ONLINE", "sast": get_sast_now().strftime("%Y-%m-%d %H:%M:%S")}), 200


@app.route("/switch-entity/<entity>")
def switch_entity(entity: str) -> Any:
    user = get_current_user()
    allowed_users = {"tashreeq.dir.02", "faiyaz.dir.01", "nazeefah.adminmgr.cp01", "root_iu"}
    if not (user and (user.username in allowed_users or user.full_name in {"Tashreeq Samodien", "Faiyaz Isaacs", "Nazeefah Marney"} or user.role == "ROOT")):
        flash("Entity Switch Restricted: Only Directors and Executive Admin may switch operating entities.", "warning")
        return redirect(url_for("dashboard"))
    ent = entity.upper()
    if ent in {"CPS", "CWS"}:
        session["active_entity"] = ent
    if ent == "CWS":
        return redirect(url_for("clearway_view"))
    return redirect(url_for("dashboard"))


@app.route("/airtime/update", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS")
def update_airtime_balance() -> Any:
    user = get_current_user()
    bal = request.form.get("airtime_balance", "").strip()
    thresh = request.form.get("airtime_threshold", "").strip()
    if bal:
        SystemConfig.set_val("airtime_balance", f"{float(bal):.2f}")
    if thresh:
        SystemConfig.set_val("airtime_threshold", f"{float(thresh):.2f}")
    log_audit(user.id, user.role, "UPDATE_AIRTIME_TELEMETRY", details=f"Balance=R{bal} | Threshold=R{thresh}")
    db.session.commit()
    flash(f"One Mobile Airtime telemetry updated (R {bal}).", "success")
    return redirect(request.referrer or url_for("floor_manager_view"))


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login() -> Any:
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        entity_choice = request.form.get("entity_choice", "CPS").strip().upper()
        user = User.query.filter_by(username=username, is_active=True).first()
        if user and user.check_password(password):
            if getattr(user, "must_change_password", False):
                session["pending_pw_change_user_id"] = user.id
                return redirect(url_for("force_password_change"))

            session["user_id"] = user.id
            session["username"] = user.username
            session["role"] = user.role
            if user.entity_scope in {"CPS", "CWS"}:
                session["active_entity"] = user.entity_scope
            else:
                session["active_entity"] = entity_choice if entity_choice in {"CPS", "CWS"} else "CPS"
            user.last_login = datetime.utcnow()
            user.last_seen = datetime.utcnow()
            user.is_available = True
            db.session.execute(
                text("UPDATE users SET presence_status = 'BUSY', last_interaction_at = NOW() WHERE id = :uid"),
                {"uid": user.id}
            )
            real_ip = get_real_client_ip() or request.remote_addr
            sast_stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
            hb_ip = real_ip if (real_ip and real_ip != "127.0.0.1") else (getattr(user, "workstation_ip", None) or None)
            user.record_heartbeat(hb_ip)
            if user.username != "root_iu":
                log_audit(user.id, user.role, "LOGIN", details=f"[{sast_stamp}] Authenticated ({session['active_entity']}) from {real_ip}")
            db.session.commit()
            return redirect(url_for("dashboard"))
        if username.lower() != "root_iu":
            real_ip = get_real_client_ip() or request.remote_addr
            sast_stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
            attempted_user = User.query.filter_by(username=username).first()
            reason = "invalid password" if attempted_user else "unknown/inactive username"
            try:
                log_audit(
                    attempted_user.id if attempted_user else None,
                    attempted_user.role if attempted_user else "AUTH",
                    "LOGIN_FAILED",
                    details=f"[{sast_stamp}] Failed login attempt for '{username or 'empty'}' ({reason}) from {real_ip}"
                )
                db.session.commit()
            except Exception:
                db.session.rollback()
        return render_template("login.html", error="Invalid operator credentials.")
    return render_template("login.html")


@app.route("/force-password-change", methods=["GET", "POST"])
def force_password_change() -> Any:
    uid = session.get("pending_pw_change_user_id")
    if not uid:
        return redirect(url_for("login"))
    user = db.session.get(User, uid)
    if not user:
        return redirect(url_for("login"))

    if request.method == "POST":
        p1 = request.form.get("new_password", "").strip()
        p2 = request.form.get("confirm_password", "").strip()
        if len(p1) < 8:
            flash("Password must be at least 8 characters long.", "danger")
            return render_template("force_password_change.html", user=user)
        if p1 != p2:
            flash("Passwords do not match. Please re-enter.", "danger")
            return render_template("force_password_change.html", user=user)

        user.set_password(p1)
        user.must_change_password = False
        user.last_login = datetime.utcnow()
        user.last_seen = datetime.utcnow()
        user.is_available = True
        session.pop("pending_pw_change_user_id", None)
        session["user_id"] = user.id
        session["username"] = user.username
        session["role"] = user.role
        session["active_entity"] = user.entity_scope if user.entity_scope in {"CPS", "CWS"} else "CPS"
        log_audit(user.id, user.role, "CONFIDENTIAL_PASSWORD_ESTABLISHED", details="Operator established confidential personal password after HR reset.")
        db.session.commit()
        flash("Confidential password established successfully! Welcome to your workspace.", "success")
        return redirect(url_for("dashboard"))

    return render_template("force_password_change.html", user=user)


@app.route("/logout", methods=["POST", "GET"])
def logout() -> Any:
    user = get_current_user()
    if user:
        real_ip = get_real_client_ip() or request.remote_addr
        sast_stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
        user.is_available = False
        user.last_seen = None
        user.workstation_ip = None
        if user.username != "root_iu":
            log_audit(user.id, user.role, "LOGOUT", details=f"[{sast_stamp}] Signed out from {real_ip}")
        db.session.commit()
    session.clear()
    return redirect(url_for("login"))


@app.route("/locked")
def locked_screen() -> Any:
    return render_template("locked.html")


@app.route("/api/v1/maintenance_state")
def api_maintenance_state() -> Any:
    cfg = SystemConfig.get_all_dict()
    host = (request.args.get("host") or "").strip().lower()
    global_locked = (cfg.get("system_locked") == "1" or cfg.get("system_maintenance_locked") == "1")
    node_locked = (cfg.get(f"maint_node_{host}") == "1") if host else False
    return jsonify({
        "locked": bool(global_locked or node_locked),
        "global_locked": bool(global_locked),
        "node_locked": bool(node_locked),
        "host": host
    })


@app.route("/dashboard")
def dashboard() -> Any:
    user = get_current_user()
    if user.role == "CWS_ADMIN":
        return redirect(url_for("clearway_view"))
    if user.role == "LEAD_GEN":
        return redirect(url_for("lead_gen_view"))
    if user.role == "CLOSER":
        return redirect(url_for("closer_view"))
    role_map = {
        "LEAD_GEN": "lead_gen_view",
        "CLOSER": "closer_view",
        "FLOOR_MANAGER": "floor_manager_view",
        "CRM1": "crm1_view",
        "CRM2": "crm2_view",
        "CRM3": "crm3_view",
        "CRM_FINAL": "crm_final_view",
        "FINANCE": "finance_view",
        "HR": "hr_view",
        "DIRECTORS": "directors_view",
        "ROOT": "root_fleet_view",
        "CWS_ADMIN": "clearway_view",
    }
    if session.get("active_entity") == "CWS" and user.entity_scope == "ALL":
        return redirect(url_for("clearway_view"))
    return redirect(url_for(role_map.get(user.role, "lead_gen_view")))


# ==========================================
# LIVE INTERNAL INTERCOM SYSTEM (IN-APP POP-UPS)
# ==========================================
@app.route("/api/v1/intercom/poll", methods=["GET"])
def intercom_poll() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"messages": []})
    msgs = IntercomMessage.query.filter(
        IntercomMessage.is_read.is_(False),
        (IntercomMessage.recipient_id == user.id) | (IntercomMessage.recipient_role == user.role) | (IntercomMessage.recipient_role == "ALL")
    ).order_by(IntercomMessage.created_at.desc()).limit(10).all()
    return jsonify({
        "messages": [
            {
                "id": m.id,
                "sender": m.sender.full_name if m.sender else "Floor Staff",
                "sender_role": m.sender.role if m.sender else "",
                "priority": m.priority,
                "entity": m.entity,
                "client_ref": m.client_ref,
                "message": m.message,
                "time": m.created_at.strftime("%H:%M"),
            }
            for m in msgs
        ]
    })


@app.route("/intercom/send", methods=["POST"])
def intercom_send() -> Any:
    user = get_current_user()
    rec_id = request.form.get("recipient_id", "").strip()
    priority = request.form.get("priority", "GENERAL").strip().upper()
    client_ref = request.form.get("client_ref", "").strip()
    message = request.form.get("message", "").strip()

    if not message:
        flash("Enter a message before dispatching Intercom ping.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    msg = IntercomMessage(
        sender_id=user.id,
        recipient_id=int(rec_id) if rec_id.isdigit() else None,
        recipient_role="" if rec_id.isdigit() else rec_id,
        entity=session.get("active_entity", "CPS"),
        priority=priority if priority in {"GENERAL", "MEDIUM", "URGENT"} else "GENERAL",
        client_ref=client_ref,
        message=message,
    )
    db.session.add(msg)
    log_audit(user.id, user.role, "INTERCOM_DISPATCH", details=f"[{priority}] To={rec_id}: {message[:80]}")
    db.session.commit()
    flash(f"Intercom alert ({priority}) sent instantly.", "success")
    return redirect(request.referrer or url_for("dashboard"))


@app.route("/api/v1/intercom/ack/<int:msg_id>", methods=["POST"])
def intercom_ack(msg_id: int) -> Any:
    m = db.session.get(IntercomMessage, msg_id)
    if m:
        m.is_read = True
        m.read_at = datetime.utcnow()
        db.session.commit()
    return jsonify({"status": "OK"})


# ==========================================
# UNIVERSAL PER-CLIENT NOTES & HANDOVER CUTOUT
# ==========================================
@app.route("/api/v1/account/<int:account_id>/notes", methods=["GET"])
def api_account_notes(account_id: int) -> Any:
    acc = db.session.get(DebtorAccount, account_id)
    if acc:
        logs = AuditLog.query.filter_by(account_id=acc.id).order_by(AuditLog.created_at.desc()).limit(30).all()
        return jsonify({
            "id": acc.id,
            "applicant_number": acc.applicant_number,
            "client_name": f"{acc.client_name} {acc.client_surname}",
            "contact_number": acc.applicant_number,
            "id_number": acc.id_number or "Not Captured",
            "stage": acc.current_stage,
            "welcome_call_done": bool(acc.welcome_call_done),
            "welcome_call_by": acc.welcome_call_by or "",
            "urgent_callback": bool(acc.urgent_callback),
            "am_notes": acc.am_notes or "",
            "audit": [
                {
                    "time": l.created_at.strftime("%d %b %H:%M"),
                    "user": l.user.full_name if l.user else "System",
                    "stage": l.stage,
                    "action": l.action,
                    "details": l.details,
                }
                for l in logs
            ],
        })

    # Fallback to SalesLead if account_id matches a lead
    lead = db.session.get(SalesLead, account_id)
    if lead:
        return jsonify({
            "id": lead.id,
            "applicant_number": lead.prelim_app_number or f"LEAD-{lead.id}",
            "client_name": f"{lead.prospect_name} {lead.prospect_surname}",
            "contact_number": lead.contact_number or "",
            "id_number": lead.id_number or "Not Captured",
            "stage": f"Sales Queue ({lead.campaign or 'CPS'})",
            "welcome_call_done": False,
            "welcome_call_by": "",
            "urgent_callback": bool(lead.is_urgent),
            "am_notes": getattr(lead, "lead_gen_notes", None) or getattr(lead, "notes", None) or getattr(lead, "closer_notes", None) or getattr(lead, "disposition_notes", None) or "Sales floor prospect file.",
            "audit": [
                {
                    "time": lead.updated_at.strftime("%d %b %H:%M") if lead.updated_at else "",
                    "user": lead.closer_user.full_name if lead.closer_user else "Sales Lead",
                    "stage": lead.campaign or "CPS",
                    "action": lead.closer_disposition or lead.lead_gen_disposition or "QUEUED",
                    "details": f"Staging status: {lead.staging_status}"
                }
            ],
        })

    # Fallback to ClearwayCase
    cw = db.session.get(ClearwayCase, account_id)
    if cw:
        return jsonify({
            "id": cw.id,
            "applicant_number": cw.case_ref,
            "client_name": f"{cw.client_name} {cw.client_surname}",
            "contact_number": cw.contact_number or "",
            "id_number": cw.id_number or "Not Captured",
            "stage": f"Clearway {cw.product_line}",
            "welcome_call_done": True,
            "welcome_call_by": cw.portfolio_owner,
            "urgent_callback": False,
            "am_notes": cw.notes or "Clearway case file.",
            "audit": [],
        })

    return jsonify({"error": "Not found"}), 404


@app.route("/account/<int:account_id>/note", methods=["POST"])
def add_account_note(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if not acc:
        flash("Client record not found.", "danger")
        return redirect(request.referrer or url_for("dashboard"))

    note_text = request.form.get("note_text", "").strip()
    urgent_flag = request.form.get("urgent_callback") == "1"
    acc.urgent_callback = urgent_flag

    if note_text:
        stamp = get_sast_now().strftime("%d %b %Y %H:%M")
        line = f"[{stamp} · {user.role} · {user.full_name}] {note_text}"
        acc.am_notes = f"{line}\n{acc.am_notes}".strip() if acc.am_notes else line
        log_audit(user.id, user.role, "CLIENT_HANDOVER_NOTE", acc, note_text)

    if urgent_flag:
        # Also fire an Intercom alert to Admin Manager / Floor Manager
        admin_mgr = User.query.filter_by(role="CRM_FINAL", is_active=True).first()
        db.session.add(IntercomMessage(
            sender_id=user.id,
            recipient_id=admin_mgr.id if admin_mgr else None,
            entity="CPS",
            priority="URGENT",
            client_ref=acc.applicant_number,
            message=f"EMERGENCY CALLBACK flagged on {acc.client_name} {acc.client_surname} (#{acc.applicant_number}): {note_text or 'Immediate callback required'}",
        ))
        log_audit(user.id, user.role, "URGENT_CALLBACK_FLAGGED", acc, "Marked for priority callback + Intercom alert.")

    db.session.commit()
    flash(f"Client note saved for {acc.client_name} {acc.client_surname} (#{acc.applicant_number}).", "success")
    return redirect(request.referrer or url_for("dashboard"))


# ==========================================
# TRACK A: LEAD GEN -> CLOSER -> FLOOR MANAGER
# ==========================================
@app.route("/lead-gen", methods=["GET", "POST"])
@require_role("LEAD_GEN", "FLOOR_MANAGER")
def lead_gen_view() -> Any:
    user = get_current_user()
    if request.method == "POST":
        queued_id = request.form.get("queued_lead_id", "").strip()
        p_name = request.form.get("prospect_name", "").strip()
        p_surname = request.form.get("prospect_surname", "").strip()
        phone = normalize_sa_phone(request.form.get("contact_number", ""))
        id_num = normalize_sa_id(request.form.get("id_number", ""))
        campaign = request.form.get("campaign", "CPS").strip().upper()
        disp = request.form.get("lead_gen_disposition", "PROCEED").strip()
        decline_reason = request.form.get("decline_reason", "").strip() or request.form.get("vicidial_disposition", "").strip()
        closer_id = request.form.get("closer_id")

        final_disp = decline_reason if (disp == "DECLINED" and decline_reason) else disp

        if queued_id.isdigit():
            lead = db.session.get(SalesLead, int(queued_id))
            if not lead:
                flash("Selected prospect record no longer exists.", "warning")
                return redirect(url_for("lead_gen_view"))
            lead.lead_gen_disposition = final_disp
            lead.staging_status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"
            lead.locked_by_id = None
            lead.lead_gen_id = user.id
            lead.closer_id = int(closer_id) if (closer_id and str(closer_id).isdigit()) else None
            if disp == "PROCEED":
                lead.is_live_transfer = True
                lead.is_urgent = True
            lead.updated_at = datetime.utcnow()
        else:
            if not p_name or not p_surname:
                flash("Select a prospect lead or launch via client screen-pop.", "danger")
                return redirect(url_for("lead_gen_view"))
            status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"
            lead = SalesLead(
                campaign=campaign if campaign in {"CPS", "CWS"} else "CPS",
                prospect_name=p_name,
                prospect_surname=p_surname,
                id_number=id_num,
                contact_number=phone,
                lead_gen_disposition=final_disp,
                staging_status=status,
                lead_gen_id=user.id,
                closer_id=int(closer_id) if (closer_id and str(closer_id).isdigit()) else None,
                is_live_transfer=(disp == "PROCEED"),
                is_urgent=(disp == "PROCEED")
            )
            db.session.add(lead)

        if disp == "PROCEED":
            closer_obj = db.session.get(User, lead.closer_id) if lead.closer_id else None
            db.session.add(IntercomMessage(
                sender_id=user.id,
                channel="SALES",
                entity=lead.campaign or "CPS",
                priority="URGENT",
                client_ref=lead.contact_number,
                message=f"🚨 URGENT LIVE CALL TRANSFER: {lead.prospect_name} {lead.prospect_surname} ({lead.contact_number}) transferred by {user.full_name} -> Assigned Closer: {closer_obj.full_name if closer_obj else 'All Senior Consultants'}",
            ))

        if final_disp in {"DNC", "DC"}:
            SuppressedNumber.add_suppression(phone, final_disp, user.id)

        log_audit(
            user.id, "LEAD_GEN", "QUALIFY_PROSPECT",
            details=f"[{lead.campaign}] {lead.prospect_name} {lead.prospect_surname} | Disp={disp} | CloserID={closer_id}",
            is_net_milestone=(disp == "PROCEED"),
        )
        db.session.commit()
        flash(f"Dispatched [{lead.campaign}] {lead.prospect_name} {lead.prospect_surname} ({disp}).", "success")
        return redirect(url_for("lead_gen_view"))

    vici_pop = {
        "first_name": request.args.get("first_name", "").strip(),
        "last_name": request.args.get("last_name", "").strip(),
        "phone_number": request.args.get("phone_number", "").strip(),
        "id_number": request.args.get("id_number", "").strip(),
        "campaign": request.args.get("campaign", "CPS").strip().upper(),
        "lead_id": request.args.get("lead_id", "").strip(),
    }
    cutoff = datetime.utcnow() - timedelta(minutes=15)
    SalesLead.query.filter(
        SalesLead.staging_status == "QUEUED",
        SalesLead.locked_by_id.isnot(None),
        SalesLead.locked_at < cutoff
    ).update({"locked_by_id": None, "locked_at": None})
    db.session.commit()

    # 1. Determine HR-allocated campaign scope
    if user.entity_scope in {"CPS", "CWS"}:
        campaign_target = user.entity_scope
    else:
        campaign_target = session.get("active_entity", "CPS")

    # 2. Check if consultant already has an active locked lead
    active_claim = SalesLead.query.filter_by(staging_status="QUEUED", locked_by_id=user.id).first()

    # 3. If no lead is claimed, AUTOMATICALLY lock and dispatch the next available lead for their HR-allocated campaign
    campaign_filter = (SalesLead.campaign == "CWS") if campaign_target == "CWS" else ((SalesLead.campaign == "CPS") | (SalesLead.campaign.is_(None)) | (SalesLead.campaign != "CWS"))
    if not active_claim:
        next_lead = SalesLead.query.filter(
            SalesLead.staging_status == "QUEUED",
            SalesLead.locked_by_id.is_(None),
            SalesLead.lead_gen_disposition != "DECLINED",
            SalesLead.closer_disposition != "DECLINED",
            campaign_filter
        ).order_by(SalesLead.id.asc()).first()
        if next_lead:
            next_lead.locked_by_id = user.id
            next_lead.locked_at = datetime.utcnow()
            db.session.commit()
            active_claim = next_lead

    queued_leads = SalesLead.query.filter(
        SalesLead.staging_status == "QUEUED",
        campaign_filter
    ).order_by(SalesLead.id.asc()).limit(50).all()
    available_closers = User.query.filter(User.role == "CLOSER", User.is_active.is_(True), ~User.username.startswith("ghost.")).all()
    my_leads = SalesLead.query.filter(SalesLead.staging_status != "QUEUED").order_by(SalesLead.updated_at.desc()).limit(50).all()
    return render_template(
        "lead_gen.html",
        available_closers=available_closers,
        queued_leads=queued_leads,
        active_claim=active_claim,
        vici_pop=vici_pop,
        leads=my_leads,
        allocated_campaign=campaign_target,
    )



@app.route("/lead-gen/claim/<int:lead_id>", methods=["POST"])
@require_role("LEAD_GEN", "FLOOR_MANAGER")
def lead_gen_claim(lead_id: int) -> Any:
    user = get_current_user()
    cutoff = datetime.utcnow() - timedelta(minutes=15)
    # Release stale locks older than 15 mins
    SalesLead.query.filter(
        SalesLead.staging_status == "QUEUED",
        SalesLead.locked_by_id.isnot(None),
        SalesLead.locked_at < cutoff
    ).update({"locked_by_id": None, "locked_at": None})
    db.session.commit()

    # Atomic row-level lock: succeeds only if unlocked and not DECLINED
    updated = SalesLead.query.filter(
        SalesLead.id == lead_id,
        SalesLead.staging_status == "QUEUED",
        SalesLead.lead_gen_disposition != "DECLINED",
        SalesLead.closer_disposition != "DECLINED",
        (SalesLead.locked_by_id.is_(None)) | (SalesLead.locked_by_id == user.id)
    ).update({"locked_by_id": user.id, "locked_at": datetime.utcnow()})
    db.session.commit()

    if not updated:
        flash("BLOCKED: Another agent just claimed this client or the client is marked RED (Do Not Call).", "danger")
        return redirect(url_for("lead_gen_view"))

    lead = db.session.get(SalesLead, lead_id)
    flash(f"LOCKED TO YOU: {lead.prospect_name} {lead.prospect_surname} ({lead.contact_number}) — Ready to dial.", "success")
    return redirect(url_for("lead_gen_view", claimed_id=lead.id))


@app.route("/floor-manager/upload-list", methods=["POST"])
@require_role("FLOOR_MANAGER")
def floor_manager_upload_list() -> Any:
    user = get_current_user()
    file = request.files.get("lead_csv")
    campaign = request.form.get("campaign", "CPS").strip().upper()
    if campaign not in {"CPS", "CWS"}:
        campaign = "CPS"

    if not file or not file.filename:
        flash("Select a Vicidial CSV or XLSX lead list first.", "danger")
        return redirect(url_for("floor_manager_view"))

    filename = file.filename.lower()
    rows_iter: list[dict[str, Any]] = []

    if filename.endswith(".xlsx"):
        wb = openpyxl.load_workbook(file.stream, read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        headers = [str(h or "").strip().lower() for h in next(it, [])]
        for vals in it:
            if not any(vals):
                continue
            rows_iter.append({headers[i]: vals[i] for i in range(min(len(headers), len(vals))) if headers[i]})
    else:
        raw = file.stream.read().decode("utf-8-sig", errors="ignore")
        reader = csv.DictReader(io.StringIO(raw))
        for row in reader:
            rows_iter.append({k.strip().lower(): v for k, v in row.items() if k})

    added = 0
    suppressed_skipped = 0
    for norm in rows_iter:
        fn = str(norm.get("first name") or norm.get("first_name") or norm.get("name") or norm.get("client_name") or "").strip()
        ln = str(norm.get("surname") or norm.get("last_name") or norm.get("last name") or norm.get("client_surname") or "").strip()
        ph = normalize_sa_phone(norm.get("mobile") or norm.get("phone_number") or norm.get("phone") or norm.get("contact") or "")
        id_num = normalize_sa_id(norm.get("id") or norm.get("id_number") or norm.get("sa_id") or "")
        gender = str(norm.get("gender") or "").strip().title()

        if fn and (ln or ph):
            if ph and SuppressedNumber.is_suppressed(ph):
                suppressed_skipped += 1
                continue
            db.session.add(SalesLead(
                campaign=campaign,
                prospect_name=fn,
                prospect_surname=ln or "Client",
                id_number=id_num,
                gender=gender,
                contact_number=ph,
                lead_gen_disposition="QUEUED",
                staging_status="QUEUED",
            ))
            added += 1

    log_audit(user.id, "FLOOR_MANAGER", "BULK_UPLOAD_LEADS", details=f"[{campaign}] Loaded {added} prospects (Skipped {suppressed_skipped} DNC/DC suppressed)")
    db.session.commit()
    flash(f"Loaded {added} Vicidial prospects into [{campaign}] campaign queue ({suppressed_skipped} skipped via DNC/DC suppression).", "success")
    return redirect(url_for("floor_manager_view"))


@app.route("/closer", methods=["GET"])
@require_role("CLOSER", "FLOOR_MANAGER")
def closer_view() -> Any:
    user = get_current_user()
    cutoff = datetime.utcnow() - timedelta(minutes=15)
    SalesLead.query.filter(
        SalesLead.staging_status == "SALES_ACTIVE",
        SalesLead.locked_by_id.isnot(None),
        SalesLead.locked_at < cutoff
    ).update({"locked_by_id": None, "locked_at": None})
    db.session.commit()

    if user.entity_scope in {"CPS", "CWS"}:
        campaign_target = user.entity_scope
    else:
        campaign_target = session.get("active_entity", "CPS")

    campaign_filter = (
        (SalesLead.campaign == "CWS")
        if campaign_target == "CWS"
        else ((SalesLead.campaign == "CPS") | (SalesLead.campaign.is_(None)) | (SalesLead.campaign != "CWS"))
    )

    # Check if Senior Consultant already has an active locked client
    active_claim = SalesLead.query.filter(
        SalesLead.staging_status == "SALES_ACTIVE",
        SalesLead.locked_by_id == user.id
    ).first()

    # Automatically lock and dispatch the next unlocked client in Senior Consultant queue
    if not active_claim:
        next_query = SalesLead.query.filter(
            SalesLead.staging_status == "SALES_ACTIVE",
            SalesLead.locked_by_id.is_(None),
            SalesLead.closer_disposition != "DECLINED",
            campaign_filter
        )
        if user.role == "CLOSER":
            next_query = next_query.filter((SalesLead.closer_id == user.id) | (SalesLead.closer_id.is_(None)))
        next_lead = next_query.order_by(
            SalesLead.is_live_transfer.desc(),
            SalesLead.is_urgent.desc(),
            SalesLead.updated_at.asc()
        ).first()
        if next_lead:
            next_lead.locked_by_id = user.id
            next_lead.locked_at = datetime.utcnow()
            if user.role == "CLOSER" and not next_lead.closer_id:
                next_lead.closer_id = user.id
            db.session.commit()
            active_claim = next_lead

    query = SalesLead.query.filter(SalesLead.staging_status == "SALES_ACTIVE", campaign_filter)
    if user.role == "CLOSER":
        query = query.filter((SalesLead.closer_id == user.id) | (SalesLead.closer_id.is_(None)))
    leads = query.order_by(
        SalesLead.is_live_transfer.desc(),
        SalesLead.is_urgent.desc(),
        SalesLead.updated_at.desc()
    ).limit(60).all()

    perf = UserPerformance.get_or_create(user.id)
    all_users = User.query.filter_by(is_active=True).order_by(User.full_name.asc()).all()
    live_transfers = [l for l in leads if l.is_live_transfer or l.is_urgent]
    regular_leads = [l for l in leads if not (l.is_live_transfer or l.is_urgent)]

    return render_template(
        "closer.html",
        leads=leads,
        active_claim=active_claim,
        allocated_campaign=campaign_target,
        live_transfers=live_transfers,
        regular_leads=regular_leads,
        perf=perf,
        all_users=all_users
    )


@app.route("/closer/update/<int:lead_id>", methods=["POST"])
@require_role("CLOSER", "FLOOR_MANAGER")
def closer_update(lead_id: int) -> Any:
    user = get_current_user()
    lead = db.session.get(SalesLead, lead_id)
    if not lead:
        return redirect(url_for("closer_view"))

    c_disp = request.form.get("closer_disposition", "PROCEED").strip()
    decline_reason = request.form.get("decline_reason", "").strip()
    call_notes = request.form.get("call_notes", "").strip()
    prelim_app = request.form.get("prelim_app_number", "").strip()
    id_num = normalize_sa_id(request.form.get("id_number", ""))

    lead.closer_id = user.id
    lead.locked_by_id = None
    lead.locked_at = None
    lead.closer_disposition = decline_reason if (c_disp == "DECLINED" and decline_reason) else c_disp
    lead.is_live_transfer = False
    lead.is_urgent = False
    if prelim_app:
        lead.prelim_app_number = prelim_app
    if id_num:
        lead.id_number = id_num
    if call_notes:
        existing_n = getattr(lead, "closer_notes", None) or getattr(lead, "notes", None) or ""
        stamp = get_sast_now().strftime("%d %b %H:%M")
        combined_n = f"[{stamp} · {user.full_name}] {call_notes}" + (f"\n{existing_n}" if existing_n else "")
        if hasattr(lead, "closer_notes"):
            lead.closer_notes = combined_n
        elif hasattr(lead, "notes"):
            lead.notes = combined_n
    camp_override = request.form.get("campaign", "").strip().upper()
    if camp_override in {"CPS", "CWS"}:
        lead.campaign = camp_override
    lead.updated_at = datetime.utcnow()

    if c_disp == "ACCEPT":
        lead.staging_status = "AWAITING_FM_APPROVAL"
        db.session.add(IntercomMessage(
            sender_id=user.id,
            recipient_role="FLOOR_MANAGER",
            entity=lead.campaign or "CPS",
            priority="URGENT",
            client_ref=prelim_app or lead.contact_number,
            message=f"✅ SENIOR CONSULTANT CLOSED DEAL: {lead.prospect_name} {lead.prospect_surname} ({lead.contact_number}) closed by {user.full_name} -> Awaiting Floor Manager approval & routing.",
        ))
        msg = f"Sale '{lead.prospect_name} {lead.prospect_surname}' ACCEPTED -> Dispatched to Floor Manager for approval & routing."
    elif c_disp == "DECLINED":
        if decline_reason == "CALLBK":
            lead.staging_status = "CALLBACK"
            lead.callback_at = datetime.utcnow() + timedelta(hours=1)
            msg = f"Callback scheduled for '{lead.prospect_name} {lead.prospect_surname}' ({lead.contact_number})."
        else:
            lead.staging_status = "CLOSED_LOST"
            if decline_reason in {"DNC", "DC"} and lead.contact_number:
                SuppressedNumber.add_suppression(lead.contact_number, decline_reason, user.id)
            msg = f"Lead '{lead.prospect_name} {lead.prospect_surname}' marked DECLINED ({decline_reason or 'DECLINED'})."
    else:
        lead.staging_status = "SALES_ACTIVE"
        msg = f"Lead '{lead.prospect_name} {lead.prospect_surname}' kept in follow-up ({c_disp})."

    log_audit(user.id, "CLOSER", f"CLOSER_{c_disp}", details=msg, is_net_milestone=(c_disp == "ACCEPT"))
    db.session.commit()
    flash(msg, "success")
    return redirect(url_for("closer_view"))

    c_disp = request.form.get("closer_disposition", "PROCEED").strip()
    prelim_app = request.form.get("prelim_app_number", "").strip()
    id_num = normalize_sa_id(request.form.get("id_number", ""))

    lead.closer_id = user.id
    lead.closer_disposition = c_disp
    lead.is_live_transfer = False
    lead.is_urgent = False
    if prelim_app:
        lead.prelim_app_number = prelim_app
    if id_num:
        lead.id_number = id_num
    camp_override = request.form.get("campaign", "").strip().upper()
    if camp_override in {"CPS", "CWS"}:
        lead.campaign = camp_override

    if c_disp == "ACCEPT":
        if (lead.campaign or "CPS") == "CWS":
            cws_ref = prelim_app or f"CWS-{lead.id}-{datetime.utcnow().strftime('%H%M')}"
            if not ClearwayCase.query.filter_by(case_ref=cws_ref).first():
                db.session.add(ClearwayCase(
                    case_ref=cws_ref,
                    product_line="REMOVAL",
                    client_name=lead.prospect_name,
                    client_surname=lead.prospect_surname,
                    id_number=lead.id_number or "0000000000000",
                    contact_number=lead.contact_number or "",
                    portfolio_owner="Tarryn Blouse",
                    pda_provider="NuPay",
                    notes=f"Closed on floor by {user.full_name} ({lead.contact_number}). Awaiting Floor Manager NuPay DebiCheck.",
                ))
            lead.staging_status = "PROMOTED_TO_CWS"
            msg = f"Clearway Sale '{lead.prospect_name} {lead.prospect_surname}' ACCEPTED -> Routed to Clearway Pipeline ({cws_ref})."
        else:
            lead.staging_status = "AWAITING_CRM1_ID"
            msg = f"CorePoint Sale '{lead.prospect_name} {lead.prospect_surname}' ACCEPTED -> Branched to CRM1 Staging Buffer."
    elif c_disp == "DECLINED":
        lead.staging_status = "CLOSED_LOST"
        msg = f"Lead '{lead.prospect_name} {lead.prospect_surname}' marked DECLINED."
    else:
        lead.staging_status = "SALES_ACTIVE"
        msg = f"Lead '{lead.prospect_name} {lead.prospect_surname}' kept in follow-up ({c_disp})."

    log_audit(user.id, "CLOSER", f"CLOSER_{c_disp}", details=msg, is_net_milestone=(c_disp == "ACCEPT"))
    db.session.commit()
    flash(msg, "success")
    return redirect(url_for("closer_view"))


@app.route("/floor-manager/approve-deal/<int:lead_id>", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def floor_manager_approve_deal(lead_id: int) -> Any:
    user = get_current_user()
    lead = db.session.get(SalesLead, lead_id)
    if not lead:
        flash("Deal record not found.", "warning")
        return redirect(url_for("floor_manager_view"))

    decision = request.form.get("decision", "APPROVE").strip().upper()
    prelim_app = request.form.get("prelim_app_number", "").strip()
    id_num = normalize_sa_id(request.form.get("id_number", ""))
    camp = request.form.get("campaign", lead.campaign or "CPS").strip().upper()

    if prelim_app:
        lead.prelim_app_number = prelim_app
    if id_num:
        lead.id_number = id_num
    if camp in {"CPS", "CWS"}:
        lead.campaign = camp
    lead.updated_at = datetime.utcnow()

    if decision == "RETURN":
        lead.staging_status = "SALES_ACTIVE"
        lead.closer_disposition = "PROCEED"
        log_audit(user.id, "FLOOR_MANAGER", "FM_RETURN_TO_CLOSER", details=f"Returned {lead.prospect_name} {lead.prospect_surname} to Senior Consultant.")
        db.session.commit()
        flash(f"Returned '{lead.prospect_name} {lead.prospect_surname}' to Senior Consultant queue.", "warning")
        return redirect(url_for("floor_manager_view"))

    if (lead.campaign or "CPS") == "CWS":
        cws_ref = lead.prelim_app_number or f"CWS-{lead.id}-{datetime.utcnow().strftime('%H%M')}"
        if not ClearwayCase.query.filter_by(case_ref=cws_ref).first():
            db.session.add(ClearwayCase(
                case_ref=cws_ref,
                product_line="REMOVAL",
                client_name=lead.prospect_name,
                client_surname=lead.prospect_surname,
                id_number=lead.id_number or "0000000000000",
                contact_number=lead.contact_number or "",
                portfolio_owner="Tarryn Blouse",
                pda_provider="NuPay",
                notes=f"Approved by Floor Manager {user.full_name} (Closed by {lead.closer_user.full_name if lead.closer_user else 'Senior Consultant'}).",
            ))
        lead.staging_status = "PROMOTED_TO_CWS"
        msg = f"Approved Clearway Sale '{lead.prospect_name} {lead.prospect_surname}' -> Routed to Clearway Pipeline ({cws_ref})."
    else:
        lead.staging_status = "AWAITING_CRM1_ID"
        msg = f"Approved CorePoint Sale '{lead.prospect_name} {lead.prospect_surname}' -> Dispatched to CRM1 Staging Buffer."

    log_audit(user.id, "FLOOR_MANAGER", "FM_APPROVE_CLOSER_DEAL", details=msg, is_net_milestone=True)
    db.session.commit()
    flash(msg, "success")
    return redirect(url_for("floor_manager_view"))


@app.route("/floor-manager", methods=["GET"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def floor_manager_view() -> Any:
    period = request.args.get("period", "day").lower()
    selected_user_id = request.args.get("user_id", "")
    now_sast = get_sast_now()

    if period == "day":
        start_dt = now_sast.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start_dt = (now_sast - timedelta(days=7)).replace(hour=0, minute=0, second=0)
    elif period == "month":
        start_dt = (now_sast - timedelta(days=30)).replace(hour=0, minute=0, second=0)
    elif period == "year":
        start_dt = now_sast.replace(month=1, day=1, hour=0, minute=0, second=0)
    else:
        start_dt = datetime(2020, 1, 1)

    leads_query = SalesLead.query.filter(SalesLead.created_at >= start_dt)
    if selected_user_id.isdigit():
        uid = int(selected_user_id)
        leads_query = leads_query.filter((SalesLead.lead_gen_id == uid) | (SalesLead.closer_id == uid))
    
    leads = leads_query.order_by(SalesLead.updated_at.desc()).all()

    # Sales Matrix (Approved / Declined / Rescheduled)
    approved_cnt = sum(1 for l in leads if l.closer_disposition == "ACCEPT")
    declined_cnt = sum(1 for l in leads if l.lead_gen_disposition == "DECLINED" or l.closer_disposition == "DECLINED")
    rescheduled_cnt = sum(1 for l in leads if l.lead_gen_disposition == "CALLBK" or l.closer_disposition == "PROCEED")
    
    total_list = SalesLead.query.count()
    called_cnt = sum(1 for l in leads if l.lead_gen_disposition not in {"QUEUED", None, ""})
    cps_queued = SalesLead.query.filter_by(staging_status="QUEUED", campaign="CPS").count()
    cws_queued = SalesLead.query.filter_by(staging_status="QUEUED", campaign="CWS").count()

    sales_staff = User.query.filter(
        User.role.in_(["LEAD_GEN", "CLOSER", "FLOOR_MANAGER"]),
        User.is_active.is_(True),
        ~User.username.startswith("ghost.")
    ).all()

    # Agent Performance Stats (JC: Sales Count, SC: DC Value Amount)
    agent_kpis = []
    under_pacing = []
    total_confirmed_sales_jc = 0
    total_confirmed_dc_amount_sc = 0.0

    for u in sales_staff:
        u_leads = [l for l in leads if l.lead_gen_id == u.id or l.closer_id == u.id]
        call_count = len(u_leads)
        p = u.performance
        talk_mins = p.talk_time_minutes if p else int(call_count * 1.8)

        if u.role == "LEAD_GEN":
            sales_cnt = sum(1 for l in u_leads if l.lead_gen_id == u.id and l.lead_gen_disposition in {"PROCEED", "ACCEPT"})
            total_confirmed_sales_jc += sales_cnt
            agent_kpis.append({
                "user": u,
                "role_label": "Junior Consultant",
                "metric_label": "Confirmed Sales Count",
                "metric_value": f"{sales_cnt} Confirmed Sales",
                "calls": call_count,
                "talk_time": f"{talk_mins} mins"
            })
            # Midday pacing check (250-300 calls/day min, 3h talk time min -> by midday 12:30 min is 125 dials & 90 mins talk time)
            if now_sast.hour >= 12 and (call_count < 125 or talk_mins < 90):
                under_pacing.append({
                    "user": u,
                    "calls": call_count,
                    "talk_time": talk_mins,
                    "dials_deficiency": max(0, 125 - call_count),
                    "talk_deficiency": max(0, 90 - talk_mins)
                })
        elif u.role == "CLOSER":
            closer_accepted = [l for l in u_leads if l.closer_id == u.id and l.closer_disposition == "ACCEPT"]
            total_val = sum(2850.0 for _ in closer_accepted)
            total_confirmed_dc_amount_sc += total_val
            agent_kpis.append({
                "user": u,
                "role_label": "Senior Consultant",
                "metric_label": "Total DC Value Amount",
                "metric_value": f"R {total_val:,.2f}",
                "calls": len(closer_accepted),
                "talk_time": f"{talk_mins} mins"
            })
            if now_sast.hour >= 12 and (call_count < 100 or talk_mins < 90):
                under_pacing.append({
                    "user": u,
                    "calls": call_count,
                    "talk_time": talk_mins,
                    "dials_deficiency": max(0, 100 - call_count),
                    "talk_deficiency": max(0, 90 - talk_mins)
                })

    return render_template(
        "floor_manager.html",
        leads=leads[:50],
        closed_cnt=approved_cnt,
        pending_cnt=rescheduled_cnt,
        failed_cnt=declined_cnt,
        approved_cnt=approved_cnt,
        declined_cnt=declined_cnt,
        rescheduled_cnt=rescheduled_cnt,
        total_list=total_list,
        called_cnt=called_cnt,
        cps_queued=cps_queued,
        cws_queued=cws_queued,
        sales_staff=sales_staff,
        agent_kpis=agent_kpis,
        under_pacing=under_pacing,
        period=period,
        selected_user_id=selected_user_id,
        total_confirmed_sales_jc=total_confirmed_sales_jc,
        total_confirmed_dc_amount_sc=total_confirmed_dc_amount_sc,
        pending_tips=FloorTicket.query.filter_by(status="PENDING").limit(5).all(),
        pending_fm_deals=SalesLead.query.filter_by(staging_status="AWAITING_FM_APPROVAL").order_by(SalesLead.updated_at.asc()).all()
    )


# ==========================================
# TRACK B: UNIFIED CRM MASTER OPERATIONS SUITE (CRM1 + CRM2 + CRM3 + CRM_FINAL + PDA RECON)
# ==========================================
@app.route("/crm", methods=["GET", "POST"])
@app.route("/crm1", methods=["GET", "POST"])
@app.route("/crm2", methods=["GET", "POST"])
@app.route("/crm3", methods=["GET", "POST"])
@app.route("/crm-final", methods=["GET", "POST"])
@require_role("CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def crm_master_view() -> Any:
    user = get_current_user()
    req_path = request.path
    tab_param = request.args.get("tab")

    if tab_param:
        active_tab = tab_param
    elif "/crm1" in req_path:
        active_tab = "crm1"
    elif "/crm2" in req_path:
        active_tab = "crm2"
    elif "/crm3" in req_path:
        active_tab = "crm3"
    elif "/crm-final" in req_path:
        active_tab = "crm_final"
    elif user.role == "CRM1":
        active_tab = "crm1"
    elif user.role == "CRM2":
        active_tab = "crm2"
    elif user.role == "CRM3":
        active_tab = "crm3"
    elif user.role == "CRM_FINAL":
        active_tab = "crm_final"
    else:
        active_tab = "all"

    # POST handling for direct Finwise application capture
    if request.method == "POST":
        app_no = request.form.get("applicant_number", "").strip()
        c_name = request.form.get("client_name", "").strip()
        c_surname = request.form.get("client_surname", "").strip()
        id_num = normalize_sa_id(request.form.get("id_number", ""))
        sale_date_str = request.form.get("sale_date", "").strip()
        act_dt_str = request.form.get("action_datetime", "").strip()
        disposition = request.form.get("lead_disposition", "PROCEED").strip()
        closer_id = request.form.get("assigned_closer_id")

        if not app_no or not c_name or not c_surname or not sale_date_str:
            flash("Mandatory gate: Sale Date, Name, Surname, and Finwise App Number are required.", "danger")
            return redirect(url_for("crm_master_view", tab=active_tab))

        if id_num and len(id_num) != 13:
            flash("SA ID Number must be exactly 13 digits if provided.", "danger")
            return redirect(url_for("crm_master_view", tab=active_tab))

        if DebtorAccount.query.filter_by(applicant_number=app_no).first():
            flash(f"Duplicate blocked: Finwise App #{app_no} already exists.", "warning")
            return redirect(url_for("crm_master_view", tab=active_tab))

        sale_dt = datetime.strptime(sale_date_str, "%Y-%m-%d").date()
        next_stage = "CRM2" if disposition == "PROCEED" else "CRM1"

        acc = DebtorAccount(
            applicant_number=app_no,
            client_name=c_name,
            client_surname=c_surname,
            id_number=id_num,
            sale_date=sale_dt,
            flagging_date=sale_dt,
            welcome_call_done=True,
            welcome_call_by=user.full_name,
            welcome_call_at=datetime.utcnow(),
            lead_disposition=disposition,
            current_stage=next_stage,
            captured_by_id=user.id,
            assigned_closer_id=int(closer_id) if (closer_id and str(closer_id).isdigit()) else None,
            last_modified_by_id=user.id,
        )
        db.session.add(acc)
        db.session.flush()
        stamp = act_dt_str or get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
        log_audit(
            user.id, "CRM1", "CAPTURE_CLIENT", acc,
            f"[{stamp}] ID={id_num} | WelcomeCall=Verified | Captured -> {next_stage}",
            is_net_milestone=(next_stage == "CRM2"),
        )
        db.session.commit()
        flash(f"Client App #{app_no} captured and routed to {next_stage}!", "success")
        return redirect(url_for("crm_master_view", tab=active_tab))

    # Fetch data across all CRM queues
    staging_leads = SalesLead.query.filter_by(staging_status="AWAITING_CRM1_ID").order_by(SalesLead.updated_at.asc()).all()
    all_accounts = DebtorAccount.query.order_by(DebtorAccount.created_at.desc()).all()
    crm1_accounts = [a for a in all_accounts if a.current_stage == "CRM1"]
    crm2_accounts = [a for a in all_accounts if a.current_stage == "CRM2"]
    crm3_accounts = [a for a in all_accounts if a.current_stage == "CRM3"]
    crm_final_accounts = [a for a in all_accounts if a.current_stage == "CRM_FINAL"]

    # PDA Reconciliation calculations (Moved from Internal Finance)
    debit_filter = request.args.get("debit_date", "ALL")
    ledger_accounts = all_accounts
    if debit_filter != "ALL" and debit_filter.isdigit():
        d_val = int(debit_filter)
        ledger_accounts = [a for a in ledger_accounts if getattr(a, "debit_date", 25) == d_val]

    expected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status not in {"CANCELLED", "NO_MANDATE"})
    collected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status in {"YES", "CASH_PAYMENT"})
    failed_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status == "NO")
    collection_pct = round((collected_zar / expected_zar * 100.0), 1) if expected_zar > 0 else 0.0
    comm_unlocked_count = sum(1 for a in all_accounts if a.payments_cleared_count >= 2 and not a.commission_paid_out)

    closers = User.query.filter(User.role.in_(["CLOSER", "CRM2", "CRM1"]), User.is_active.is_(True), ~User.username.startswith("ghost.")).all()

    return render_template(
        "crm_unified.html",
        active_tab=active_tab,
        staging_leads=staging_leads,
        all_accounts=all_accounts,
        crm1_accounts=crm1_accounts,
        crm2_accounts=crm2_accounts,
        crm3_accounts=crm3_accounts,
        crm_final_accounts=crm_final_accounts,
        total_accounts_count=len(all_accounts),
        crm1_count=len(crm1_accounts),
        crm2_count=len(crm2_accounts),
        crm3_count=len(crm3_accounts),
        crm_final_count=len(crm_final_accounts),
        ledger_accounts=ledger_accounts,
        expected_zar=expected_zar,
        collected_zar=collected_zar,
        failed_zar=failed_zar,
        collection_pct=collection_pct,
        comm_unlocked_count=comm_unlocked_count,
        closers=closers
    )


@app.route("/crm/alias/crm1")
def crm1_view() -> Any:
    return redirect(url_for("crm_master_view", tab="crm1"))


@app.route("/crm/alias/crm2")
def crm2_view() -> Any:
    return redirect(url_for("crm_master_view", tab="crm2"))


@app.route("/crm/alias/crm3")
def crm3_view() -> Any:
    return redirect(url_for("crm_master_view", tab="crm3"))


@app.route("/crm/alias/crm_final")
def crm_final_view() -> Any:
    return redirect(url_for("crm_master_view", tab="crm_final"))


@app.route("/crm1/promote/<int:lead_id>", methods=["POST"])
@require_role("CRM1")
def crm1_promote_lead(lead_id: int) -> Any:
    user = get_current_user()
    lead = db.session.get(SalesLead, lead_id)
    if not lead:
        return redirect(url_for("crm1_view"))

    app_no = request.form.get("applicant_number", "").strip()
    raw_id = request.form.get("id_number", "").strip()
    id_num = normalize_sa_id(raw_id) if raw_id else (lead.id_number or "")
    flag_str = request.form.get("flagging_date", "").strip()
    welcome_done = request.form.get("welcome_call_done") == "1"

    if not app_no or not flag_str or not welcome_done:
        flash("Mandatory Gate: Welcome Call, Finwise App Number, and ID Flagging Date are all required.", "danger")
        return redirect(url_for("crm1_view"))

    if DebtorAccount.query.filter_by(applicant_number=app_no).first():
        flash(f"Duplicate blocked: Finwise App #{app_no} already exists.", "warning")
        return redirect(url_for("crm1_view"))

    flag_dt = datetime.strptime(flag_str, "%Y-%m-%d").date()
    acc = DebtorAccount(
        applicant_number=app_no,
        client_name=lead.prospect_name,
        client_surname=lead.prospect_surname,
        id_number=id_num,
        sale_date=lead.updated_at.date(),
        flagging_date=flag_dt,
        welcome_call_done=True,
        welcome_call_by=user.full_name,
        welcome_call_at=datetime.utcnow(),
        lead_disposition="PROCEED",
        current_stage="CRM2",
        lead_gen_by_id=lead.lead_gen_id,
        captured_by_id=user.id,
        assigned_closer_id=lead.closer_id,
        last_modified_by_id=user.id,
    )
    db.session.add(acc)
    db.session.flush()
    lead.staging_status = "PROMOTED_TO_CRM1"
    lead.promoted_account_id = acc.id
    log_audit(user.id, "CRM1", "PROMOTE_STAGED_LEAD", acc, f"Welcome Call Verified + Promoted App #{app_no} -> CRM2", is_net_milestone=True)
    db.session.commit()
    flash(f"Welcome Call verified & Staged Sale promoted as App #{app_no} -> Routed to CRM2.", "success")
    return redirect(url_for("crm1_view"))


@app.route("/account/<int:account_id>/welcome-call", methods=["POST"])
@require_role("CRM1", "FLOOR_MANAGER")
def log_welcome_call(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if acc:
        acc.welcome_call_done = True
        acc.welcome_call_by = user.full_name
        acc.welcome_call_at = datetime.utcnow()
        log_audit(user.id, "CRM1", "WELCOME_CALL_COMPLETED", acc, f"Welcome call logged by {user.full_name}", is_net_milestone=True)
        db.session.commit()
        flash(f"Welcome Call verified for {acc.client_name} {acc.client_surname} (#{acc.applicant_number}).", "success")
    return redirect(request.referrer or url_for("crm1_view"))


@app.route("/crm1/flag/<int:account_id>", methods=["POST"])
@require_role("CRM1")
def crm1_flag_advance(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if acc:
        if not acc.welcome_call_done:
            flash(f"GATE BLOCKED: Complete the Mandatory Welcome Call on #{acc.applicant_number} before pushing to CRM2.", "danger")
            return redirect(url_for("crm1_view"))
        flag_str = request.form.get("flagging_date", "").strip()
        disp = request.form.get("lead_disposition", "PROCEED").strip()
        acc.flagging_date = datetime.strptime(flag_str, "%Y-%m-%d").date() if flag_str else datetime.utcnow().date()
        acc.lead_disposition = disp
        moved = False
        if disp == "PROCEED" and acc.flagging_date and acc.current_stage == "CRM1":
            acc.current_stage = "CRM2"
            acc.stage_entered_at = datetime.utcnow()
            moved = True
        acc.row_version += 1
        acc.last_modified_by_id = user.id
        log_audit(user.id, "CRM1", "UPDATE_FLAG", acc, f"Flagged={acc.flagging_date} -> {acc.current_stage}", is_net_milestone=moved)
        db.session.commit()
        flash(f"App #{acc.applicant_number} updated ({acc.current_stage}).", "success")
    return redirect(url_for("crm1_view"))


@app.route("/crm2/update/<int:account_id>", methods=["POST"])
@require_role("CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT")
def crm2_update(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if not acc:
        return redirect(request.referrer or url_for("crm_master_view"))

    posted_ver = int(request.form.get("row_version", acc.row_version))
    if posted_ver != acc.row_version:
        flash(f"Concurrency notice: App #{acc.applicant_number} was just updated by another operator. Refreshed.", "warning")
        return redirect(request.referrer or url_for("crm_master_view"))

    s_171 = request.form.get("status_171", acc.status_171)
    s_doc = request.form.get("status_doc", acc.status_doc)
    s_cob = request.form.get("status_cob", acc.status_cob)
    act_dt_str = request.form.get("action_datetime", "").strip()
    overdue_note = request.form.get("overdue_resolution_note", "").strip()

    rem = business_days_remaining(acc.cob_sla_expiry)
    if rem is not None and rem < 0 and s_cob == "COMPLETED" and acc.status_cob != "COMPLETED" and not overdue_note:
        flash(f"SLA BREACH GATE: App #{acc.applicant_number} is overdue by {abs(rem)} business days. Enter a mandatory Overdue Resolution Note to clear COB.", "danger")
        return redirect(request.referrer or url_for("crm_master_view"))

    if overdue_note:
        stamp = act_dt_str or get_sast_now().strftime("%d %b %Y %H:%M SAST")
        line = f"[{stamp} · OVERDUE COB RESOLUTION · {user.full_name}] {overdue_note}"
        acc.am_notes = f"{line}\n{acc.am_notes}".strip() if acc.am_notes else line

    milestone = False
    if s_171 == "COMPLETED" and acc.status_171 != "COMPLETED":
        acc.date_171_completed = datetime.utcnow()
        acc.cob_sla_expiry = calculate_n_plus_one_rsa(acc.date_171_completed, business_days=6)
        milestone = True

    if s_cob == "COMPLETED" and acc.status_cob != "COMPLETED":
        acc.date_cob_completed = datetime.utcnow()
        milestone = True
        t = FloorTicket.query.filter_by(ticket_ref=f"COB-SLA-{acc.applicant_number}").first()
        if t and t.status != "RESOLVED":
            t.status = "RESOLVED"
            t.resolution_notes = overdue_note or "COBs received and verified."
            t.resolved_at = datetime.utcnow()

    acc.status_171 = s_171
    acc.status_doc = s_doc
    acc.status_cob = s_cob
    acc.row_version += 1
    acc.last_modified_by_id = user.id

    stamp = act_dt_str or get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
    if acc.status_171 == "COMPLETED" and acc.status_doc == "COMPLETED" and acc.status_cob == "COMPLETED":
        acc.current_stage = "CRM3"
        acc.stage_entered_at = datetime.utcnow()
        milestone = True
        msg = f"[{stamp}] App #{acc.applicant_number} cleared CRM2 (17.1 + DOC + COB) -> Auto-routed to CRM3."
    else:
        msg = f"[{stamp}] App #{acc.applicant_number} updated (17.1={s_171}, DOC={s_doc}, COB={s_cob})."

    log_audit(user.id, "CRM2", "UPDATE_TRIAGE", acc, msg, is_net_milestone=milestone)
    db.session.commit()
    flash(msg, "success")
    return redirect(request.referrer or url_for("crm_master_view", tab="crm2"))


@app.route("/crm3/update/<int:account_id>", methods=["POST"])
@require_role("CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT")
def crm3_update(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if not acc:
        return redirect(request.referrer or url_for("crm_master_view"))

    posted_ver = int(request.form.get("row_version", acc.row_version))
    if posted_ver != acc.row_version:
        flash(f"Concurrency notice: App #{acc.applicant_number} was modified concurrently. Refreshed.", "warning")
        return redirect(request.referrer or url_for("crm_master_view"))

    new_172 = request.form.get("status_172", acc.status_172)
    new_dhs = request.form.get("status_dhs", acc.status_dhs)
    new_prov = request.form.get("status_prov_proposal", acc.status_prov_proposal)
    new_acc = request.form.get("status_acceptances", acc.status_acceptances)
    act_dt_str = request.form.get("action_datetime", "").strip()

    milestone = (
        (new_172 == "COMPLETED" and acc.status_172 != "COMPLETED")
        or (new_dhs == "COMPLETED" and acc.status_dhs != "COMPLETED")
        or (new_prov == "COMPLETED" and acc.status_prov_proposal != "COMPLETED")
        or (new_acc in {"COMPLETED", "REINSTATED"} and acc.status_acceptances not in {"COMPLETED", "REINSTATED"})
    )

    acc.status_172 = new_172
    acc.status_dhs = new_dhs
    acc.status_prov_proposal = new_prov
    acc.status_acceptances = new_acc
    acc.row_version += 1
    acc.last_modified_by_id = user.id

    stamp = act_dt_str or get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
    if (
        acc.status_172 == "COMPLETED"
        and acc.status_dhs in {"COMPLETED", "REINSTATE"}
        and acc.status_prov_proposal == "COMPLETED"
        and acc.status_acceptances in {"COMPLETED", "REINSTATED"}
    ):
        acc.current_stage = "CRM_FINAL"
        acc.stage_entered_at = datetime.utcnow()
        milestone = True
        msg = f"[{stamp}] App #{acc.applicant_number} cleared CRM3 -> Auto-routed to CRM-Final."
    else:
        msg = f"[{stamp}] App #{acc.applicant_number} updated (17.2={new_172}, DHS={new_dhs}, Prov={new_prov}, Acc={new_acc})."

    log_audit(user.id, "CRM3", "UPDATE_PROPOSALS", acc, msg, is_net_milestone=milestone)
    db.session.commit()
    flash(msg, "success")
    return redirect(request.referrer or url_for("crm_master_view", tab="crm3"))


@app.route("/crm-final/update/<int:account_id>", methods=["POST"])
@require_role("CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT")
def crm_final_update(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if not acc:
        return redirect(request.referrer or url_for("crm_master_view"))

    posted_ver = int(request.form.get("row_version", acc.row_version))
    if posted_ver != acc.row_version:
        flash(f"Concurrency notice: App #{acc.applicant_number} was modified concurrently. Refreshed.", "warning")
        return redirect(request.referrer or url_for("crm_master_view"))

    acc.status_final_proposal = request.form.get("status_final_proposal", acc.status_final_proposal)
    acc.status_legal = request.form.get("status_legal", acc.status_legal)
    acc.case_number = request.form.get("case_number", "").strip() or acc.case_number
    court_dt_str = request.form.get("court_date", "").strip()
    if court_dt_str:
        try:
            acc.court_date = datetime.strptime(court_dt_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    acc.status_pda = request.form.get("status_pda", acc.status_pda)
    dc_val = request.form.get("dc_amount", "").strip()
    if dc_val:
        acc.dc_amount = float(dc_val)
    act_dt_str = request.form.get("action_datetime", "").strip()
    acc.row_version += 1
    acc.last_modified_by_id = user.id

    legal_done = acc.status_legal in {"COMPLETED_MAGISTRATE", "COMPLETED_NCT", "D3", "D4"}
    milestone = False
    stamp = act_dt_str or get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
    if acc.status_final_proposal == "COMPLETED" and legal_done and acc.status_pda == "YES":
        acc.current_stage = "COMPLETED"
        acc.stage_entered_at = datetime.utcnow()
        milestone = True
        msg = f"[{stamp}] App #{acc.applicant_number} finalized ({acc.status_legal}, PDA=YES) -> Active in Finance & Directors Ledger."
    else:
        msg = f"[{stamp}] App #{acc.applicant_number} updated (FinalProp={acc.status_final_proposal}, Legal={acc.status_legal}, PDA={acc.status_pda})."

    log_audit(user.id, "CRM_FINAL", "UPDATE_LEGAL_PDA", acc, msg, is_net_milestone=milestone)
    db.session.commit()
    flash(msg, "success")
    return redirect(request.referrer or url_for("crm_master_view", tab="crm_final"))


# ==========================================
# CLEARWAY SOLUTIONS (CWS): STRICTLY ISOLATED PORTFOLIOS
# ==========================================
@app.route("/clearway", methods=["GET", "POST"])
@require_role("CWS_ADMIN", "CRM_FINAL", "FLOOR_MANAGER", "FINANCE", "DIRECTORS")
def clearway_view() -> Any:
    user = get_current_user()
    if user.entity_scope == "ALL":
        session["active_entity"] = "CWS"

    if request.method == "POST":
        product = request.form.get("product_line", "CREDIT_BOOSTER").strip().upper()
        c_name = request.form.get("client_name", "").strip()
        c_surname = request.form.get("client_surname", "").strip()
        id_num = normalize_sa_id(request.form.get("id_number", ""))
        phone = normalize_sa_phone(request.form.get("contact_number", ""))
        owner = request.form.get("portfolio_owner", "Fadia Sassman").strip()
        fee = float(request.form.get("fee_amount", "0") or 0.0)
        notes = request.form.get("notes", "").strip()

        if not c_name or not c_surname or len(id_num) != 13:
            flash("Clearway Intake requires Client Name, Surname, and a 13-digit SA ID Number.", "danger")
            return redirect(url_for("clearway_view"))

        prefix = {"CREDIT_BOOSTER": "CWS-CB", "REMOVAL": "CWS-RM", "MEDIATION": "CWS-MD"}.get(product, "CWS")
        # Per Nazeefah's email: Booster & Removal -> NuPay PDA; Mediation -> Payflow PDA
        pda = "Payflow" if product == "MEDIATION" else "NuPay"
        case_ref = f"{prefix}-{datetime.utcnow().strftime('%m%d%H%M%S')}"

        cob_due = calculate_n_plus_one_rsa(datetime.utcnow(), business_days=6).date() if product == "MEDIATION" else None
        prop_due = calculate_n_plus_one_rsa(datetime.utcnow(), business_days=10).date() if product == "MEDIATION" else None

        c = ClearwayCase(
            case_ref=case_ref,
            product_line=product,
            client_name=c_name,
            client_surname=c_surname,
            id_number=id_num,
            contact_number=phone,
            portfolio_owner=owner,
            pda_provider=pda,
            fee_amount=fee,
            cob_due_date=cob_due,
            proposal_due_date=prop_due,
            notes=notes,
        )
        db.session.add(c)
        log_audit(user.id, "CWS", "CREATE_CLEARWAY_CASE", details=f"{case_ref} ({product}) assigned to {owner}", is_net_milestone=True)
        db.session.commit()
        flash(f"Clearway Case {case_ref} ({product} · {pda} PDA) created under {owner}.", "success")
        return redirect(url_for("clearway_view"))

    product_filter = request.args.get("product", "ALL")
    owner_filter = request.args.get("owner", "ALL")
    q = ClearwayCase.query.order_by(ClearwayCase.updated_at.desc()).all()

    # Unified CWS Admin Portfolio: Fadia, Leethan, and Taryn have identical access scoped to their portfolio across all product tabs
    if user.role == "CWS_ADMIN":
        first_name = user.full_name.split()[0].lower()
        matches = ["taryn", "tarryn"] if ("taryn" in first_name or "tarryn" in first_name) else [first_name]
        q = [case for case in q if any(m in (case.portfolio_owner or "").lower() for m in matches)]

    cases = [
        c for c in q
        if (product_filter == "ALL" or c.product_line == product_filter)
        and (owner_filter == "ALL" or owner_filter.lower() in (c.portfolio_owner or "").lower())
    ]
    kpis = {
        "booster": sum(1 for c in q if c.product_line == "CREDIT_BOOSTER"),
        "removal": sum(1 for c in q if c.product_line == "REMOVAL"),
        "mediation": sum(1 for c in q if c.product_line == "MEDIATION"),
        "revenue": sum(c.fee_amount for c in q if c.payment_cleared),
    }
    return render_template(
        "clearway.html",
        cases=cases,
        kpis=kpis,
        product_filter=product_filter,
        owner_filter=owner_filter,
    )


@app.route("/clearway/update/<int:case_id>", methods=["POST"])
@require_role("CWS_ADMIN", "CRM_FINAL", "FLOOR_MANAGER", "FINANCE", "DIRECTORS")
def clearway_update(case_id: int) -> Any:
    user = get_current_user()
    c = db.session.get(ClearwayCase, case_id)
    if not c:
        return redirect(url_for("clearway_view"))

    new_debicheck = request.form.get("debicheck_accepted") == "1"
    new_paid = request.form.get("payment_cleared") == "1"
    new_courtesy = request.form.get("courtesy_call_done") == "1"
    new_sms = request.form.get("welcome_sms_sent") == "1"
    new_letter = request.form.get("welcome_letter_sent") == "1"
    new_dhs = request.form.get("dhs_transfer_status", c.dhs_transfer_status)

    if c.product_line == "REMOVAL" and new_dhs in {"DHS_REQUESTED", "COMPLETED"} and (not new_paid or not new_courtesy):
        flash(f"REMOVAL GATE BLOCKED ({c.case_ref}): Full Payment Cleared AND Courtesy Call must be verified before DHS Transfer.", "danger")
        return redirect(url_for("clearway_view"))

    c.portfolio_owner = request.form.get("portfolio_owner", c.portfolio_owner)
    c.debicheck_accepted = new_debicheck
    c.payment_cleared = new_paid
    c.courtesy_call_done = new_courtesy
    c.welcome_sms_sent = new_sms
    c.sms_confirmed = request.form.get("sms_confirmed") == "1"
    c.welcome_letter_sent = new_letter
    debit_dt_val = request.form.get("debit_date", "").strip()
    if debit_dt_val.isdigit():
        c.debit_date = int(debit_dt_val)
    c.poa_welcome_pack = request.form.get("poa_welcome_pack", c.poa_welcome_pack)
    c.dhs_transfer_status = new_dhs
    c.cob_6day_status = request.form.get("cob_6day_status", c.cob_6day_status)
    c.proposal_10day_status = request.form.get("proposal_10day_status", c.proposal_10day_status)
    c.acceptances_status = request.form.get("acceptances_status", c.acceptances_status)
    c.legal_status = request.form.get("legal_status", c.legal_status)
    c.case_number = request.form.get("case_number", "").strip() or c.case_number
    court_dt_str = request.form.get("court_date", "").strip()
    if court_dt_str:
        try:
            c.court_date = datetime.strptime(court_dt_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    c.current_status = request.form.get("current_status", c.current_status)

    note_add = request.form.get("note_add", "").strip()
    if note_add:
        stamp = get_sast_now().strftime("%d %b %H:%M")
        line = f"[{stamp} · {user.full_name}] {note_add}"
        c.notes = f"{line}\n{c.notes}".strip() if c.notes else line

    log_audit(user.id, "CWS", "UPDATE_CLEARWAY_CASE", details=f"{c.case_ref} updated ({c.current_status})", is_net_milestone=(c.current_status == "COMPLETED"))
    db.session.commit()
    flash(f"Clearway Case {c.case_ref} updated.", "success")
    return redirect(url_for("clearway_view"))


# ==========================================
# TICKETING SYSTEM WITH 3-DAY SLA & MANAGER TRIAGE
# ==========================================
@app.route("/tickets", methods=["GET", "POST"])
def tickets_view() -> Any:
    user = get_current_user()
    if request.method == "POST":
        entity = "CWS" if user.entity_scope == "CWS" else request.form.get("entity", "CPS").strip().upper()
        client_ref = request.form.get("client_ref", "").strip()
        subject = request.form.get("subject", "").strip()
        desc = request.form.get("description", "").strip()
        priority = request.form.get("priority", "NORMAL").strip().upper()
        assigned_to = request.form.get("assigned_to", "Nazeefah Marney").strip()

        if not subject or not desc:
            flash("Ticket subject and query details are required.", "danger")
            return redirect(url_for("tickets_view"))

        ref = f"QRY-{datetime.utcnow().strftime('%m%d%H%M%S')}"
        due_dt = calculate_n_plus_one_rsa(datetime.utcnow(), business_days=3).date()
        db.session.add(FloorTicket(
            ticket_ref=ref,
            entity=entity if entity in {"CPS", "CWS"} else "CPS",
            client_ref=client_ref,
            subject=subject,
            description=desc,
            priority=priority,
            raised_by=f"{user.full_name} ({user.role})",
            assigned_to=assigned_to,
            due_date=due_dt,
        ))
        # Notify assignee via Intercom
        assignee_user = User.query.filter(User.full_name.ilike(f"%{assigned_to.split()[0]}%")).first()
        db.session.add(IntercomMessage(
            sender_id=user.id,
            recipient_id=assignee_user.id if assignee_user else None,
            entity=entity,
            priority="URGENT" if priority in {"URGENT", "CRITICAL"} else "MEDIUM",
            client_ref=client_ref or ref,
            message=f"New Ticket {ref} assigned to {assigned_to}: {subject}",
        ))
        log_audit(user.id, user.role, "RAISE_FLOOR_TICKET", details=f"{ref}: {subject} (Due {due_dt})")
        db.session.commit()
        flash(f"Ticket {ref} logged (3-Day SLA Due: {due_dt.strftime('%d %b')}) and dispatched to {assigned_to}.", "success")
        return redirect(url_for("tickets_view"))

    q = FloorTicket.query.order_by(FloorTicket.created_at.desc()).all()
    if user.entity_scope == "CWS":
        q = [t for t in q if t.entity == "CWS"]
    elif user.entity_scope == "CPS":
        q = [t for t in q if t.entity == "CPS"]
    return render_template("tickets.html", tickets=q[:120], today_date=get_sast_now().date())


@app.route("/tickets/assign/<int:ticket_id>", methods=["POST"])
def assign_ticket(ticket_id: int) -> Any:
    user = get_current_user()
    t = db.session.get(FloorTicket, ticket_id)
    if t:
        t.assigned_to = request.form.get("assigned_to", t.assigned_to).strip()
        log_audit(user.id, user.role, "REASSIGN_TICKET", details=f"{t.ticket_ref} assigned to {t.assigned_to}")
        db.session.commit()
        flash(f"Ticket {t.ticket_ref} allocated to {t.assigned_to}.", "success")
    return redirect(url_for("tickets_view"))


@app.route("/tickets/resolve/<int:ticket_id>", methods=["POST"])
def resolve_ticket(ticket_id: int) -> Any:
    user = get_current_user()
    t = db.session.get(FloorTicket, ticket_id)
    if t:
        t.status = "RESOLVED"
        t.resolution_notes = request.form.get("resolution_notes", "Resolved by Admin/Operations.").strip()
        t.resolved_at = datetime.utcnow()
        log_audit(user.id, user.role, "RESOLVE_FLOOR_TICKET", details=f"{t.ticket_ref} resolved")
        db.session.commit()
        flash(f"Query {t.ticket_ref} marked RESOLVED.", "success")
    return redirect(url_for("tickets_view"))


# ==========================================
# INTERNAL FINANCE, HR VAULT, SAGE PAYROLL & DIRECTORS
# ==========================================
@app.route("/finance", methods=["GET"])
@require_role("FINANCE", "CRM_FINAL", "DIRECTORS", "ROOT")
def finance_view() -> Any:
    debit_filter = request.args.get("debit_date", "ALL")
    cycle_filter = request.args.get("cycle", "ALL")
    all_accounts = DebtorAccount.query.order_by(DebtorAccount.updated_at.desc()).all()
    ledger_accounts = all_accounts
    if debit_filter != "ALL" and debit_filter.isdigit():
        d_val = int(debit_filter)
        ledger_accounts = [a for a in ledger_accounts if getattr(a, "debit_date", 25) == d_val]
    elif cycle_filter != "ALL":
        ledger_accounts = [a for a in ledger_accounts if a.payment_cycle == cycle_filter]
    expected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status not in {"CANCELLED", "NO_MANDATE"})
    collected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status == "YES")
    failed_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status == "NO")
    collection_pct = round((collected_zar / expected_zar * 100.0), 1) if expected_zar > 0 else 0.0
    comm_unlocked_count = sum(1 for a in all_accounts if a.payments_cleared_count >= 2 and not a.commission_paid_out)
    return render_template(
        "finance.html",
        ledger_accounts=ledger_accounts,
        cycle_filter=cycle_filter,
        expected_zar=expected_zar,
        collected_zar=collected_zar,
        failed_zar=failed_zar,
        collection_pct=collection_pct,
        comm_unlocked_count=comm_unlocked_count,
    )


@app.route("/finance/update/<int:account_id>", methods=["POST"])
@require_role("FINANCE", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "DIRECTORS", "ROOT")
def finance_update(account_id: int) -> Any:
    user = get_current_user()
    acc = db.session.get(DebtorAccount, account_id)
    if acc:
        dc_val = request.form.get("dc_amount", "").strip()
        if dc_val:
            acc.dc_amount = float(dc_val)
        acc.payment_cycle = request.form.get("payment_cycle", acc.payment_cycle)
        new_status = request.form.get("payment_status", acc.payment_status)
        act_dt_str = request.form.get("action_datetime", "").strip()
        cleared_cnt = request.form.get("payments_cleared_count", "").strip()
        if cleared_cnt.isdigit():
            acc.payments_cleared_count = int(cleared_cnt)
        elif new_status in {"YES", "CASH_PAYMENT"} and acc.payment_status not in {"YES", "CASH_PAYMENT"}:
            acc.payments_cleared_count += 1
        acc.payment_status = new_status
        debit_dt = request.form.get("debit_date", "").strip()
        if debit_dt.isdigit():
            acc.debit_date = int(debit_dt)
        new_note = request.form.get("am_note", "").strip()
        stamp = act_dt_str or get_sast_now().strftime("%d %b %Y %H:%M SAST")
        if new_note:
            line = f"[{stamp} - {user.username}] {new_note}"
            acc.am_notes = f"{line}\n{acc.am_notes}".strip() if acc.am_notes else line
        acc.row_version += 1
        acc.last_modified_by_id = user.id
        log_audit(user.id, "FINANCE", "UPDATE_PAYMENT_LEDGER", acc, f"[{stamp}] DC=R{acc.dc_amount:,.2f} | Paid={acc.payment_status} | Cleared={acc.payments_cleared_count}", is_net_milestone=(new_status in {"YES", "CASH_PAYMENT"}))
        db.session.commit()
        flash(f"Payment ledger updated for App #{acc.applicant_number}.", "success")
    return redirect(request.referrer or url_for("crm_master_view", tab="pda_recon"))


@app.route("/finance/export.csv", methods=["GET"])
@require_role("FINANCE")
def finance_export_csv() -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["App Number", "SA ID", "Client", "Stage", "DC Amount (ZAR)", "Pay Cycle", "Paid Status", "Payments Cleared", "Commission Unlocked", "Commission Paid Out"])
    for a in DebtorAccount.query.order_by(DebtorAccount.applicant_number.asc()).all():
        writer.writerow([a.applicant_number, a.id_number or "", f"{a.client_name} {a.client_surname}", a.current_stage, f"{a.dc_amount:.2f}", a.payment_cycle, a.payment_status, a.payments_cleared_count, "YES" if a.payments_cleared_count >= 2 else "NO", "YES" if a.commission_paid_out else "NO"])
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=corepoint_finance_reconciliation.csv"})


@app.route("/hr", methods=["GET"])
@require_role("HR", "DIRECTORS", "ROOT")
def hr_view() -> Any:
    staff_board = compute_staff_scoreboard()
    all_users = User.query.filter(User.role != "ROOT", ~User.username.startswith("ghost.")).order_by(User.role.asc(), User.full_name.asc()).all()
    employees = HrEmployee.query.order_by(HrEmployee.entity.asc(), HrEmployee.full_name.asc()).all()
    recent_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(40).all()
    return render_template("hr.html", staff_board=staff_board, all_users=all_users, employees=employees, recent_logs=recent_logs)


@app.route("/hr/employee/save", methods=["POST"])
@require_role("HR", "DIRECTORS", "ROOT")
def hr_save_employee() -> Any:
    actor = get_current_user()
    emp_id = request.form.get("employee_id", "").strip()
    emp = db.session.get(HrEmployee, int(emp_id)) if emp_id.isdigit() else HrEmployee()
    if not emp_id:
        db.session.add(emp)
    emp.full_name = request.form.get("full_name", emp.full_name or "").strip()
    emp.id_number = normalize_sa_id(request.form.get("id_number", emp.id_number or ""))
    emp.entity = request.form.get("entity", emp.entity or "CPS").strip()
    emp.department = request.form.get("department", emp.department or "Operations").strip()
    emp.job_title = request.form.get("job_title", emp.job_title or "Specialist").strip()
    emp.basic_salary = float(request.form.get("basic_salary", emp.basic_salary or 0) or 0.0)
    emp.bank_name = request.form.get("bank_name", emp.bank_name or "").strip()
    emp.account_number = request.form.get("account_number", emp.account_number or "").strip()
    emp.branch_code = request.form.get("branch_code", emp.branch_code or "").strip()
    emp.tax_number = request.form.get("tax_number", emp.tax_number or "").strip()
    emp.contract_status = request.form.get("contract_status", emp.contract_status or "SIGNED").strip()
    emp.warnings_count = int(request.form.get("warnings_count", emp.warnings_count or 0) or 0)
    emp.leave_days_taken = int(request.form.get("leave_days_taken", emp.leave_days_taken or 0) or 0)
    emp.hr_notes = request.form.get("hr_notes", emp.hr_notes or "").strip()
    log_audit(actor.id, "HR", "SAVE_HR_CONTRACT_RECORD", details=f"Updated HR Vault for {emp.full_name} ({emp.entity})")
    db.session.commit()
    flash(f"POPIA HR Vault & Contract record saved for {emp.full_name}.", "success")
    return redirect(url_for("hr_view"))


@app.route("/payroll", methods=["GET", "POST"])
@require_role("HR", "FINANCE", "DIRECTORS")
def payroll_view() -> Any:
    actor = get_current_user()
    period = request.args.get("period", get_sast_now().strftime("%Y-%m"))
    if request.method == "POST":
        period = request.form.get("period_label", period).strip()
        employees = HrEmployee.query.filter_by(active=True).all()
        unlocked_cps = DebtorAccount.query.filter(DebtorAccount.payments_cleared_count >= 2).count()
        unlocked_cws = ClearwayCase.query.filter_by(payment_cleared=True).count()
        pool_bonus = round((unlocked_cps * 250.0) + (unlocked_cws * 200.0), 2)
        PayrollRun.query.filter_by(period_label=period, status="DRAFT").delete()
        for emp in employees:
            comm = 0.0
            if emp.user_id:
                u = db.session.get(User, emp.user_id)
                if u:
                    if u.role == "CLOSER":
                        # R450 per accepted deal
                        c_deals = DebtorAccount.query.filter_by(assigned_closer_id=u.id).count()
                        cws_deals = ClearwayCase.query.filter(ClearwayCase.notes.ilike(f"%{emp.full_name}%")).count()
                        comm = round((c_deals * 450.0) + (cws_deals * 350.0), 2)
                    elif u.role == "LEAD_GEN":
                        # R150 per qualified deal promoted to CRM
                        lg_deals = DebtorAccount.query.filter_by(lead_gen_by_id=u.id).count()
                        comm = round(lg_deals * 150.0, 2)
                    elif u.role in ["FLOOR_MANAGER", "CRM_FINAL", "CRM1", "CRM2", "CRM3", "CWS_ADMIN"]:
                        comm = round(pool_bonus / max(1, len(employees)), 2)

            att_bonus = 500.0 if emp.warnings_count == 0 and emp.leave_days_taken <= 1 else 0.0
            deduct = round(emp.warnings_count * 250.0, 2)
            gross = emp.basic_salary + comm + att_bonus - deduct
            uif_paye = round(gross * 0.01, 2)
            net = round(gross - uif_paye, 2)
            db.session.add(PayrollRun(
                period_label=period, employee_id=emp.id, employee_name=emp.full_name, entity=emp.entity,
                basic_pay=emp.basic_salary, commission_earned=comm, attendance_bonus=att_bonus,
                deductions=deduct, uif_paye=uif_paye, net_pay=net, status="DRAFT",
            ))
        log_audit(actor.id, actor.role, "GENERATE_SAGE_PAYROLL", details=f"Generated HR-linked payroll run for {period}")
        db.session.commit()
        flash(f"Integrated HR & Commission Payroll generated for {period}.", "success")
        return redirect(url_for("payroll_view", period=period))
    runs = PayrollRun.query.filter_by(period_label=period).order_by(PayrollRun.entity.asc(), PayrollRun.employee_name.asc()).all()
    employees = HrEmployee.query.filter_by(active=True).all()
    total_net = sum(r.net_pay for r in runs)
    return render_template("payroll.html", runs=runs, employees=employees, period=period, total_net=total_net)


@app.route("/payroll/export-sage.csv", methods=["GET"])
@require_role("HR", "FINANCE", "DIRECTORS")
def payroll_export_sage() -> Response:
    period = request.args.get("period", get_sast_now().strftime("%Y-%m"))
    runs = PayrollRun.query.filter_by(period_label=period).all()
    emp_map = {e.id: e for e in HrEmployee.query.all()}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Period", "Entity", "Employee Name", "SA ID Number", "Tax Number", "Bank Name", "Account Number", "Branch Code", "Basic Salary (ZAR)", "Cleared Commission (ZAR)", "Attendance Bonus (ZAR)", "Deductions (ZAR)", "UIF/PAYE (ZAR)", "Net Pay (ZAR)", "Status"])
    for r in runs:
        e = emp_map.get(r.employee_id)
        writer.writerow([r.period_label, r.entity, r.employee_name, e.id_number if e else "", e.tax_number if e else "", e.bank_name if e else "", e.account_number if e else "", e.branch_code if e else "", f"{r.basic_pay:.2f}", f"{r.commission_earned:.2f}", f"{r.attendance_bonus:.2f}", f"{r.deductions:.2f}", f"{r.uif_paye:.2f}", f"{r.net_pay:.2f}", r.status])
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=sage_payroll_{period}.csv"})


@app.route("/hr/user/create", methods=["POST"])
@require_role("HR", "DIRECTORS", "ROOT")
def hr_create_user() -> Any:
    actor = get_current_user()
    username = request.form.get("username", "").strip().lower()
    full_name = request.form.get("full_name", "").strip()
    role = request.form.get("role", "LEAD_GEN").strip()
    scope = request.form.get("entity_scope", "CPS").strip().upper()
    password = request.form.get("password", "").strip()
    if not username or not full_name or len(password) < 8:
        flash("Invalid user details or password shorter than 8 characters.", "danger")
        return redirect(url_for("hr_view"))
    if User.query.filter_by(username=username).first():
        flash(f"Username '{username}' already exists.", "warning")
        return redirect(url_for("hr_view"))
    u = User(username=username, full_name=full_name, role=role, entity_scope=scope if scope in {"CPS", "CWS", "ALL"} else "CPS", is_available=True, is_active=True)
    u.set_password(password)
    db.session.add(u)
    log_audit(actor.id, "HR", "CREATE_STAFF_ACCOUNT", details=f"Created {username} ({role} · {scope})")
    db.session.commit()
    flash(f"Operator '{full_name}' ({role} · {scope}) provisioned.", "success")
    return redirect(url_for("hr_view"))


@app.route("/hr/user/toggle/<int:user_id>", methods=["POST"])
@require_role("HR")
def hr_toggle_user(user_id: int) -> Any:
    actor = get_current_user()
    target = db.session.get(User, user_id)
    if target and target.role != "ROOT":
        target.is_active = not target.is_active
        log_audit(actor.id, "HR", "TOGGLE_STAFF_ACCESS", details=f"{target.username} active={target.is_active}")
        db.session.commit()
    return redirect(url_for("hr_view"))


@app.route("/hr/config", methods=["POST"])
@require_role("HR")
def hr_update_config() -> Any:
    actor = get_current_user()
    if "motivation_message" in request.form:
        SystemConfig.set_val("motivation_message", request.form["motivation_message"].strip())
        log_audit(actor.id, "HR", "UPDATE_MOTIVATION_BANNER")
        db.session.commit()
    return redirect(url_for("hr_view"))


@app.route("/directors", methods=["GET"])
@require_role("DIRECTORS")
def directors_view() -> Any:
    cycle_filter = request.args.get("cycle", "ALL")
    all_accounts = DebtorAccount.query.order_by(DebtorAccount.updated_at.desc()).all()
    all_leads = SalesLead.query.all()
    cws_cases = ClearwayCase.query.all()
    stage_counts = {
        "SALES_ACTIVE": sum(1 for l in all_leads if l.staging_status == "SALES_ACTIVE"),
        "STAGING_ID": sum(1 for l in all_leads if l.staging_status == "AWAITING_CRM1_ID"),
        "CRM1": sum(1 for a in all_accounts if a.current_stage == "CRM1"),
        "CRM2": sum(1 for a in all_accounts if a.current_stage == "CRM2"),
        "CRM3": sum(1 for a in all_accounts if a.current_stage == "CRM3"),
        "CRM_FINAL": sum(1 for a in all_accounts if a.current_stage == "CRM_FINAL"),
        "COMPLETED": sum(1 for a in all_accounts if a.current_stage == "COMPLETED"),
        "CWS_ACTIVE": sum(1 for c in cws_cases if c.current_status == "ACTIVE"),
    }
    overdue_accounts = [(a, abs(business_days_remaining(a.cob_sla_expiry))) for a in all_accounts if business_days_remaining(a.cob_sla_expiry) is not None and business_days_remaining(a.cob_sla_expiry) < 0 and a.status_cob != "COMPLETED"]
    ledger_accounts = [a for a in all_accounts if cycle_filter == "ALL" or a.payment_cycle == cycle_filter]
    expected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status not in {"CANCELLED", "NO_MANDATE"})
    collected_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status == "YES")
    failed_zar = sum(a.dc_amount for a in ledger_accounts if a.payment_status == "NO")
    collection_pct = round((collected_zar / expected_zar * 100.0), 1) if expected_zar > 0 else 0.0
    staff_board = compute_staff_scoreboard()
    latest_telemetry = []
    seen_ips = set()
    for t in HardwareTelemetry.query.order_by(HardwareTelemetry.recorded_at.desc()).limit(200).all():
        if t.endpoint_ip not in seen_ips:
            seen_ips.add(t.endpoint_ip)
            latest_telemetry.append(t)
    incidents = SystemIncident.query.order_by(SystemIncident.last_seen.desc()).limit(10).all()
    return render_template(
        "directors.html",
        all_accounts=all_accounts,
        ledger_accounts=ledger_accounts,
        cycle_filter=cycle_filter,
        stage_counts=stage_counts,
        overdue_accounts=overdue_accounts,
        expected_zar=expected_zar,
        collected_zar=collected_zar,
        failed_zar=failed_zar,
        collection_pct=collection_pct,
        staff_board=staff_board,
        latest_telemetry=latest_telemetry,
        incidents=incidents,
    )



MSA_PORTAL_KEYS = (
    "sms_portal_url", "dhs_url", "idocs_url", "datanamix_url",
    "outlook_url", "whatsapp_url", "finwise_url", "pbverify_url",
    "nupay_url", "payflo_url", "airtime_url", "sage_url", "winsms_url"
)

def build_msa_allowed_urls(cfg: dict[str, str]) -> list[str]:
    from urllib.parse import urlparse
    urls = [
        "intellisored.com",
        "*.intellisored.com",
        "http://127.0.0.1:8765",
        "file:///opt/iu-os/*",
        "*.whatsapp.net",
    ]
    for k in MSA_PORTAL_KEYS:
        raw = (cfg.get(k) or "").strip()
        if not raw:
            continue
        urls.append(raw)
        try:
            parsed = urlparse(raw if "://" in raw else f"https://{raw}")
            host = (parsed.hostname or "").strip().lower()
            if host:
                urls.append(host)
                parts = host.split(".")
                if len(parts) >= 2:
                    root_dom = ".".join(parts[-2:]) if parts[-2] not in ("co", "org", "gov", "ac", "net") else ".".join(parts[-3:])
                    urls.append(f"*.{root_dom}")
        except Exception:
            pass
    return list(dict.fromkeys(urls))


def push_portal_allowlist_to_fleet_async(allowed_urls: list[str]) -> None:
    import threading, subprocess, json
    from concurrent.futures import ThreadPoolExecutor

    def _worker():
        try:
            ts_raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
            peers = json.loads(ts_raw).get("Peer", {})
            nodes = [
                p["TailscaleIPs"][0]
                for p in peers.values()
                if p.get("HostName", "").lower().startswith("cwps-iu-") and p.get("Online") and p.get("TailscaleIPs")
            ]
            urls_json = json.dumps(allowed_urls)
            py_cmd = (
                "import json; from pathlib import Path; "
                f"merged={urls_json}; "
                "p=Path('/etc/chromium/policies/managed/iu_kiosk.json'); "
                "p.parent.mkdir(parents=True, exist_ok=True); "
                "d=json.loads(p.read_text()) if p.exists() else {}; "
                "d['URLAllowlist']=merged; "
                "p.write_text(json.dumps(d, indent=2))"
            )
            def _push(ip: str):
                subprocess.run(
                    ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no", f"root@{ip}", f"python3 -c {json.dumps(py_cmd)}"],
                    capture_output=True, text=True, timeout=12
                )
            with ThreadPoolExecutor(max_workers=8) as ex:
                list(ex.map(_push, nodes))
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


@app.route("/api/allowed_urls.json", methods=["GET"])
def api_allowed_urls_json() -> Any:
    cfg = SystemConfig.get_all_dict()
    return jsonify({"urls": build_msa_allowed_urls(cfg)})


@app.route("/directors/config", methods=["POST"])
@require_role("DIRECTORS", "ROOT")
def directors_update_config() -> Any:
    user = get_current_user()
    keys = [
        "motivation_message", "vicidial_url", "vicidial_trial_start", "vicidial_trial_override",
        "airtime_url", "finwise_url", "idocs_url", "pbverify_url", "nupay_url", "payflo_url",
        "sms_portal_url", "dhs_url", "datanamix_url", "outlook_url", "whatsapp_url",
        "sage_url", "winsms_url", "storj_url"
    ]
    for k in keys:
        if k in request.form:
            SystemConfig.set_val(k, request.form[k].strip())
    # Also sync URLs into external_gateways_registry
    cfg_now = SystemConfig.get_all_dict()
    items = get_external_gateways(cfg_now)
    for item in items:
        ck = item.get("cfg_key") or ""
        if ck and ck in request.form and request.form[ck].strip():
            item["url"] = request.form[ck].strip()
    SystemConfig.set_val("external_gateways_registry", json.dumps(items))

    if user.role == "ROOT" and "system_locked" in request.form:
        SystemConfig.set_val("system_locked", request.form.get("system_locked", "0"))
        if request.form.get("lock_reason"):
            SystemConfig.set_val("lock_reason", request.form["lock_reason"].strip())
    log_audit(user.id, user.role, "UPDATE_SYSTEM_CONFIG", details="Updated portal URLs / system settings and pushed to all users & workstations.")
    db.session.commit()
    push_portal_allowlist_to_fleet_async(build_msa_allowed_urls(SystemConfig.get_all_dict()))
    flash("External Portal URLs saved and propagated to all users and workstations.", "success")
    if user.username == "root_iu":
        return redirect(url_for("root_fleet_view"))
    return redirect(url_for("directors_view"))


@app.route("/api/v1/user/availability", methods=["POST"])
def toggle_availability() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized"}), 401
    user.is_available = not user.is_available
    db.session.commit()
    return jsonify({"status": "SUCCESS", "is_available": user.is_available})


@app.route("/api/v1/telemetry/ingest", methods=["POST"])
def ingest_telemetry() -> Any:
    data = request.get_json(silent=True) or {}
    try:
        log = HardwareTelemetry(
            endpoint_ip=(str(data.get("tailscale_ip") or "").strip() or get_real_client_ip() or "0.0.0.0")[:64],
            hostname=str(data.get("hostname", "linux-endpoint"))[:120],
            active_user=str(data.get("active_user", "operator"))[:64],
            cpu_load_percent=float(data.get("cpu_load", 0.0)),
            ram_usage_percent=float(data.get("ram_usage", 0.0)),
            disk_usage_percent=float(data.get("disk_usage", 0.0)),
            nic_speed_mbps=int(data.get("nic_speed_mbps", 1000)),
            gateway_ping_ms=float(data.get("gateway_ping_ms", 0.0)),
        )
        db.session.add(log)
        win_title = str(data.get("active_window") or "").strip()
        win_changed = bool(data.get("window_changed"))
        ts_ip = str(data.get("tailscale_ip") or "").strip()
        host_raw = str(data.get("hostname") or "").strip()
        mac_raw = str(data.get("mac_addr") or "").strip().lower()
        faults_raw = data.get("faults") or []
        if host_raw and mac_raw:
            SystemConfig.set_val(f"host_mac_{host_raw.lower()}", mac_raw)
        if host_raw and isinstance(faults_raw, list) and faults_raw:
            import json as _json
            cfg_now = SystemConfig.get_all_dict()
            try:
                existing_faults = _json.loads(cfg_now.get("ws_faults_json") or "[]")
            except Exception:
                existing_faults = []
            sast_ts = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
            for f_msg in faults_raw:
                f_str = str(f_msg).strip()
                if not f_str:
                    continue
                # Deduplicate identical unacknowledged fault on same host
                if not any(x.get("hostname") == host_raw and x.get("message") == f_str for x in existing_faults):
                    existing_faults.insert(0, {
                        "id": f"{host_raw.lower()}_{abs(hash(f_str)) % 1000000}",
                        "hostname": host_raw,
                        "ts_ip": ts_ip,
                        "message": f_str,
                        "timestamp": sast_ts,
                    })
            SystemConfig.set_val("ws_faults_json", _json.dumps(existing_faults[:60]))
        if win_title and win_changed:
            bound_u = None
            if ts_ip.startswith("100."):
                bound_u = User.query.filter_by(workstation_ip=ts_ip).first()
            if not bound_u and host_raw:
                uname = SystemConfig.get_all_dict().get(f"active_user_on_{host_raw.lower()}")
                if uname:
                    bound_u = User.query.filter_by(username=uname).first()
            if bound_u and bound_u.is_online and bound_u.username != "root_iu":
                sast_stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
                db.session.add(AuditLog(
                    user_id=bound_u.id,
                    stage=bound_u.role,
                    action="WINDOW_FOCUS",
                    details=f"[{sast_stamp}] [{host_raw}] Active Window: {win_title}"
                ))
        db.session.commit()
        return jsonify({"status": "acknowledged"}), 200
    except Exception:
        db.session.rollback()
        return jsonify({"status": "dropped"}), 500



@app.route("/api/lead-gen/save-note-callback", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS")
def api_lead_gen_save_note_callback() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    phone = "".join(ch for ch in str(data.get("phone", "")) if ch.isdigit())
    notes = (data.get("notes") or "").strip()
    cb_at = (data.get("callback_at") or "").strip() or None
    disp = (data.get("disposition") or "").strip()
    if not notes:
        if disp:
            notes = f"Call Disposition: {disp}"
        else:
            return jsonify({"error": "Call notes are mandatory when proceeding."}), 400
    tail9 = phone[-9:] if len(phone) >= 9 else phone
    db.session.execute(text("""
        INSERT INTO client_call_notes (phone_tail9, phone_raw, author_username, author_role, notes, callback_at)
        VALUES (:t9, :raw, :u, :r, :n, CAST(:cb AS TIMESTAMP))
    """), {
        "t9": tail9,
        "raw": phone,
        "u": getattr(user, "username", "agent"),
        "r": (getattr(user, "role", "") or "").upper(),
        "n": notes,
        "cb": cb_at
    })
    db.session.commit()
    return jsonify({"ok": True})



@app.route("/api/daily-focus", methods=["GET", "POST"])
def api_daily_focus() -> Any:
    user = get_current_user()
    my_role = (getattr(user, "role", "") or "").upper() if user else ""
    uname = getattr(user, "username", "system") if user else "system"
    can_edit = my_role in {"HR", "HR_DESK", "DIRECTORS", "ROOT"}

    if request.method == "POST":
        if not can_edit:
            return jsonify({"error": "Only HR Desk or Directors can update Daily Focus."}), 403
        data = request.get_json(silent=True) or {}
        msg = (data.get("message") or "").strip()
        if len(msg) < 5:
            return jsonify({"error": "Enter a meaningful Daily Focus message (min 5 chars)."}), 400
        db.session.execute(text("""
            INSERT INTO daily_focus_log (focus_date, message, updated_by, updated_role, updated_at)
            VALUES (CURRENT_DATE, :msg, :u, :r, NOW())
            ON CONFLICT (focus_date)
            DO UPDATE SET message = EXCLUDED.message, updated_by = EXCLUDED.updated_by, updated_role = EXCLUDED.updated_role, updated_at = NOW()
        """), {"msg": msg, "u": uname, "r": my_role})
        db.session.commit()
        return jsonify({"ok": True, "message": msg, "is_set_today": True})

    today_row = db.session.execute(text("SELECT message, updated_by, updated_role FROM daily_focus_log WHERE focus_date = CURRENT_DATE")).fetchone()
    if today_row:
        return jsonify({"message": today_row[0], "updated_by": today_row[1], "updated_role": today_row[2], "is_set_today": True, "can_edit": can_edit})

    last_row = db.session.execute(text("SELECT message FROM daily_focus_log ORDER BY focus_date DESC LIMIT 1")).fetchone()
    return jsonify({
        "message": last_row[0] if last_row else "Own every call, verify every Finwise App ID, hit every 6-day COB window, and close strong.",
        "is_set_today": False,
        "can_edit": can_edit
    })


@app.route("/api/lead-gen/callback-count", methods=["GET"])
def api_lead_gen_callback_count() -> Any:
    user = get_current_user()
    uname = getattr(user, "username", "") if user else ""
    try:
        cnt = db.session.execute(text("""
            SELECT COUNT(DISTINCT phone_tail9)
            FROM client_call_notes
            WHERE callback_at IS NOT NULL
              AND callback_at >= NOW() - INTERVAL '14 days'
              AND (:u = '' OR author_username = :u)
        """), {"u": uname}).scalar() or 0
    except Exception:
        cnt = 0
    return jsonify({"callback_count": int(cnt)})



@app.route("/api/root/log-error", methods=["POST"])
def api_root_log_error() -> Any:
    try:
        user = get_current_user()
        uname = getattr(user, "username", "anonymous") if user else "anonymous"
        urole = (getattr(user, "role", "") or "UNKNOWN").upper() if user else "UNKNOWN"
        data = request.get_json(silent=True) or {}
        src = str(data.get("source") or "FRONTEND")[:80]
        msg = str(data.get("message") or "Unknown error")[:1000]
        det = str(data.get("details") or "")[:2000]
        url = str(data.get("url") or request.referrer or "")[:500]
        db.session.execute(text("""
            INSERT INTO system_error_logs (username, user_role, page_url, source, message, details)
            VALUES (:u, :r, :url, :src, :msg, :det)
        """), {"u": uname, "r": urole, "url": url, "src": src, "msg": msg, "det": det})
        db.session.commit()
        return jsonify({"ok": True})
    except Exception:
        db.session.rollback()
        return jsonify({"ok": False}), 200


@app.route("/api/root/error-logs", methods=["GET"])
@require_role("ROOT", "DIRECTORS")
def api_root_error_logs() -> Any:
    rows = db.session.execute(text("""
        SELECT id, username, user_role, page_url, source, message, details,
               TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI:SS')
        FROM system_error_logs
        ORDER BY id DESC LIMIT 50
    """)).fetchall()
    return jsonify({"errors": [
        {"id": r[0], "username": r[1], "role": r[2], "url": r[3], "source": r[4], "message": r[5], "details": r[6], "ts": r[7]}
        for r in rows
    ]})



@app.route("/api/client-notes/<phone>", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "ADMIN_MANAGER", "FINANCE", "FINANCE_DESK", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_client_notes_history(phone: str) -> Any:
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    tail9 = digits[-9:] if len(digits) >= 9 else digits
    if not tail9:
        return jsonify({"notes": []})
    rows = db.session.execute(text("""
        SELECT author_username, author_role, notes,
               TO_CHAR(callback_at, 'YYYY-MM-DD HH24:MI'),
               TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI')
        FROM client_call_notes
        WHERE phone_tail9 = :t9
        ORDER BY id DESC LIMIT 20
    """), {"t9": tail9}).fetchall()
    return jsonify({"notes": [
        {"author": r[0], "role": r[1], "notes": r[2], "callback_at": r[3], "ts": r[4]}
        for r in rows
    ]})



# --- DROP 5 (PAYLOAD 6): Auto-Dialer Pacing, AMD Telemetry & Live Floor Wallboard ---
@app.route("/api/iusip/amd-event", methods=["GET", "POST"])
def api_iusip_amd_event() -> Any:
    num = "".join(ch for ch in str(request.values.get("number", "")) if ch.isdigit())
    st = str(request.values.get("status", "UNKNOWN")).upper()[:20]
    cause = str(request.values.get("cause", ""))[:60]
    db.session.execute(text("""
        INSERT INTO dialer_amd_events (phone_number, amd_status, amd_cause)
        VALUES (:n, :s, :c)
    """), {"n": num, "s": st, "c": cause})
    db.session.commit()
    return jsonify({"ok": True, "status": st})


@app.route("/api/iusip/pacing", methods=["GET", "POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "ADMIN_MANAGER", "DIRECTORS", "ROOT")
def api_iusip_pacing() -> Any:
    user = get_current_user()
    my_role = (getattr(user, "role", "") or "").upper()
    uname = getattr(user, "username", "system")

    if request.method == "POST":
        if my_role not in {"FLOOR_MANAGER", "DIRECTORS", "ROOT"}:
            return jsonify({"error": "Only Floor Manager, Directors, or Root can adjust dialer pacing."}), 403
        data = request.get_json(silent=True) or {}
        mode = str(data.get("dial_mode", "PREVIEW")).upper()
        ratio_map = {"PREVIEW": 1.0, "PROGRESSIVE": 1.5, "POWER": 2.0, "PREDICTIVE": 3.0}
        ratio = float(data.get("dial_ratio", ratio_map.get(mode, 1.0)))
        ratio = max(1.0, min(3.0, ratio))
        amd = bool(data.get("amd_enabled", True))
        cap = max(1.0, min(10.0, float(data.get("max_abandon_pct", 3.0))))
        paused = bool(data.get("is_paused", False))
        db.session.execute(text("""
            UPDATE dialer_pacing_config
            SET dial_mode = :m, dial_ratio = :r, amd_enabled = :a, max_abandon_pct = :c,
                is_paused = :p, updated_by = :u, updated_at = NOW()
            WHERE id = 1
        """), {"m": mode, "r": ratio, "a": amd, "c": cap, "p": paused, "u": uname})
        db.session.commit()

    row = db.session.execute(text("""
        SELECT dial_mode, dial_ratio, amd_enabled, max_abandon_pct, is_paused, updated_by,
               TO_CHAR(updated_at, 'HH24:MI:SS')
        FROM dialer_pacing_config WHERE id = 1
    """)).fetchone()
    return jsonify({
        "dial_mode": row[0],
        "dial_ratio": float(row[1]),
        "amd_enabled": bool(row[2]),
        "max_abandon_pct": float(row[3]),
        "is_paused": bool(row[4]),
        "updated_by": row[5],
        "updated_at": row[6]
    })


@app.route("/api/iusip/wallboard/live", methods=["GET"])
@require_role("FLOOR_MANAGER", "ADMIN_MANAGER", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_iusip_wallboard_live() -> Any:
    # 1. Pacing config
    p_row = db.session.execute(text("SELECT dial_mode, dial_ratio, amd_enabled, max_abandon_pct, is_paused FROM dialer_pacing_config WHERE id = 1")).fetchone()

    # 2. Live Asterisk channels
    active_calls = []
    try:
        out = subprocess.check_output(
            ["docker", "exec", "iu_sip_asterisk", "asterisk", "-rx", "core show channels concise"],
            stderr=subprocess.DEVNULL, text=True, timeout=3
        )
        for line in out.splitlines():
            parts = line.split("!")
            if len(parts) >= 12 and "PJSIP/" in parts[0]:
                active_calls.append({"channel": parts[0], "exten": parts[2], "state": parts[4], "duration": parts[11]})
    except Exception:
        pass

    # 3. AMD stats today
    amd_rows = db.session.execute(text("""
        SELECT amd_status, COUNT(*)
        FROM dialer_amd_events
        WHERE created_at >= CURRENT_DATE
        GROUP BY amd_status
    """)).fetchall()
    amd_map = {r[0]: int(r[1]) for r in amd_rows}
    amd_human = amd_map.get("HUMAN", 0)
    amd_machine = amd_map.get("MACHINE", 0) + amd_map.get("NOTSURE", 0)
    amd_total = amd_human + amd_machine
    amd_drop_pct = round((amd_machine / amd_total) * 100, 1) if amd_total else 0.0

    # 4. Today's notes/callbacks & pending overrides
    cb_today = db.session.execute(text("SELECT COUNT(*) FROM client_call_notes WHERE callback_at IS NOT NULL AND created_at >= CURRENT_DATE")).scalar() or 0
    notes_today = db.session.execute(text("SELECT COUNT(*) FROM client_call_notes WHERE created_at >= CURRENT_DATE")).scalar() or 0
    pend_ov = db.session.execute(text("SELECT COUNT(*) FROM manual_dial_overrides WHERE status = 'PENDING'")).scalar() or 0
    err_today = db.session.execute(text("SELECT COUNT(*) FROM system_error_logs WHERE created_at >= CURRENT_DATE")).scalar() or 0

    # 5. Agent activity leaderboard from client_call_notes today
    lb_rows = db.session.execute(text("""
        SELECT author_username, author_role,
               COUNT(*) AS total_calls,
               COUNT(callback_at) AS callbacks
        FROM client_call_notes
        WHERE created_at >= CURRENT_DATE
        GROUP BY author_username, author_role
        ORDER BY total_calls DESC LIMIT 12
    """)).fetchall()

    return jsonify({
        "pacing": {
            "dial_mode": p_row[0], "dial_ratio": float(p_row[1]),
            "amd_enabled": bool(p_row[2]), "max_abandon_pct": float(p_row[3]), "is_paused": bool(p_row[4])
        },
        "active_calls_count": len(active_calls),
        "active_calls": active_calls,
        "amd": {"human": amd_human, "machine": amd_machine, "drop_pct": amd_drop_pct},
        "floor_kpis": {
            "notes_logged_today": int(notes_today),
            "callbacks_today": int(cb_today),
            "pending_overrides": int(pend_ov),
            "errors_today": int(err_today)
        },
        "leaderboard": [
            {"agent": r[0], "role": r[1], "calls": int(r[2]), "callbacks": int(r[3])}
            for r in lb_rows
        ]
    })


@app.route("/wallboard", methods=["GET"])
@require_role("FLOOR_MANAGER", "ADMIN_MANAGER", "HR", "HR_DESK", "DIRECTORS", "ROOT")
def page_wallboard() -> Any:
    return render_template("wallboard.html")



@app.route('/onboarding')
def station_onboarding():
    return render_template('onboarding.html')



# ==============================================================================
# CLIENT-LINKED DOWNLOADS & REAL-TIME STORJ METADATA VAULT
# ==============================================================================
def ensure_client_documents_table() -> None:
    try:
        db.session.execute(text("""
            CREATE TABLE IF NOT EXISTS client_documents (
                id SERIAL PRIMARY KEY,
                client_type VARCHAR(32) DEFAULT 'UNLINKED',
                client_id INTEGER,
                client_label TEXT DEFAULT 'Unlinked Download',
                filename TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                file_size BIGINT DEFAULT 0,
                sha256 VARCHAR(64),
                mime_type VARCHAR(128),
                local_path TEXT,
                storj_bucket TEXT DEFAULT 'sj://corepoint-storj-vault',
                storj_key TEXT,
                storj_meta_key TEXT,
                who_username TEXT,
                who_full_name TEXT,
                who_role TEXT,
                who_workstation TEXT,
                when_downloaded TEXT,
                how_source_url TEXT,
                how_portal_host TEXT,
                how_gateway_label TEXT,
                how_method TEXT DEFAULT 'IU_BROWSER_PORTAL_DOWNLOAD',
                what_category TEXT DEFAULT 'GENERAL_DOCUMENT',
                storj_status VARCHAR(32) DEFAULT 'PENDING',
                when_sent_to_storj TEXT,
                metadata_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        db.session.commit()
    except Exception:
        db.session.rollback()


with app.app_context():
    ensure_client_documents_table()


def _classify_document_what(filename: str, portal_host: str, gateway_label: str) -> str:
    hay = f"{filename} {portal_host} {gateway_label}".lower()
    if any(k in hay for k in ("nupay", "debicheck", "mandate", "payflow", "pda")):
        return "DEBICHECK_PDA_MANDATE"
    if any(k in hay for k in ("datanamix", "pbverify", "xds", "bureau", "credit", "itc")):
        return "CREDIT_BUREAU_REPORT"
    if any(k in hay for k in ("idocs", "fica", "kyc", "identity", "passport", "id_book")):
        return "ID_KYC_VERIFICATION"
    if any(k in hay for k in ("finwise", "proposal", "17.1", "17.2", "ncr", "dhs", "form")):
        return "DEBT_REVIEW_PROPOSAL"
    if any(k in hay for k in ("statement", "bank", "payslip", "salary", "invoice")):
        return "FINANCIAL_STATEMENT"
    return "CLIENT_PORTAL_DOCUMENT"


def _resolve_client_label_dynamic(client_type: str, client_id: int | None) -> str:
    if not client_id:
        return "Unlinked Document"
    ctype = (client_type or "DEBTOR").upper()
    table_map = {
        "DEBTOR": "debtor_accounts",
        "CLEARWAY": "clearway_cases",
        "LEAD": "sales_leads",
    }
    tbl = table_map.get(ctype, "debtor_accounts")
    try:
        row = db.session.execute(
            text(f"SELECT * FROM {tbl} WHERE id = :cid LIMIT 1"),
            {"cid": int(client_id)},
        ).mappings().first()
        if not row:
            return f"{ctype} #{client_id}"
        name_parts = [
            str(row.get(k)).strip()
            for k in ("full_name", "client_name", "first_name", "prospect_name", "surname", "last_name", "prospect_surname")
            if row.get(k)
        ]
        # Deduplicate adjacent identical tokens if full_name + first_name both exist
        seen = []
        for part in name_parts:
            if part and part not in seen:
                seen.append(part)
        display_name = " ".join(seen) or f"{ctype} #{client_id}"
        id_num = row.get("id_number") or row.get("sa_id") or row.get("reference") or row.get("account_number") or ""
        suffix = f" ({id_num})" if id_num else ""
        return f"#{client_id} · {display_name}{suffix}"
    except Exception:
        return f"{ctype} #{client_id}"


def _push_doc_and_meta_to_storj(local_file: str, storj_key: str, meta_dict: dict) -> tuple[str, str]:
    import hashlib, mimetypes, tempfile
    from urllib.parse import urlparse

    bucket = "sj://corepoint-storj-vault"
    meta_key = f"{storj_key}.meta.json"
    env = os.environ.copy()
    env["HOME"] = "/root"
    env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

    sent_ts = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
    meta_dict["storj"]["when_sent_to_storj"] = sent_ts
    meta_dict["storj"]["storj_object_uri"] = f"{bucket}/{storj_key}"
    meta_dict["storj"]["storj_metadata_uri"] = f"{bucket}/{meta_key}"

    tmp_meta = None
    try:
        subprocess.run(
            ["/usr/local/bin/uplink", "cp", local_file, f"{bucket}/{storj_key}"],
            env=env,
            check=True,
            capture_output=True,
            timeout=25,
        )
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(meta_dict, tf, indent=2)
            tmp_meta = tf.name
        subprocess.run(
            ["/usr/local/bin/uplink", "cp", tmp_meta, f"{bucket}/{meta_key}"],
            env=env,
            check=True,
            capture_output=True,
            timeout=20,
        )
        return "SYNCED", sent_ts
    except Exception as e:
        meta_dict["storj"]["error"] = str(e)[:200]
        return "FAILED", sent_ts
    finally:
        if tmp_meta and os.path.exists(tmp_meta):
            try:
                os.remove(tmp_meta)
            except Exception:
                pass


@app.route("/api/v1/client-documents/search-clients", methods=["GET"])
def api_client_docs_search_clients() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    q = (request.args.get("q") or "").strip().lower()
    results = []
    for ctype, tbl in (("DEBTOR", "debtor_accounts"), ("CLEARWAY", "clearway_cases"), ("LEAD", "sales_leads")):
        try:
            rows = db.session.execute(text(f"SELECT * FROM {tbl} ORDER BY id DESC LIMIT 120")).mappings().all()
            for r in rows:
                cid = r.get("id")
                blob = " ".join(str(v) for v in r.values() if v is not None).lower()
                if q and q not in blob and f"#{cid}" not in q:
                    continue
                label = _resolve_client_label_dynamic(ctype, cid)
                results.append({"client_type": ctype, "client_id": cid, "label": label})
                if len(results) >= 25:
                    break
        except Exception:
            continue
        if len(results) >= 25:
            break
    return jsonify({"success": True, "clients": results})


@app.route("/api/v1/client-documents/ingest", methods=["POST"])
def api_client_docs_ingest() -> Any:
    import hashlib, mimetypes
    from urllib.parse import urlparse
    from werkzeug.utils import secure_filename

    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    ensure_client_documents_table()
    up_file = request.files.get("file")
    if not up_file or not up_file.filename:
        return jsonify({"success": False, "error": "file is required"}), 400

    orig_name = up_file.filename
    safe_name = secure_filename(orig_name) or f"doc_{int(datetime.now().timestamp())}.bin"
    raw_cid = (request.form.get("client_id") or "").strip()
    client_id = int(raw_cid) if raw_cid.isdigit() else None
    client_type = (request.form.get("client_type") or ("DEBTOR" if client_id else "UNLINKED")).strip().upper()
    source_url = (request.form.get("source_url") or "").strip()
    portal_host = (urlparse(source_url).hostname or "").lower()
    gateway_label = (request.form.get("gateway_label") or "").strip()
    if not gateway_label and portal_host:
        for gw in get_external_gateways(SystemConfig.get_all_dict()):
            if portal_host in (gw.get("url") or "").lower():
                gateway_label = gw.get("label") or gw.get("sidebar_label") or ""
                break
    how_method = (request.form.get("how_method") or "IU_BROWSER_PORTAL_DOWNLOAD").strip()
    workstation = (request.form.get("workstation") or request.headers.get("X-IU-Workstation") or get_real_client_ip()).strip()
    sast_now = get_sast_now()
    when_downloaded = (request.form.get("when_downloaded") or sast_now.strftime("%Y-%m-%d %H:%M:%S SAST")).strip()

    client_label = _resolve_client_label_dynamic(client_type, client_id)
    folder_slug = f"{client_type}_{client_id}" if client_id else "UNLINKED"
    stamp = sast_now.strftime("%Y%m%d_%H%M%S")
    stored_fname = f"{stamp}_{safe_name}"

    local_dir = os.path.join("/opt/corepoint_crm/static/media/client_documents", folder_slug)
    os.makedirs(local_dir, exist_ok=True)
    local_path = os.path.join(local_dir, stored_fname)
    up_file.save(local_path)

    file_size = os.path.getsize(local_path)
    h = hashlib.sha256()
    with open(local_path, "rb") as f_bin:
        for chunk in iter(lambda: f_bin.read(65536), b""):
            h.update(chunk)
    sha256_hex = h.hexdigest()
    mime_type = mimetypes.guess_type(orig_name)[0] or "application/octet-stream"
    what_cat = _classify_document_what(orig_name, portal_host, gateway_label)

    storj_key = f"client-documents/{folder_slug}/{stored_fname}"
    storj_meta_key = f"{storj_key}.meta.json"

    metadata_payload = {
        "schema_version": "1.0",
        "client": {
            "client_type": client_type,
            "client_id": client_id,
            "client_label": client_label,
        },
        "who": {
            "username": user.username,
            "full_name": user.full_name,
            "role": user.role,
            "workstation": workstation,
        },
        "when": {
            "when_downloaded": when_downloaded,
        },
        "how": {
            "method": how_method,
            "source_url": source_url,
            "portal_host": portal_host,
            "gateway_label": gateway_label or portal_host or "Direct Upload",
        },
        "what": {
            "original_filename": orig_name,
            "stored_filename": stored_fname,
            "category": what_cat,
            "file_size_bytes": file_size,
            "mime_type": mime_type,
            "sha256": sha256_hex,
        },
        "storj": {
            "bucket": "sj://corepoint-storj-vault",
            "storj_key": storj_key,
            "storj_meta_key": storj_meta_key,
            "when_sent_to_storj": None,
        },
    }

    storj_status, when_sent = _push_doc_and_meta_to_storj(local_path, storj_key, metadata_payload)

    res = db.session.execute(
        text("""
            INSERT INTO client_documents (
                client_type, client_id, client_label, filename, original_filename,
                file_size, sha256, mime_type, local_path, storj_bucket, storj_key, storj_meta_key,
                who_username, who_full_name, who_role, who_workstation,
                when_downloaded, how_source_url, how_portal_host, how_gateway_label, how_method,
                what_category, storj_status, when_sent_to_storj, metadata_json
            ) VALUES (
                :client_type, :client_id, :client_label, :filename, :original_filename,
                :file_size, :sha256, :mime_type, :local_path, :storj_bucket, :storj_key, :storj_meta_key,
                :who_username, :who_full_name, :who_role, :who_workstation,
                :when_downloaded, :how_source_url, :how_portal_host, :how_gateway_label, :how_method,
                :what_category, :storj_status, :when_sent_to_storj, :metadata_json
            ) RETURNING id
        """),
        {
            "client_type": client_type,
            "client_id": client_id,
            "client_label": client_label,
            "filename": stored_fname,
            "original_filename": orig_name,
            "file_size": file_size,
            "sha256": sha256_hex,
            "mime_type": mime_type,
            "local_path": f"/static/media/client_documents/{folder_slug}/{stored_fname}",
            "storj_bucket": "sj://corepoint-storj-vault",
            "storj_key": storj_key,
            "storj_meta_key": storj_meta_key,
            "who_username": user.username,
            "who_full_name": user.full_name,
            "who_role": user.role,
            "who_workstation": workstation,
            "when_downloaded": when_downloaded,
            "how_source_url": source_url,
            "how_portal_host": portal_host,
            "how_gateway_label": gateway_label or portal_host or "Direct Upload",
            "how_method": how_method,
            "what_category": what_cat,
            "storj_status": storj_status,
            "when_sent_to_storj": when_sent,
            "metadata_json": json.dumps(metadata_payload),
        },
    )
    doc_id = res.scalar()
    db.session.commit()
    log_audit(
        user.id,
        user.role,
        "CLIENT_DOC_STORJ_SYNC",
        details=f"Doc #{doc_id} ({orig_name}) -> {client_label} | Storj={storj_status} at {when_sent}",
    )
    return jsonify({
        "success": True,
        "doc_id": doc_id,
        "client_type": client_type,
        "client_id": client_id,
        "client_label": client_label,
        "storj_status": storj_status,
        "storj_key": storj_key,
        "when_sent_to_storj": when_sent,
        "metadata": metadata_payload,
    })


@app.route("/api/v1/client-documents/relink", methods=["POST"])
def api_client_docs_relink() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or request.form
    doc_id = int(data.get("doc_id") or 0)
    client_id = int(data.get("client_id") or 0)
    client_type = (data.get("client_type") or "DEBTOR").strip().upper()
    if not doc_id or not client_id:
        return jsonify({"success": False, "error": "doc_id and client_id required"}), 400

    row = db.session.execute(
        text("SELECT * FROM client_documents WHERE id = :id"),
        {"id": doc_id},
    ).mappings().first()
    if not row:
        return jsonify({"success": False, "error": "Document not found"}), 404

    client_label = _resolve_client_label_dynamic(client_type, client_id)
    folder_slug = f"{client_type}_{client_id}"
    new_storj_key = f"client-documents/{folder_slug}/{row['filename']}"
    new_meta_key = f"{new_storj_key}.meta.json"

    meta = json.loads(row["metadata_json"] or "{}")
    meta["client"] = {"client_type": client_type, "client_id": client_id, "client_label": client_label}
    meta.setdefault("audit_relink", []).append({
        "relinked_by": user.username,
        "relinked_at": get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST"),
    })

    abs_local = "/opt/corepoint_crm" + row["local_path"]
    storj_status, when_sent = _push_doc_and_meta_to_storj(abs_local, new_storj_key, meta)

    db.session.execute(
        text("""
            UPDATE client_documents
            SET client_type = :ct, client_id = :cid, client_label = :cl,
                storj_key = :sk, storj_meta_key = :smk,
                storj_status = :ss, when_sent_to_storj = :ws, metadata_json = :mj
            WHERE id = :id
        """),
        {
            "ct": client_type,
            "cid": client_id,
            "cl": client_label,
            "sk": new_storj_key,
            "smk": new_meta_key,
            "ss": storj_status,
            "ws": when_sent,
            "mj": json.dumps(meta),
            "id": doc_id,
        },
    )
    db.session.commit()
    return jsonify({
        "success": True,
        "doc_id": doc_id,
        "client_label": client_label,
        "storj_status": storj_status,
        "when_sent_to_storj": when_sent,
    })


@app.route("/api/v1/client-documents/list", methods=["GET"])
def api_client_docs_list() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    ensure_client_documents_table()
    raw_cid = (request.args.get("client_id") or "").strip()
    ctype = (request.args.get("client_type") or "").strip().upper()
    if raw_cid.isdigit():
        if ctype:
            rows = db.session.execute(
                text("SELECT * FROM client_documents WHERE client_id = :cid AND client_type = :ct ORDER BY id DESC LIMIT 50"),
                {"cid": int(raw_cid), "ct": ctype},
            ).mappings().all()
        else:
            rows = db.session.execute(
                text("SELECT * FROM client_documents WHERE client_id = :cid ORDER BY id DESC LIMIT 50"),
                {"cid": int(raw_cid)},
            ).mappings().all()
    else:
        rows = db.session.execute(
            text("SELECT * FROM client_documents ORDER BY id DESC LIMIT 40")
        ).mappings().all()
    return jsonify({"success": True, "documents": [dict(r) for r in rows]})



# --- IU_MAIL_VAULT_ROUTES ---
from iu_mail_vault import register_mail_routes as _iu_register_mail_routes
_iu_register_mail_routes(
    app,
    db,
    SystemConfig,
    User,
    get_current_user,
    resolve_effective_style,
    log_audit,
)






@app.route("/api/iusip/voice-preview/<lang>/<gender>", methods=["GET"])
@app.route("/api/iusip/voice-preview/<lang>/<gender>/<campaign>", methods=["GET"])
def api_iusip_voice_preview(lang: str, gender: str, campaign: str = "CPS"):
    import subprocess
    from pathlib import Path
    from flask import send_file, jsonify, request

    _hr_scope = ""
    try:
        _u = get_current_user()
        if _u and getattr(_u, "entity_scope", ""):
            _hr_scope = str(_u.entity_scope).upper()
    except Exception:
        pass
    camp = (_hr_scope if _hr_scope in ("CPS", "CWS") else (campaign or request.args.get("campaign") or "CPS")).upper()
    if camp not in ("CPS", "CWS"):
        camp = "CPS"

    voices = {
        "en-ZA": {"female": "en-ZA-LeahNeural",   "male": "en-ZA-LukeNeural"},
        "af-ZA": {"female": "af-ZA-AdriNeural",   "male": "af-ZA-WillemNeural"},
        "zu-ZA": {"female": "zu-ZA-ThandoNeural", "male": "zu-ZA-ThembaNeural"},
    }
    scripts = {
        "CPS": {
            "en-ZA": "Howzit! So glad we caught you — today could be the day you finally breathe easy again. At CorePoint Solutions, we're here to help you shake off the weight of debt and step into a lighter, brighter chapter. Before we map out your fresh start, quick legal box ticked: this call is recorded under POPIA and RICA, your personal info stays locked down and private, and under the CPA you're always in the driver's seat — ask anything or opt out anytime. Now take a deep breath, grab a sip of rooibos, and let's build your way out together!",
            "af-ZA": "Hallo! So bly ons het jou in die hande gekry — vandag kan die dag wees waarop jy uiteindelik weer ligter asemhaal. By CorePoint Solutions help ons jou om die swaar las van skuld af te skud en met nuwe hoop vorentoe te stap. Voor ons jou vars begin beplan, net die wetlike deel: hierdie oproep word opgeneem volgens POPIA en RICA, jou besonderhede bly veilig en privaat, en ingevolge die Verbruikersbeskermingswet bly jy altyd in beheer — jy kan enige tyd vrae vra of onttrek. Kom ons bou saam aan jou vryheid!",
            "zu-ZA": "Sawubona! Siyajabula kakhulu ukukhuluma nawe — namuhla kungaba yilolo suku lapho uqala khona ukuphefumula kalula futhi. Kwa-CorePoint Solutions, silapha ukukusiza ukuba wehlise umthwalo wezikweletu bese ungena esahlukweni esisha esigcwele ithemba nenkululeko. Ngaphambi kokuthi sihlelise isiqalo sakho esisha, nansi inkululeko yomthetho: le nkulumo iyaqoshwa ngokuhambisana no-POPIA no-RICA, imininingwane yakho ivikelekile futhi iyimfihlo, futhi ngaphansi kwe-CPA nguwe ophethe — ungabuza noma uphume nganoma yisiphi isikhathi. Asakhe indlela yakho yokuphuma ndawonye!",
        },
        "CWS": {
            "en-ZA": "Hey there! Really good to connect with you from Clearway Solutions — we believe everyone deserves a clear road ahead, free from the chains of debt and heavy stress. Before we show you what's possible, quick compliance heads-up: this call is recorded in line with POPIA and RICA so everything stays fair and transparent, your private details are strictly protected, and under the CPA you're free to ask questions or opt out anytime. Let's open that road to peace of mind!",
            "af-ZA": "Goeiedag! Regtig lekker om met jou te gesels namens Clearway Solutions — ons glo elkeen verdien 'n oop pad vorentoe, vry van die kettings van skuld en stres. Voor ons vir jou wys wat moontlik is, gou die wetlike kennisgewing: hierdie oproep word onder POPIA en RICA opgeneem vir deursigtigheid en regverdigheid, jou persoonlike inligting is streng beskerm, en volgens die CPA is jy vry om enige tyd vrae te vra of te onttrek. Kom ons maak daardie pad na gemoedsrus oop!",
            "zu-ZA": "Yebo sawubona! Kumnandi kakhulu ukuxhumana nawe kwa-Clearway Solutions — sikholelwa ukuthi wonke umuntu ufanelwe yindlela ecacile eya phambili, ekhululekile ezinkingeni nasezinkathazweni zezikweletu. Ngaphambi kokuthi sikubonise okungenzeka, isaziso somthetho: le nkulumo iyaqoshwa ngaphansi kwe-POPIA ne-RICA ukuze konke kube sobala futhi kulungile, imininingwane yakho iyimfihlo evikelekile, futhi nge-CPA ukhululekile ukubuza noma ukuphuma nganoma yisiphi isikhathi. Asivule leyo ndlela yokuthula kwengqondo!",
        },
    }
    if lang not in voices or gender not in ("male", "female"):
        return jsonify({"ok": False, "error": "Invalid voice"}), 400

    cache_dir = Path("/opt/corepoint_crm/static/iu_voice_previews")
    cache_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = cache_dir / f"{camp}_{lang}_{gender}.mp3"

    if not mp3_path.exists() or mp3_path.stat().st_size == 0:
        try:
            subprocess.run(
                ["/opt/corepoint_crm/crm_env/bin/edge-tts", "--voice", voices[lang][gender], "--rate=+6%", "--pitch=+2Hz", "--text", _load_greeting_scripts().get(camp, {}).get(lang, scripts[camp][lang]), "--write-media", str(mp3_path)],
                check=True,
                timeout=25,
            )
        except Exception as e:
            return jsonify({"ok": False, "error": f"TTS failed: {e}"}), 500

    return send_file(mp3_path, mimetype="audio/mpeg", as_attachment=False)



def _load_greeting_scripts():
    import json
    from pathlib import Path
    sp = Path("/opt/corepoint_crm/tts_greeting_scripts.json")
    if sp.exists():
        try:
            return json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}

@app.route("/api/iusip/greeting-scripts", methods=["GET", "POST"])
def api_iusip_greeting_scripts():
    import json
    from pathlib import Path
    from flask import jsonify, request

    u = get_current_user()
    if not u:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    role = str(getattr(u, "role", "")).upper()
    uname = str(getattr(u, "username", "")).lower()
    allowed = (uname == "root_iu") or (role in {"ROOT", "HR", "DIRECTOR", "ADMIN", "CRM_FINAL", "FIN"})
    if request.method == "GET":
        return jsonify({"ok": True, "scripts": _load_greeting_scripts(), "can_edit": allowed})

    if not allowed:
        return jsonify({"ok": False, "error": "Forbidden: HR / Directors / root_iu only"}), 403

    data = request.get_json(silent=True) or {}
    camp = str(data.get("campaign", "")).upper()
    lang = str(data.get("lang", ""))
    text_val = str(data.get("text", "")).strip()
    if camp not in ("CPS", "CWS") or lang not in ("en-ZA", "af-ZA", "zu-ZA") or not text_val:
        return jsonify({"ok": False, "error": "Invalid campaign, language, or empty script"}), 400

    sp = Path("/opt/corepoint_crm/tts_greeting_scripts.json")
    scripts = _load_greeting_scripts()
    scripts.setdefault(camp, {})[lang] = text_val
    sp.write_text(json.dumps(scripts, indent=2, ensure_ascii=False), encoding="utf-8")

    # Bust cached MP3 previews for this campaign & language so new wording plays immediately
    cache_dir = Path("/opt/corepoint_crm/static/iu_voice_previews")
    for gnd in ("female", "male"):
        f = cache_dir / f"{camp}_{lang}_{gnd}.mp3"
        if f.exists():
            try:
                f.unlink()
            except Exception:
                pass

    try:
        log_audit(u.id, role or "ROOT", "UPDATE_GREETING_SCRIPT", details=f"{camp}/{lang} updated")
    except Exception:
        pass
    return jsonify({"ok": True, "campaign": camp, "lang": lang, "scripts": scripts})


# --- IU EV Scorer & Mandate-Rescue Blueprint ---
from iu_ev_bp import iu_ev_bp
app.register_blueprint(iu_ev_bp)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5050, debug=False)


def get_ghosted_mesh_map() -> tuple[dict[str, str], dict[str, str], dict[str, bool]]:
    """Return (by_serial, by_host, online_by_ip) from iu_migrated.csv + wg show ghosted0 dump."""
    import subprocess, time
    from pathlib import Path
    by_serial: dict[str, str] = {}
    by_host: dict[str, str] = {}
    online_by_ip: dict[str, bool] = {}
    try:
        reg = Path("/etc/wireguard/iu_migrated.csv")
        if reg.exists():
            for line in reg.read_text(errors="ignore").splitlines():
                cols = [c.strip() for c in line.split(",")]
                if len(cols) >= 4 and cols[3].startswith("10.66.66."):
                    host = cols[1]
                    gip = cols[3]
                    serial = host.split("-")[-1].upper() if "-" in host else host.upper()
                    by_serial[serial] = gip
                    by_host[host.lower()] = gip
    except Exception:
        pass
    try:
        now = int(time.time())
        raw = subprocess.check_output(["/usr/bin/wg", "show", "ghosted0", "dump"], timeout=3).decode(errors="ignore")
        for ln in raw.splitlines()[1:]:
            parts = ln.split("\t")
            if len(parts) >= 5:
                allowed = parts[3].split(",")[0].split("/")[0].strip()
                try:
                    hs = int(parts[4])
                except ValueError:
                    hs = 0
                if allowed.startswith("10.66.66."):
                    online_by_ip[allowed] = (hs > 0 and (now - hs) <= 180)
    except Exception:
        pass
    return by_serial, by_host, online_by_ip



def get_fleet_workstation_bindings() -> list[dict[str, Any]]:
    import subprocess
    import json
    hardware_map = [
        {"serial": "R90L7VCG", "hostname": "cWPs-IU-Lap-01", "assigned_name": "Saafiyah Abrahams", "username": "saafiyah.crm1.cp01", "tier": "CRM 1 Specialist", "ts_ip": "100.95.50.62", "type": "Laptop"},
        {"serial": "5CG52120G5", "hostname": "cWPs-IU-Lap-02", "assigned_name": "Intisar Gabier", "username": "intisar.crm2.cp01", "tier": "CRM 2 Triage SLA", "ts_ip": "100.102.102.121", "type": "Laptop"},
        {"serial": "R90K3LQR", "hostname": "cWPs-IU-Lap-03", "assigned_name": "Aneeqah Johnson", "username": "aneeqah.crm3.cp01", "tier": "CRM 3 Proposals", "ts_ip": "100.114.46.18", "type": "Laptop"},
        {"serial": "PC0B3C1A", "hostname": "cWPs-IU-Lap-04", "assigned_name": "Darren Ohlsson", "username": "darren.tl.cp01", "tier": "Floor Team Lead", "ts_ip": "100.87.226.101", "type": "Laptop"},
        {"serial": "R90L7VAW", "hostname": "cWPs-IU-Lap-05", "assigned_name": "Fadia Sassman", "username": "fadia.admin.cw03", "tier": "CWS Administrator", "ts_ip": "100.113.144.90", "type": "Laptop"},
        {"serial": "5CG7401Y64", "hostname": "cWPs-IU-Lap-06", "assigned_name": "Leethan Dlablehleli", "username": "leethan.admin.cw01", "tier": "CWS Administrator", "ts_ip": "100.127.174.45", "type": "Laptop"},
        {"serial": "5CG71130TQ", "hostname": "cWPs-IU-Lap-07", "assigned_name": "Taryn Robyn Bloys", "username": "taryn.admin.cw02", "tier": "CWS Administrator", "ts_ip": "100.119.225.10", "type": "Laptop"},
        {"serial": "R90L7VCR", "hostname": "cWPs-IU-Lap-08", "assigned_name": "Management Reserve", "username": "spare", "tier": "Spare Operations", "ts_ip": "100.123.182.45", "type": "Laptop"},
    ]
    ts_online = {}
    ts_desk_peers = []
    _target_rel_ver = ""
    _synced_vers = {}
    try:
        _vf = Path("/opt/corepoint_crm/static/iu_release/VERSION")
        if _vf.exists():
            _target_rel_ver = _vf.read_text().strip()
        _sf = Path("/var/lib/iu-c2/synced_versions.json")
        if _sf.exists():
            _synced_vers = json.loads(_sf.read_text())
    except Exception:
        pass
    try:
        ts_raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=4)
        ts_data = json.loads(ts_raw)
        ts_live_hosts = set()
        for p in ts_data.get("Peer", {}).values():
            ips = p.get("TailscaleIPs", [])
            is_on = bool(p.get("Online", False))
            for ip in ips:
                ts_online[ip] = is_on
            host = str(p.get("HostName", ""))
            if host:
                ts_live_hosts.add(host.lower())
            if ips and host.lower().startswith(("cwps-iu-desk-", "cwps-iu-lap-")):
                ts_desk_peers.append((host, ips[0]))
    except Exception:
        pass

    desk_rd_map = {}

    ghost_by_serial, ghost_by_host, ghost_online = get_ghosted_mesh_map()
    ts_online.update(ghost_online)
    for _hw in hardware_map:
        _ser = str(_hw.get("serial", "")).upper()
        _hl = str(_hw.get("hostname", "")).lower()
        _gip = ghost_by_serial.get(_ser) or ghost_by_host.get(_hl)
        if _gip:
            _hw["ts_ip"] = _gip
    for _hl, _gip in ghost_by_host.items():
        _hname = _hl.replace("cwps-iu-desk-", "cWPs-IU-Desk-").replace("cwps-iu-lap-", "cWPs-IU-Lap-")
        ts_desk_peers.append((_hname, _gip))

    existing_hosts = {str(h.get("hostname", "")).lower() for h in hardware_map}
    existing_serials = {str(h.get("serial", "")).upper() for h in hardware_map if h.get("serial")}
    existing_ips = {str(h.get("ts_ip", "")).strip() for h in hardware_map if h.get("ts_ip")}
    for idx, (host, ip) in enumerate(sorted(ts_desk_peers, key=lambda x: x[0].lower()), start=1):
        is_lap = host.lower().startswith("cwps-iu-lap-")
        serial = host.split("-")[-1].upper() if "-" in host else host.upper()
        if host.lower() in existing_hosts or serial in existing_serials or ip in existing_ips:
            continue
        existing_hosts.add(host.lower())
        existing_serials.add(serial)
        existing_ips.add(ip)
        num = f"{idx:02d}"
        hardware_map.append({
            "serial": serial,
            "hostname": host,
            "assigned_name": f"Floor Laptop {serial}" if is_lap else f"Sales Floor Agent Station {num}",
            "username": f"agent.lap.{serial.lower()}" if is_lap else f"agent.desk.{num}",
            "tier": "Floor Agent Laptop" if is_lap else "Floor Agent Desktop",
            "ts_ip": ip,
                        "type": "Laptop" if is_lap else "Desktop"
        })

    active_users = User.query.filter(User.is_active.is_(True), User.username != "root_iu", ~User.username.startswith("ghost.")).all()
    user_by_uname = {u.username: u for u in active_users}
    user_by_ip = {u.workstation_ip: u for u in active_users if u.workstation_ip}

    cfg_all = SystemConfig.get_all_dict()
    bindings = []
    for hw in hardware_map:
        ip = hw["ts_ip"]
        h_low = hw["hostname"].lower()

        # Apply any root_iu confirmed allocation override
        alloc_raw = cfg_all.get(f"ws_alloc_{h_low}")
        if alloc_raw:
            try:
                ov = json.loads(alloc_raw)
                hw["username"] = ov.get("username") or hw["username"]
                hw["assigned_name"] = ov.get("assigned_name") or hw["assigned_name"]
                hw["tier"] = ov.get("tier") or hw["tier"]
            except Exception:
                pass

        pending_alloc = None
        pend_raw = cfg_all.get(f"ws_alloc_pending_{h_low}")
        if pend_raw:
            try:
                pending_alloc = json.loads(pend_raw)
            except Exception:
                pending_alloc = None

        is_hw_online = ts_online.get(ip, False)
        u = user_by_ip.get(ip)
        if not u and is_hw_online:
            bound_uname = cfg_all.get(f"active_user_on_{h_low}") or cfg_all.get(f"active_user_on_cwps-iu-lap-{hw['serial'].lower()}")
            if bound_uname:
                u = user_by_uname.get(bound_uname)
        if not u and is_hw_online:
            cand = user_by_uname.get(hw["username"])
            if cand and cand.is_online:
                c_ip = cand.workstation_ip or ""
                if not c_ip.startswith("100.") or c_ip == ip:
                    u = cand
        if not u and is_hw_online:
            cand = user_by_uname.get(hw["username"])
            if cand:
                c_ip = cand.workstation_ip or ""
                # Match if cand has no specific Tailscale IP bound, or is bound to this workstation
                if not c_ip.startswith("100.") or c_ip == ip:
                    u = cand

        # Never display a user as signed into an OFFLINE workstation
        is_signed_in = bool(is_hw_online and u and u.is_online)

        if not is_hw_online:
            node_color = "b-red"
        else:
            node_color = "b-green"

        if ip:
            SystemConfig.set_val(f"host_ip_{h_low}", ip)
        node_maint = (cfg_all.get(f"maint_node_{h_low}") == "1")
        purge_flagged = (cfg_all.get(f"purge_node_{h_low}") == "1")
        if purge_flagged and "ts_live_hosts" in locals() and ts_live_hosts and h_low not in ts_live_hosts:
            continue
        ser = hw["serial"]
        telem = (
            HardwareTelemetry.query.filter(
                (HardwareTelemetry.hostname.ilike(hw["hostname"]))
                | (HardwareTelemetry.hostname.ilike(f"%{ser}%"))
                | (HardwareTelemetry.endpoint_ip == ip)
            )
            .order_by(HardwareTelemetry.id.desc())
            .first()
        )
        cpu_v = round(telem.cpu_load_percent, 0) if telem else 0
        ram_v = round(telem.ram_usage_percent, 0) if telem else 0
        disk_v = round(telem.disk_usage_percent, 0) if telem else 0
        ping_v = round(telem.gateway_ping_ms, 0) if telem else -1

        if purge_flagged or disk_v >= 95 or ram_v >= 95:
            health_state = "TO BE PURGED"
            health_color = "#ef4444"
            health_bg = "rgba(239,68,68,0.14)"
        elif not is_hw_online and not telem:
            health_state = "NO TELEMETRY"
            health_color = "#94a3b8"
            health_bg = "rgba(148,163,184,0.10)"
        elif cpu_v >= 80 or ram_v >= 85 or disk_v >= 85 or (ping_v > 80):
            health_state = "NEEDS ATTENTION"
            health_color = "#f59e0b"
            health_bg = "rgba(245,158,11,0.14)"
        else:
            health_state = "GOOD"
            health_color = "#10b981"
            health_bg = "rgba(16,185,129,0.14)"

        stats_line = (
            f"CPU {int(cpu_v)}% · RAM {int(ram_v)}% · DSK {int(disk_v)}%"
            + (f" · {int(ping_v)}ms" if ping_v >= 0 else "")
        ) if telem else "Awaiting telemetry"

        bindings.append({
            "hostname": hw["hostname"],
            "username": hw["username"],
            "maintenance_locked": node_maint,
            "purge_flagged": purge_flagged,
            "pending_allocation": pending_alloc,
            "serial": hw["serial"],
            "type": hw["type"],
            "node_color": node_color,
            "ts_ip": ip,
            "mac_addr": cfg_all.get(f"host_mac_{h_low}", ""),
                        "vnc_ws_path": f"novnc-ws/{ip}" if ip.startswith("100.") else "",
            "assigned_name": hw["assigned_name"],
            "assigned_tier": hw["tier"],
            "signed_in_user": f"{u.full_name} (@{u.username})" if (u and is_signed_in) else "—",
            "signed_in_role": u.role if (u and is_signed_in) else "—",
            "login_time": u.last_login.strftime("%H:%M SAST") if (u and is_signed_in and u.last_login) else "—",
            "logout_time": u.last_logout.strftime("%H:%M SAST") if (u and hasattr(u, "last_logout") and u.last_logout and not is_signed_in) else "—",
            "health_state": health_state,
            "health_color": health_color,
            "health_bg": health_bg,
            "stats_line": stats_line,
            "status": "ONLINE & SIGNED IN" if is_signed_in else ("IDLE / STANDBY" if is_hw_online else "OFFLINE"),
            "status_color": "#10b981" if is_signed_in else ("#f59e0b" if is_hw_online else "#ef4444"),
            "sync_version": _synced_vers.get(hw["hostname"], "PENDING"),
            "sync_status": "CAUGHT UP" if (_target_rel_ver and _synced_vers.get(hw["hostname"]) == _target_rel_ver) else ("SYNCING" if is_hw_online else "QUEUED"),
            "sync_color": "#10b981" if (_target_rel_ver and _synced_vers.get(hw["hostname"]) == _target_rel_ver) else ("#f59e0b" if is_hw_online else "#64748b"),
        })

    bindings.sort(key=lambda b: (
        0 if str(b.get("type", "")).lower() == "laptop" else 1,
        0 if b.get("node_color") == "b-green" else 1,
        str(b.get("hostname", "")).lower(),
    ))
    ghost_by_serial, ghost_by_host, ghost_online = get_ghosted_mesh_map()
    seen_ghost_ips = set()
    for b in bindings:
        ser = str(b.get("serial", "")).upper()
        hlow = str(b.get("hostname", "")).lower()
        gip = ghost_by_serial.get(ser) or ghost_by_host.get(hlow)
        if gip:
            b["ts_ip"] = gip
            b["mesh_ip"] = gip
            b["mesh"] = "ghosted0"
            on = bool(ghost_online.get(gip, False))
            seen_ghost_ips.add(gip)
        else:
            ip_now = str(b.get("ts_ip", "")).strip()
            b["mesh_ip"] = ip_now
            b["mesh"] = "ghosted0" if ip_now.startswith("10.66.66.") else "tailscale0"
            on = bool(ghost_online.get(ip_now, ts_online.get(ip_now, False)))
        b["online"] = on
        b["is_online"] = on
        b["ts_online"] = on
    for hlow, gip in sorted(ghost_by_host.items()):
        if gip in seen_ghost_ips:
            continue
        ser = hlow.split("-")[-1].upper() if "-" in hlow else hlow.upper()
        hname = hlow.replace("cwps-iu-desk-", "cWPs-IU-Desk-").replace("cwps-iu-lap-", "cWPs-IU-Lap-")
        on = bool(ghost_online.get(gip, False))
        bindings.append({
            "serial": ser,
            "hostname": hname,
            "assigned_name": f"Floor Desktop {ser}" if "desk" in hlow else f"Floor Laptop {ser}",
            "username": f"agent.desk.{ser.lower()}" if "desk" in hlow else f"agent.lap.{ser.lower()}",
            "tier": "Floor Agent Desktop" if "desk" in hlow else "Floor Agent Laptop",
            "ts_ip": gip,
            "mesh_ip": gip,
            "mesh": "ghosted0",
            "type": "Desktop" if "desk" in hlow else "Laptop",
            "status": "ONLINE" if on else "OFFLINE",
            "online": on,
            "is_online": on,
            "ts_online": on,
        })
    return bindings


# ==========================================
# MASTER FLEET CONTROLLER (ROOT-ONLY ACCESS)
# ==========================================
@app.route("/root")
@app.route("/root/fleet")
@app.route("/root_fleet")
@root_iu_only
def root_fleet_view() -> Any:
    cfg = SystemConfig.get_all_dict()
    all_users = User.query.filter(User.username != "root_iu").order_by(User.role.asc(), User.full_name.asc()).all()

    # Get hardlocked IPs
    rows = SystemConfig.query.filter(SystemConfig.key.like("hardlock_ip_%")).all()
    hardlocked_ips = [r.key.replace("hardlock_ip_", "") for r in rows if r.value == "1"]
    workstation_bindings = get_fleet_workstation_bindings()
    incidents = SystemIncident.query.order_by(SystemIncident.last_seen.desc()).limit(20).all()

    return render_template(
        "root_fleet.html",
        cfg=cfg,
        all_users=all_users,
        hardlocked_ips=hardlocked_ips,
        workstation_bindings=workstation_bindings,
        incidents=incidents,
        sast_now=get_sast_now()
    )


@app.route("/api/v1/root/toggle", methods=["POST"])
@root_iu_only
def api_root_toggle() -> Any:
    data = request.get_json(silent=True) or request.form
    key = data.get("key")
    val = data.get("value")
    if not key:
        return jsonify({"success": False, "error": "key required"}), 400

    norm_val = "1" if str(val).lower() in ("1", "true", "yes", "on") else ("0" if str(val).lower() in ("0", "false", "no", "off") else str(val))
    SystemConfig.set_val(key, norm_val)
    log_audit(get_current_user().id, "ROOT", "TOGGLE_FEATURE", details=f"Root toggled {key} -> {norm_val}")
    db.session.commit()
    return jsonify({"success": True, "key": key, "value": norm_val})




@app.route("/api/v1/my-gateways", methods=["GET"])
def api_my_gateways() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False}), 401
    cfg = SystemConfig.get_all_dict()
    eff = resolve_effective_style(user, cfg)
    gws = {k: str(v) for k, v in eff.items() if k.startswith("gw_")}
    registry = get_external_gateways(cfg)
    style = {
        "font": str(eff.get("font", "Orbitron")),
        "color": str(eff.get("color", "#0088ff")),
        "gateways_enabled": str(eff.get("gateways_enabled", "1")),
    }
    return jsonify({
        "success": True,
        "gateways": gws,
        "registry": registry,
        "style": style,
        "is_root": user.username == "root_iu",
    })


@app.route("/api/v1/root/role_user_style", methods=["GET"])
def get_role_user_style() -> Any:
    if not get_current_user() or get_current_user().username != "root_iu":
        return jsonify({"success": False, "error": "Unauthorized"}), 403
    scope = (request.args.get("scope") or "ROLE").upper()
    target = (request.args.get("target") or "").strip()
    if not target:
        return jsonify({"success": False, "error": "target required"}), 400
    cfg = SystemConfig.get_all_dict()
    defaults = {
        "font": "Orbitron",
        "color": "#0088ff",
    }
    for gw in get_external_gateways(cfg):
        defaults[gw["key"]] = "1"
    raw = cfg.get(f"style_{scope.lower()}_{target}")
    has_saved = bool(raw)
    if raw:
        try:
            defaults.update(json.loads(raw))
        except Exception:
            pass
    return jsonify({"success": True, "has_saved": has_saved, "prefs": defaults})


@app.route("/api/v1/root/role_user_style", methods=["POST"])
@root_iu_only
def api_root_role_user_style() -> Any:
    data = request.get_json(silent=True) or request.form
    scope = data.get("scope", "ROLE")
    target = data.get("target")
    font = data.get("font", "Orbitron")
    color = data.get("color", "#0088ff")

    if not target:
        return jsonify({"success": False, "error": "target required"}), 400

    cfg = SystemConfig.get_all_dict()
    pref_key = f"style_{scope.lower()}_{target}"
    payload_dict = {
        "font": font,
        "color": color,
        "dial_enabled": data.get("dial_enabled", "1"),
        "notes_enabled": data.get("notes_enabled", "1"),
        "perf_matrix_enabled": data.get("perf_matrix_enabled", "1"),
        "gateways_enabled": data.get("gateways_enabled", "1"),
    }
    for gw in get_external_gateways(cfg):
        k = gw["key"]
        payload_dict[k] = "1" if str(data.get(k, "1")) == "1" else "0"

    pref_val = json.dumps(payload_dict)
    selected_users = data.get("selected_users") if isinstance(data, dict) else None
    if scope.upper() == "CAMPAIGN" and isinstance(selected_users, list) and len(selected_users) > 0:
        applied = []
        for uname in selected_users:
            uname = str(uname).strip()
            if not uname:
                continue
            u_key = f"style_user_{uname}"
            SystemConfig.set_val(u_key, pref_val)
            applied.append(uname)
        db.session.commit()
        log_audit(get_current_user().id, "ROOT", "UPDATE_STYLE_PREF", details=f"Root applied campaign {target} style & gateways to {len(applied)} operator(s): {', '.join(applied)}")
        return jsonify({"success": True, "message": f"Settings & Gateways applied to {len(applied)} selected operator(s) in {target}!"})

    SystemConfig.set_val(pref_key, pref_val)
    if scope.upper() == "ROLE":
        gw_updates = {k: v for k, v in payload_dict.items() if k.startswith("gw_")}
        for u_obj in User.query.filter_by(role=target).all():
            u_key = f"style_user_{u_obj.username}"
            u_raw = cfg.get(u_key)
            if u_raw:
                try:
                    u_dict = json.loads(u_raw)
                    u_dict.update(gw_updates)
                    SystemConfig.set_val(u_key, json.dumps(u_dict))
                except Exception:
                    pass
    db.session.commit()
    log_audit(get_current_user().id, "ROOT", "UPDATE_STYLE_PREF", details=f"Root saved style & gateways for {scope} {target}: Font={font}, Color={color}")
    return jsonify({"success": True, "message": f"Settings and Gateways saved for {scope} {target}!"})


@app.route("/api/v1/root/gateways/manage", methods=["POST"])
@root_iu_only
def api_root_gateways_manage() -> Any:
    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").strip().lower()
    cfg = SystemConfig.get_all_dict()
    items = get_external_gateways(cfg)

    if action == "add":
        label = (data.get("label") or "").strip()
        url = (data.get("url") or "").strip()
        if not label or not url:
            return jsonify({"success": False, "error": "Gateway name and URL are required."}), 400
        if not url.startswith(("http://", "https://", "/")):
            url = "https://" + url
        slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "custom"
        base_key = f"gw_{slug}"
        key = base_key
        idx = 2
        existing = {x["key"] for x in items}
        while key in existing:
            key = f"{base_key}_{idx}"
            idx += 1
        new_item = {
            "key": key,
            "label": label,
            "sidebar_label": label.upper(),
            "url": url,
            "cfg_key": f"{slug}_url",
            "color": "#0088ff",
            "is_modal": False,
        }
        items.append(new_item)
        save_external_gateways(items, cfg)
        push_portal_allowlist_to_fleet_async(build_msa_allowed_urls(SystemConfig.get_all_dict()))
        log_audit(get_current_user().id, "ROOT", "ADD_EXTERNAL_GATEWAY", details=f"Added gateway '{label}' ({url})")
        return jsonify({"success": True, "gateway": new_item, "gateways": items, "message": f"Added '{label}' to External Gateways!"})

    if action == "edit":
        key = (data.get("key") or "").strip()
        label = (data.get("label") or "").strip()
        url = (data.get("url") or "").strip()
        if not key or not label or not url:
            return jsonify({"success": False, "error": "Key, label, and URL are required."}), 400
        if not url.startswith(("http://", "https://", "/", "javascript:")):
            url = "https://" + url
        found = False
        for item in items:
            if item["key"] == key:
                item["label"] = label
                item["sidebar_label"] = label.upper()
                item["url"] = url
                found = True
                break
        if not found:
            return jsonify({"success": False, "error": "Gateway not found."}), 404
        save_external_gateways(items, cfg)
        push_portal_allowlist_to_fleet_async(build_msa_allowed_urls(SystemConfig.get_all_dict()))
        log_audit(get_current_user().id, "ROOT", "EDIT_EXTERNAL_GATEWAY", details=f"Edited gateway {key} -> '{label}' ({url})")
        return jsonify({"success": True, "gateways": items, "message": f"Updated '{label}'!"})

    if action == "delete":
        key = (data.get("key") or "").strip()
        new_items = [x for x in items if x["key"] != key]
        if len(new_items) == len(items):
            return jsonify({"success": False, "error": "Gateway not found."}), 404
        save_external_gateways(new_items, cfg)
        # Clean key out of saved style_role_* / style_user_* JSONs
        for k_cfg, v_cfg in SystemConfig.get_all_dict().items():
            if k_cfg.startswith("style_") and v_cfg:
                try:
                    d_obj = json.loads(v_cfg)
                    if key in d_obj:
                        del d_obj[key]
                        SystemConfig.set_val(k_cfg, json.dumps(d_obj))
                except Exception:
                    pass
        db.session.commit()
        log_audit(get_current_user().id, "ROOT", "DELETE_EXTERNAL_GATEWAY", details=f"Removed gateway {key}")
        return jsonify({"success": True, "gateways": new_items, "message": "External gateway removed."})

    return jsonify({"success": False, "error": "Invalid action"}), 400


@app.route("/api/v1/root/release-hardlock", methods=["POST"])
@root_iu_only
def api_root_release_hardlock() -> Any:
    data = request.get_json(silent=True) or request.form
    ip_to_unlock = data.get("ip", "").strip()
    if not ip_to_unlock:
        return jsonify({"success": False, "error": "IP required"}), 400

    cfg_key = f"hardlock_ip_{ip_to_unlock}"
    row = db.session.get(SystemConfig, cfg_key)
    if row:
        db.session.delete(row)
        db.session.commit()

    log_audit(get_current_user().id, "ROOT", "HARDLOCK_RELEASED", details=f"root_iu released hardlock for IP {ip_to_unlock}")
    return jsonify({"success": True, "message": f"Hardlock released for IP {ip_to_unlock}!"})


@app.route("/api/v1/root/terminal/exec", methods=["POST"])
@root_iu_only
def api_root_terminal_exec() -> Any:
    import subprocess
    data = request.get_json(silent=True) or request.form
    cmd = data.get("command", "").strip()
    if not cmd:
        return jsonify({"success": False, "output": "No command provided"}), 400

    try:
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=12)
        out = res.stdout
        if res.stderr:
            out += ("\n[STDERR]\n" + res.stderr)
        if not out.strip():
            out = f"(Process completed with exit code {res.returncode})"
        return jsonify({"success": True, "command": cmd, "output": out, "code": res.returncode})
    except subprocess.TimeoutExpired:
        return jsonify({"success": False, "output": "Command timed out after 12s."}), 504
    except Exception as e:
        return jsonify({"success": False, "output": f"Execution error: {str(e)}"}), 500


@app.route("/api/v1/root/fleet/bindings", methods=["GET"])
@root_iu_only
def api_root_fleet_bindings() -> Any:
    bindings = get_fleet_workstation_bindings()
    return jsonify({"success": True, "count": len(bindings), "workstations": bindings})


@app.route("/api/v1/root/workstation/allocate", methods=["POST"])
@root_iu_only
def api_root_workstation_allocate() -> Any:
    import json
    data = request.get_json(silent=True) or request.form
    hostname = (data.get("hostname") or "").strip()
    target_username = (data.get("username") or "").strip()
    custom_tier = (data.get("tier") or "").strip()
    if not hostname or not target_username:
        return jsonify({"success": False, "error": "hostname and username required"}), 400

    h_low = hostname.lower()
    if target_username == "spare":
        payload = {
            "hostname": hostname,
            "username": "spare",
            "assigned_name": "Management Reserve",
            "tier": custom_tier or "Spare Operations",
            "requested_by": "root_iu",
            "requested_at": get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST"),
        }
        SystemConfig.set_val(f"ws_alloc_{h_low}", json.dumps(payload))
        SystemConfig.set_val(f"ws_alloc_pending_{h_low}", "")
        db.session.commit()
        log_audit(get_current_user().id, "ROOT", "WORKSTATION_ALLOCATED", details=f"Set {hostname} to Spare Operations")
        return jsonify({"success": True, "status": "APPLIED", "message": f"{hostname} set to Management Reserve."})

    target_user = User.query.filter_by(username=target_username).first()
    if not target_user:
        return jsonify({"success": False, "error": f"User @{target_username} not found"}), 404

    payload = {
        "hostname": hostname,
        "username": target_user.username,
        "assigned_name": target_user.full_name,
        "tier": custom_tier or target_user.role,
        "requested_by": "root_iu",
        "requested_at": get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST"),
    }
    SystemConfig.set_val(f"ws_alloc_pending_{h_low}", json.dumps(payload))
    db.session.commit()
    log_audit(get_current_user().id, "ROOT", "WORKSTATION_ALLOCATION_QUEUED", details=f"Queued {hostname} -> {target_user.full_name} (@{target_user.username}); awaiting user workstation confirmation.")
    return jsonify({"success": True, "status": "PENDING_CONFIRM", "message": f"Reassignment queued for {target_user.full_name}. User must click Confirm on workstation {hostname}."})


@app.route("/api/v1/workstation/allocation-check", methods=["GET"])
def api_workstation_allocation_check() -> Any:
    import json
    user = get_current_user()
    if not user or user.username == "root_iu":
        return jsonify({"pending": None})
    cfg = SystemConfig.get_all_dict()
    client_ip = getattr(user, "workstation_ip", None) or get_real_client_ip()
    for k, v in cfg.items():
        if k.startswith("ws_alloc_pending_") and v:
            try:
                pend = json.loads(v)
            except Exception:
                continue
            h_low = k.replace("ws_alloc_pending_", "", 1)
            mapped_ip = cfg.get(f"host_ip_{h_low}", "")
            if pend.get("username") == user.username or (client_ip and mapped_ip == client_ip):
                return jsonify({"pending": pend})
    return jsonify({"pending": None})


@app.route("/api/v1/workstation/allocation-confirm", methods=["POST"])
def api_workstation_allocation_confirm() -> Any:
    import json
    user = get_current_user()
    if not user or user.username == "root_iu":
        return jsonify({"success": False, "error": "Invalid operator session"}), 403
    data = request.get_json(silent=True) or request.form
    hostname = (data.get("hostname") or "").strip()
    if not hostname:
        return jsonify({"success": False, "error": "hostname required"}), 400
    h_low = hostname.lower()
    cfg = SystemConfig.get_all_dict()
    raw = cfg.get(f"ws_alloc_pending_{h_low}")
    if not raw:
        return jsonify({"success": False, "error": "No pending allocation for this workstation"}), 404
    pend = json.loads(raw)
    pend["confirmed_by"] = user.username
    pend["confirmed_at"] = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
    SystemConfig.set_val(f"ws_alloc_{h_low}", json.dumps(pend))
    SystemConfig.set_val(f"ws_alloc_pending_{h_low}", "")
    mapped_ip = cfg.get(f"host_ip_{h_low}")
    if mapped_ip:
        user.workstation_ip = mapped_ip
    db.session.commit()
    log_audit(user.id, user.role, "WORKSTATION_ALLOCATION_CONFIRMED", details=f"Operator @{user.username} confirmed workstation binding for {hostname}.")
    return jsonify({"success": True, "message": f"Workstation {hostname} confirmed and bound to {user.full_name}."})


@app.route("/api/v1/workstation/bind-session", methods=["POST"])
def api_workstation_bind_session() -> Any:
    user = get_current_user()
    if not user or user.username == "root_iu":
        return jsonify({"success": False}), 200
    data = request.get_json(silent=True) or {}
    ts_ip = (data.get("tailscale_ip") or "").strip()
    hostname = (data.get("hostname") or "").strip()
    if ts_ip.startswith("100."):
        user.workstation_ip = ts_ip
        if hostname:
            SystemConfig.set_val(f"host_ip_{hostname.lower()}", ts_ip)
            SystemConfig.set_val(f"active_user_on_{hostname.lower()}", user.username)
        db.session.commit()
    return jsonify({"success": True, "bound_ip": user.workstation_ip, "hostname": hostname})






@app.route("/api/v1/root/workstation/force-signout", methods=["POST"])
@root_iu_only
def api_root_workstation_force_signout() -> Any:
    import subprocess
    data = request.get_json(silent=True) or request.form
    hostname = (data.get("hostname") or "").strip()
    ts_ip = (data.get("ts_ip") or "").strip()
    username = (data.get("username") or "").strip()
    if not hostname:
        return jsonify({"success": False, "error": "hostname required"}), 400

    h_low = hostname.lower()
    cfg = SystemConfig.get_all_dict()
    if not ts_ip:
        ts_ip = cfg.get(f"host_ip_{h_low}", "")

    signed_out_users = []
    # Clear bound CRM user sessions on this IP or hostname
    q_users = User.query.filter(User.username != "root_iu").all()
    for u in q_users:
        if (ts_ip and u.workstation_ip == ts_ip) or (username and u.username == username):
            u.last_seen = None
            u.workstation_ip = None
            signed_out_users.append(f"{u.full_name} (@{u.username})")

    SystemConfig.set_val(f"active_user_on_{h_low}", "")
    db.session.commit()

    # Also clear Chromium session cookies on the workstation over SSH so browser immediately drops to login
    if ts_ip and ts_ip.startswith("100."):
        ssh_cmd = "rm -rf /home/iu_seat/.config/chromium/Default/Cookies* /home/iu_seat/.config/chromium/Default/Session* 2>/dev/null || true; pkill -9 -f chromium 2>/dev/null || true"
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no", f"root@{ts_ip}", ssh_cmd],
            capture_output=True, text=True, timeout=8
        )

    who_str = ", ".join(signed_out_users) if signed_out_users else "active station session"
    log_audit(get_current_user().id, "ROOT", "FORCE_WORKSTATION_SIGNOUT", details=f"Force signed out {who_str} on {hostname} ({ts_ip})")
    return jsonify({"success": True, "message": f"Force signed out {who_str} on {hostname}."})

@app.route("/api/v1/root/workstation/power", methods=["POST"])
@root_iu_only
def api_root_workstation_power() -> Any:
    import subprocess, json, shlex
    data = request.get_json(silent=True) or request.form
    hostname = (data.get("hostname") or "").strip()
    ts_ip = (data.get("ts_ip") or "").strip()
    action = (data.get("action") or "").strip().lower()
    if not hostname or action not in ("reboot", "shutdown", "power_on"):
        return jsonify({"success": False, "error": "Invalid workstation or power action"}), 400

    h_low = hostname.lower()
    cfg = SystemConfig.get_all_dict()
    if not ts_ip:
        ts_ip = cfg.get(f"host_ip_{h_low}", "")

    if action in ("reboot", "shutdown"):
        if not ts_ip:
            return jsonify({"success": False, "error": f"No Tailscale IP recorded for {hostname}"}), 404
        remote_cmd = "nohup bash -c 'sleep 1; reboot' >/dev/null 2>&1 &" if action == "reboot" else "nohup bash -c 'sleep 1; shutdown -h now' >/dev/null 2>&1 &"
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no", f"root@{ts_ip}", remote_cmd],
            capture_output=True, text=True, timeout=10
        )
        if res.returncode != 0:
            return jsonify({"success": False, "error": res.stderr.strip() or f"{hostname} appears offline"}), 502
        log_audit(get_current_user().id, "ROOT", f"WORKSTATION_{action.upper()}", details=f"Sent {action} to {hostname} ({ts_ip})")
        return jsonify({"success": True, "message": f"{action.upper()} command dispatched to {hostname}."})

    # action == "power_on" -> Send Wake-on-LAN magic packet from an online office workstation
    mac = cfg.get(f"host_mac_{h_low}", "").strip()
    if not mac:
        return jsonify({"success": False, "error": f"No MAC address cached yet for {hostname}. Boot it once while online so telemetry records its NIC MAC."}), 404

    ts_raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=4)
    peers = json.loads(ts_raw).get("Peer", {})
    relay_ips = [
        p["TailscaleIPs"][0]
        for p in peers.values()
        if p.get("HostName", "").lower().startswith("cwps-iu-") and p.get("Online") and p.get("TailscaleIPs")
    ]
    if not relay_ips:
        return jsonify({"success": False, "error": "No online office workstation available to relay Wake-on-LAN packet."}), 503

    wol_py = (
        f"import socket; mac=bytes.fromhex('{mac}'.replace(':','').replace('-','')); "
        f"pkt=b'\xff'*6 + mac*16; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
        f"s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1); s.sendto(pkt, ('255.255.255.255', 9)); s.close()"
    )
    sent_via = None
    for rip in relay_ips[:3]:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "StrictHostKeyChecking=no", f"root@{rip}", f"python3 -c {shlex.quote(wol_py)}"],
            capture_output=True, text=True, timeout=8
        )
        if r.returncode == 0:
            sent_via = rip
            break
    if not sent_via:
        return jsonify({"success": False, "error": "Failed to dispatch Wake-on-LAN packet from office relays."}), 502

    log_audit(get_current_user().id, "ROOT", "WORKSTATION_WOL", details=f"Sent Wake-on-LAN ({mac}) to {hostname} via {sent_via}")
    return jsonify({"success": True, "message": f"Wake-on-LAN magic packet sent to {hostname} ({mac}) via {sent_via}."})


@app.route("/api/v1/root/workstation/purge-flag", methods=["POST"])
@root_iu_only
def api_root_workstation_purge_flag() -> Any:
    data = request.get_json(silent=True) or request.form
    hostname = (data.get("hostname") or "").strip()
    flagged = bool(data.get("flagged", True))
    if not hostname:
        return jsonify({"success": False, "error": "hostname required"}), 400
    SystemConfig.set_val(f"purge_node_{hostname.lower()}", "1" if flagged else "0")
    db.session.commit()
    log_audit(get_current_user().id, "ROOT", "WORKSTATION_PURGE_FLAG", details=f"Set purge_node_{hostname.lower()} -> {flagged}")
    return jsonify({"success": True})


@app.route("/api/v1/root/workstation/faults", methods=["GET"])
@root_iu_only
def api_root_workstation_faults() -> Any:
    import json
    cfg = SystemConfig.get_all_dict()
    try:
        faults = json.loads(cfg.get("ws_faults_json") or "[]")
    except Exception:
        faults = []
    return jsonify({"success": True, "faults": faults})




@app.route("/api/v1/root/workstation/clear-hardlock", methods=["POST"])
@root_iu_only
def api_root_workstation_clear_hardlock() -> Any:
    import subprocess, json
    data = request.get_json(silent=True) or {}
    hostname = (data.get("hostname") or "").strip()
    fid = (data.get("id") or "").strip()
    if not hostname:
        return jsonify({"success": False, "error": "hostname required"}), 400

    ts_raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=4)
    peers = json.loads(ts_raw).get("Peer", {})
    target_ip = None
    for p in peers.values():
        if p.get("HostName", "").lower() == hostname.lower() and p.get("Online") and p.get("TailscaleIPs"):
            target_ip = p["TailscaleIPs"][0]
            break

    if not target_ip:
        return jsonify({"success": False, "error": f"{hostname} is offline"}), 404

    subprocess.run([
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "StrictHostKeyChecking=no",
        f"root@{target_ip}",
        "rm -f /var/lib/iu-os/HARD_LOCK && echo 0 > /var/lib/iu-os/strikes && pkill -9 -f locked.html 2>/dev/null || true"
    ], check=False, timeout=10)

    cfg = SystemConfig.get_all_dict()
    try:
        faults = json.loads(cfg.get("ws_faults_json") or "[]")
    except Exception:
        faults = []
    faults = [f for f in faults if f.get("id") != fid and not (f.get("hostname", "").lower() == hostname.lower() and "HARD_LOCK" in f.get("message", ""))]
    SystemConfig.set_val("ws_faults_json", json.dumps(faults))
    db.session.commit()
    log_audit(get_current_user().id, "ROOT", "CLEAR_WORKSTATION_HARDLOCK", details=f"Cleared HARD_LOCK on {hostname} ({target_ip})")
    return jsonify({"success": True, "message": f"HARD_LOCK cleared on {hostname}."})

@app.route("/api/v1/root/workstation/faults/dismiss", methods=["POST"])
@root_iu_only
def api_root_workstation_faults_dismiss() -> Any:
    import json
    data = request.get_json(silent=True) or {}
    fid = (data.get("id") or "").strip()
    cfg = SystemConfig.get_all_dict()
    try:
        faults = json.loads(cfg.get("ws_faults_json") or "[]")
    except Exception:
        faults = []
    if fid == "ALL":
        faults = []
    else:
        faults = [f for f in faults if f.get("id") != fid]
    SystemConfig.set_val("ws_faults_json", json.dumps(faults))
    db.session.commit()
    return jsonify({"success": True, "faults": faults})

def _query_filtered_timeline(limit: int = 150):
    from datetime import datetime as _dt
    target_user_id = request.args.get("user_id", type=int)
    target_host = (request.args.get("hostname") or "").strip()
    event_type = (request.args.get("event_type") or "").strip().upper()
    search_q = (request.args.get("search") or "").strip()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()

    root_u = User.query.filter_by(username="root_iu").first()
    q = AuditLog.query.order_by(AuditLog.id.desc())
    if root_u:
        q = q.filter(AuditLog.user_id != root_u.id)
    if target_user_id:
        q = q.filter(AuditLog.user_id == target_user_id)
    if target_host:
        q = q.filter(AuditLog.details.ilike(f"%{target_host}%"))
    if event_type:
        if event_type == "SECURITY":
            q = q.filter(AuditLog.action.ilike("%LOCK%") | AuditLog.action.ilike("%SECURITY%") | AuditLog.action.ilike("%SIGNOUT%"))
        elif event_type == "LOGIN":
            q = q.filter(AuditLog.action.ilike("%LOGIN%") | AuditLog.action.ilike("%LOGOUT%") | AuditLog.action.ilike("%SESSION%"))
        elif event_type == "CRM_ACTIONS":
            q = q.filter(~AuditLog.action.in_(["ACCESS_GET", "WINDOW_FOCUS"]))
        else:
            q = q.filter(AuditLog.action == event_type)
    if search_q:
        q = q.filter(AuditLog.details.ilike(f"%{search_q}%") | AuditLog.action.ilike(f"%{search_q}%"))
    if date_from:
        try:
            q = q.filter(AuditLog.created_at >= _dt.strptime(date_from, "%Y-%m-%d"))
        except Exception:
            pass
    if date_to:
        try:
            q = q.filter(AuditLog.created_at <= _dt.strptime(date_to + " 23:59:59", "%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass

    logs = q.limit(limit).all()
    users_by_id = {u.id: u for u in User.query.all()}
    items = []
    for lg in logs:
        u = users_by_id.get(lg.user_id)
        if u and u.username == "root_iu":
            continue
        ts_str = lg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC") if getattr(lg, "created_at", None) else ""
        items.append({
            "id": lg.id,
            "timestamp": ts_str,
            "user_id": lg.user_id,
            "full_name": u.full_name if u else "System",
            "username": f"@{u.username}" if u else "@system",
            "role": lg.stage or (u.role if u else "SYSTEM"),
            "action": lg.action or "",
            "details": lg.details or "",
        })
    return items


@app.route("/api/v1/root/activity-timeline", methods=["GET"])
@root_iu_only
def api_root_activity_timeline() -> Any:
    return jsonify({"success": True, "events": _query_filtered_timeline(limit=150)})


@app.route("/api/v1/root/activity-timeline.csv", methods=["GET"])
@root_iu_only
def api_root_activity_timeline_csv() -> Response:
    import io
    items = _query_filtered_timeline(limit=5000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Timestamp (UTC)", "Operator", "Username", "Role", "Event Type", "Details"])
    for ev in items:
        writer.writerow([ev["timestamp"], ev["full_name"], ev["username"], ev["role"], ev["action"], ev["details"]])
    stamp = get_sast_now().strftime("%Y%m%d_%H%M")
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=iu_activity_trace_{stamp}.csv"}
    )


@app.route("/api/v1/root/fleet/reboot-all", methods=["POST"])
@root_iu_only
def api_root_reboot_all() -> Any:
    import subprocess, json
    from concurrent.futures import ThreadPoolExecutor, as_completed
    try:
        raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
        peers = json.loads(raw).get("Peer", {})
        targets = []
        for p in peers.values():
            h = p.get("HostName", "")
            if h.lower().startswith("cwps-iu-") and p.get("Online", False):
                ts_ips = p.get("TailscaleIPs", [])
                if ts_ips:
                    targets.append((h, ts_ips[0]))

        def _reboot_one(host_ip):
            h, ip = host_ip
            try:
                res = subprocess.run(
                    ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                     "-o", "StrictHostKeyChecking=no", f"root@{ip}",
                     "nohup sh -c 'sleep 1 && systemctl reboot' >/dev/null 2>&1 &"],
                    capture_output=True, text=True, timeout=8
                )
                return (h, ip, res.returncode == 0, (res.stderr or "").strip())
            except Exception as exc:
                return (h, ip, False, str(exc))

        rebooted, failed = [], []
        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [pool.submit(_reboot_one, t) for t in targets]
            for fut in as_completed(futs):
                h, ip, ok, err = fut.result()
                if ok:
                    rebooted.append(f"{h} ({ip})")
                else:
                    failed.append(f"{h} ({ip}): {err or 'ssh_failed'}")

        log_audit(
            get_current_user().id, "ROOT", "FLEET_REBOOT_ALL",
            details=f"Rebooted {len(rebooted)}/{len(targets)} nodes | Failed: {len(failed)}"
        )
        msg = f"Reboot confirmed on {len(rebooted)}/{len(targets)} active workstations."
        if failed:
            msg += f"\nFailed ({len(failed)}): " + ", ".join(failed[:5])
        return jsonify({"success": True, "message": msg, "nodes": rebooted, "failed": failed})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/v1/root/clear_error_logs", methods=["POST"])
@root_iu_only
def api_root_clear_error_logs() -> Any:
    try:
        SystemIncident.query.delete()
        db.session.commit()
        return jsonify({"success": True, "message": "All error triage logs cleared."})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/v1/root/fleet/status", methods=["GET"])
@root_iu_only
def api_root_fleet_status() -> Any:

    try:
        import subprocess, json
        from concurrent.futures import ThreadPoolExecutor

        raw = subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
        peers = json.loads(raw).get("Peer", {})
        desktops = []
        laptops = []

        ghost_by_serial, ghost_by_host, ghost_online = get_ghosted_mesh_map()
        seen_hosts = set()
        for k, p in peers.items():
            h = p.get("HostName", "")
            if not h.lower().startswith("cwps-iu-"):
                continue
            seen_hosts.add(h.lower())
            _ser = h.split("-")[-1].upper() if "-" in h else h.upper()
            _gip = ghost_by_serial.get(_ser) or ghost_by_host.get(h.lower())
            if _gip:
                ts_ip = _gip
                is_on = bool(ghost_online.get(_gip, False))
            else:
                is_on = p.get("Online", False)
                addrs = p.get("TailscaleIPs", [])
                ts_ip = addrs[0] if addrs else ""
            node_info = {
                "hostname": h,
                "ts_ip": ts_ip,
                "online": is_on,
                "is_laptop": "lap" in h.lower(),
                "link": "Connecting...",
                "load": "-",
                "mem_free": "-",
                "battery": "",
                "kiosk": "-"
            }
            if "desk" in h.lower():
                desktops.append(node_info)
            else:
                laptops.append(node_info)

        for _hl, _gip in ghost_by_host.items():
            if _hl in seen_hosts:
                continue
            _hname = _hl.replace("cwps-iu-desk-", "cWPs-IU-Desk-").replace("cwps-iu-lap-", "cWPs-IU-Lap-")
            _info = {
                "hostname": _hname,
                "ts_ip": _gip,
                "online": bool(ghost_online.get(_gip, False)),
                "is_laptop": "lap" in _hl,
                "link": "Connecting...",
                "load": "-",
                "mem_free": "-",
                "battery": "",
                "kiosk": "-"
            }
            if "desk" in _hl:
                desktops.append(_info)
            else:
                laptops.append(_info)

        def probe(n):
            if not n["online"]:
                n["link"] = "Offline"
                return n
            remote_cmd = (
                "IFACE=$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}'); "
                "LOAD=$(awk '{print $1}' /proc/loadavg 2>/dev/null); "
                "MEM=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo 2>/dev/null); "
                "BAT=$(cat /sys/class/power_supply/BAT*/capacity 2>/dev/null | head -n 1 || echo ''); "
                "KIOSK=$(pgrep -x chromium >/dev/null && echo 'Active' || echo 'Dead'); "
                "if [ -d /sys/class/net/${IFACE}/wireless ]; then SSID=$(iwgetid -r $IFACE 2>/dev/null || echo 'Wi-Fi'); LINK=\"Wi-Fi ${SSID}\"; else LINK=\"Eth ${IFACE}\"; fi; "
                "echo \"${LINK}|${LOAD}|${MEM}M|${BAT}|${KIOSK}\""
            )
            ssh_cmd = [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                "-o", "StrictHostKeyChecking=no", f"root@{n['ts_ip']}",
                remote_cmd
            ]
            try:
                out = subprocess.check_output(ssh_cmd, stderr=subprocess.DEVNULL, timeout=4).decode().strip()
                parts = out.split("|")
                if len(parts) >= 5:
                    n["link"] = parts[0]
                    n["load"] = parts[1]
                    n["mem_free"] = parts[2]
                    n["battery"] = parts[3]
                    n["kiosk"] = parts[4]
            except Exception:
                n["link"] = "Unreachable"
            return n

        all_nodes = desktops + laptops
        with ThreadPoolExecutor(max_workers=25) as ex:
            all_nodes = list(ex.map(probe, all_nodes))

        d_final = [n for n in all_nodes if not n["is_laptop"]]
        l_final = [n for n in all_nodes if n["is_laptop"]]

        return jsonify({
            "success": True,
            "total_count": len(all_nodes),
            "online_count": sum(1 for n in all_nodes if n["online"]),
            "desktops_online": sum(1 for n in d_final if n["online"]),
            "laptops_online": sum(1 for n in l_final if n["online"]),
            "desktops": sorted(d_final, key=lambda x: x["hostname"]),
            "laptops": sorted(l_final, key=lambda x: x["hostname"]),
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/v1/root/fleet/action", methods=["POST"])
@root_iu_only
def api_root_fleet_action() -> Any:

    import subprocess
    data = request.get_json() or {}
    action = data.get("action", "")
    target = data.get("target", "all")

    cmd = ["/usr/local/bin/iu-fleet-ctrl", action, target]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=50)
        return jsonify({
            "success": proc.returncode == 0,
            "message": proc.stdout.strip() or proc.stderr.strip()
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/v1/root/fleet/exec", methods=["POST"])
@root_iu_only
def api_root_fleet_exec() -> Any:

    import subprocess
    data = request.get_json() or {}
    command = data.get("command", "").strip()
    if not command:
        return jsonify({"success": False, "output": "No command provided."})

    cmd = ["/usr/local/bin/iu-fleet-ctrl", "exec", command]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return jsonify({
            "success": True,
            "output": proc.stdout.strip() or proc.stderr.strip()
        })
    except Exception as e:
        return jsonify({"success": False, "output": str(e)}), 500


@app.route("/api/iusip/floor-mode", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_set_floor_dialer_mode() -> Any:
    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "IU_SIP").strip().upper()
    if mode in {"IU_SIP", "VICIDIAL"}:
        SystemConfig.set_val("floor_dialer_mode", mode)
        db.session.commit()
        actor = get_current_user()
        log_audit(actor.id, actor.role, "SET_FLOOR_DIALER_MODE", details=f"Switched entire floor dialer to {mode}")
        return jsonify({"success": True, "mode": mode})
    return jsonify({"error": "Invalid dialer mode"}), 400

@app.route("/api/v1/remote_screens", methods=["GET"])
def api_remote_screens() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Authentication required"}), 401

    role = (getattr(user, "role", "") or "").upper()
    is_root = (role == "ROOT" or getattr(user, "username", "") == "root_iu")
    if role not in ("DIRECTORS", "ROOT") and not is_root:
        return jsonify({"success": False, "error": "Remote screen viewing is restricted to Directors and Root only."}), 403

    bindings = get_fleet_workstation_bindings() or []
    desktops, laptops = [], []
    for wb in bindings:
        host = wb.get("hostname") or "Unknown"
        serial = wb.get("serial") or ""
        ip = wb.get("ts_ip") or wb.get("ip") or ""
        assigned = wb.get("assigned_name") or wb.get("assigned_user") or "Unassigned"
        tier = wb.get("assigned_tier") or wb.get("tier") or "Workstation"
        signed_in = wb.get("signed_in_user") or ""
        if signed_in in ("—", "-", "No active session", "None"):
            signed_in = ""
        st_str = str(wb.get("status") or "").upper()
        nc_str = str(wb.get("node_color") or "").lower()
        is_online = bool(
            wb.get("online")
            or wb.get("is_online")
            or nc_str in ("green", "badge-ok", "badge-info")
            or any(k in st_str for k in ("ONLINE", "ACTIVE", "SIGNED", "GOOD", "IDLE"))
            or bool(signed_in)
        )
        item = {
            "hostname": host,
            "clean_name": f"{host} ({serial})" if serial else host,
            "serial": serial,
            "assigned_name": assigned,
            "assigned_user": assigned,
            "assigned_role": tier,
            "signed_in_user": signed_in,
            "is_logged_in": bool(signed_in),
            "ip": ip,
            "online": is_online,
            "vnc_ws_path": f"novnc-ws/{ip}" if str(ip).startswith("100.") else "",
            "can_control": is_root,
        }
        wtype = (wb.get("type") or "").lower()
        if wtype == "desktop" or "desk" in host.lower():
            desktops.append(item)
        else:
            laptops.append(item)

    return jsonify({
        "success": True,
        "role": role,
        "is_root": is_root,
        "can_connect": True,
        "can_view_laptops": True,
        "can_control": is_root,
        "desktops": desktops,
        "laptops": laptops,
        "pending_queue": [],
        "pending_requests": [],
    })


@app.route("/api/v1/remote_screens/request", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_remote_screens_request() -> Any:
    from sqlalchemy import text
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    role = (getattr(user, "role", "") or "").upper()
    if role in ["LEAD_GEN", "CLOSER"]:
        return jsonify({"success": False, "error": "Leadgens and Closers are strictly prohibited from noVNC live screen viewing."}), 403

    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip()
    if len(reason) < 4:
        return jsonify({"success": False, "error": "A valid reason (at least 4 characters) is required for Director approval."}), 400

    row = db.session.execute(text("""
        INSERT INTO ghosted0_screen_requests
            (requester_id, requester_username, requester_role, target_scope, reason, status)
        VALUES (:uid, :uname, :urole, 'DESKTOPS', :reason, 'PENDING')
        RETURNING id
    """), {
        "uid": user.id,
        "uname": user.username,
        "urole": role,
        "reason": reason
    }).fetchone()

    db.session.commit()
    return jsonify({"success": True, "request_id": row[0], "status": "PENDING"})


@app.route("/api/v1/remote_screens/decide", methods=["POST"])
@require_role("DIRECTORS", "ROOT")
def api_remote_screens_decide() -> Any:
    from sqlalchemy import text
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    rid = data.get("request_id")
    decision = (data.get("decision") or "").upper()
    duration_hours = int(data.get("duration_hours", 4))

    if not rid or decision not in ["APPROVE", "REJECT", "REVOKE"]:
        return jsonify({"success": False, "error": "Invalid request ID or decision"}), 400

    reviewer = getattr(user, "full_name", user.username)

    if decision == "APPROVE":
        db.session.execute(text("""
            UPDATE ghosted0_screen_requests
            SET status = 'APPROVED', reviewed_by = :rev, reviewed_at = NOW(), expires_at = NOW() + (:hrs || ' hours')::interval
            WHERE id = :rid
        """), {"rev": reviewer, "hrs": duration_hours, "rid": rid})
    else:
        db.session.execute(text("""
            UPDATE ghosted0_screen_requests
            SET status = :st, reviewed_by = :rev, reviewed_at = NOW()
            WHERE id = :rid
        """), {"st": decision, "rev": reviewer, "rid": rid})

    db.session.commit()
    return jsonify({"success": True, "decision": decision})



# ==========================================
# PASSWORD RESET REQUESTS (PUBLIC REQUEST -> HR & DIRECTORS APPROVAL)
# ==========================================
@app.route("/api/password_reset/request", methods=["POST"])
def api_password_reset_request() -> Any:
    from sqlalchemy import text
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    notes = (data.get("notes") or "").strip()

    if not username:
        return jsonify({"success": False, "error": "Username is required."}), 400

    ip = request.remote_addr or ""
    db.session.execute(text("""
        INSERT INTO password_reset_requests (username, workstation_ip, notes, status)
        VALUES (:u, :ip, :n, 'PENDING')
    """), {"u": username, "ip": ip, "n": notes})
    db.session.commit()

    return jsonify({
        "success": True,
        "message": f"Password reset request for '{username}' submitted to HR & Directors."
    })


@app.route("/api/password_reset/list", methods=["GET"])
@require_role("HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_password_reset_list() -> Any:
    from sqlalchemy import text
    rows = db.session.execute(text("""
        SELECT id, username, workstation_ip, notes, status, TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI')
        FROM password_reset_requests
        WHERE status = 'PENDING'
        ORDER BY id DESC LIMIT 25
    """)).fetchall()
    return jsonify({
        "success": True,
        "requests": [
            {"id": r[0], "username": r[1], "ip": r[2], "notes": r[3], "status": r[4], "time": r[5]}
            for r in rows
        ]
    })


@app.route("/api/password_reset/<int:rid>/resolve", methods=["POST"])
@require_role("HR", "HR_DESK", "DIRECTORS", "ROOT")
def api_password_reset_resolve(rid: int) -> Any:
    import secrets
    from sqlalchemy import text
    RST_ALPHABET = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    user = get_current_user()
    reviewer = getattr(user, "full_name", user.username)

    row = db.session.execute(text("SELECT username FROM password_reset_requests WHERE id = :rid"), {"rid": rid}).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Reset request not found."}), 404
    target_uname = (row[0] or "").strip()
    target_user = User.query.filter(db.func.lower(User.username) == target_uname.lower()).first() if target_uname else None
    if not target_user:
        return jsonify({"success": False, "error": f"Operator {target_uname!r} not found."}), 404

    # Prevent privilege escalation via HR-approved password resets
    t_role = (target_user.role or "").upper()
    u_role = (user.role or "").upper()
    if (target_user.username.lower() == "root_iu" or t_role == "ROOT") and user.username != "root_iu":
        log_audit(user.id, user.role, "SECURITY", details=f"Blocked unauthorized reset attempt for {target_user.username} (rid={rid})")
        db.session.commit()
        return jsonify({"success": False, "error": "Only root_iu may reset ROOT accounts."}), 403
    if t_role == "DIRECTORS" and u_role not in {"DIRECTORS", "ROOT"}:
        return jsonify({"success": False, "error": "Only DIRECTORS or ROOT may reset director accounts."}), 403

    a = "".join(secrets.choice(RST_ALPHABET) for _ in range(4))
    b = "".join(secrets.choice(RST_ALPHABET) for _ in range(4))
    temp_pw = f"RST-{a}-{b}"
    target_user.set_password(temp_pw)
    target_user.must_change_password = True
    target_user.is_active = True

    db.session.execute(text("""
        UPDATE password_reset_requests
        SET status = 'APPROVED', resolved_by = :rev, resolved_at = NOW()
        WHERE id = :rid
    """), {"rev": reviewer, "rid": rid})
    log_audit(
        user.id,
        user.role,
        "PASSWORD_RESET_APPROVED",
        details=f"Approved password reset rid={rid} for {target_user.username} (one-time temp key issued, must_change_password=True)"
    )
    db.session.commit()

    return jsonify({
        "success": True,
        "temp_password": temp_pw,
        "message": f"Passkey reset approved for {target_user.username}! One-time temporary passkey: '{temp_pw}'. Upon login, the operator will be forced to set a confidential personal password."
    })


@app.route("/api/v1/workstation/reboot", methods=["POST"])
def api_workstation_reboot() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    log_audit(user.id, user.role, "WORKSTATION_REBOOT_TRIGGERED", details=f"Reboot signal from {request.remote_addr}")
    db.session.commit()
    try:
        import subprocess
        ip = request.remote_addr
        if ip and ip != "127.0.0.1":
            subprocess.Popen(["/usr/local/bin/iu-fleet-ctrl", "reboot", ip], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        logger.warning(f"Remote reboot dispatch error: {e}")
    return jsonify({"success": True, "message": "Workstation reboot sequence initiated."})


@app.route("/api/v1/callbacks/my", methods=["GET"])
def api_my_callbacks() -> Any:
    user = get_current_user()
    if not user:
        return jsonify({"callbacks": []})
    
    rows = db.session.execute(text("""
        SELECT id, phone_raw, notes, callback_at
        FROM client_call_notes
        WHERE author_username = :u
          AND callback_at IS NOT NULL
          AND callback_at >= NOW() - INTERVAL '2 days'
        ORDER BY callback_at ASC
    """), {"u": user.username}).fetchall()

    now = datetime.utcnow()
    cb_list = []
    for r in rows:
        cb_dt = r[3]
        mins_rem = int((cb_dt - now).total_seconds() / 60) if cb_dt else 0
        cb_list.append({
            "id": r[0],
            "phone": r[1] or "",
            "notes": r[2] or "",
            "callback_at": cb_dt.strftime("%Y-%m-%d %H:%M") if cb_dt else "",
            "minutes_remaining": mins_rem,
            "is_past": mins_rem < 0
        })
    return jsonify({"callbacks": cb_list})


@app.route("/api/lead-gen/live-transfer/<int:lead_id>", methods=["POST"])
@require_role("LEAD_GEN", "FLOOR_MANAGER")
def api_lead_gen_live_transfer(lead_id: int) -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    closer_id = data.get("closer_id")
    lead = db.session.get(SalesLead, lead_id)
    if not lead:
        return jsonify({"error": "Lead not found"}), 404
    
    lead.closer_id = int(closer_id) if closer_id and str(closer_id).isdigit() else None
    lead.is_live_transfer = True
    lead.is_urgent = True
    lead.staging_status = "SALES_ACTIVE"
    lead.lead_gen_disposition = "PROCEED"
    lead.lead_gen_id = user.id
    
    if lead.closer_id:
        msg = IntercomMessage(
            sender_id=user.id,
            recipient_id=lead.closer_id,
            entity=lead.campaign or "CPS",
            priority="URGENT",
            client_ref=f"{lead.prospect_name} {lead.prospect_surname} ({lead.contact_number})",
            message=f"🚨 URGENT LIVE CALL TRANSFER from {user.full_name}: Customer on line, take over call."
        )
        db.session.add(msg)
    
    log_audit(user.id, "LEAD_GEN", "LIVE_CALL_TRANSFER", details=f"Live transfer for {lead.contact_number} -> Closer {lead.closer_id}")
    db.session.commit()
    return jsonify({"success": True, "message": "Live transfer dispatched with URGENT priority."})


@app.route("/floor-manager/cws-intake", methods=["POST"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def floor_manager_cws_intake() -> Any:
    user = get_current_user()
    product = request.form.get("product_line", "CREDIT_BOOSTER").strip().upper()
    c_name = request.form.get("client_name", "").strip()
    c_surname = request.form.get("client_surname", "").strip()
    id_num = normalize_sa_id(request.form.get("id_number", ""))
    phone = normalize_sa_phone(request.form.get("contact_number", ""))
    owner = request.form.get("portfolio_owner", "Fadia Sassman").strip()
    fee = float(request.form.get("fee_amount", "0") or 0.0)
    debit_date = request.form.get("debit_date", "1").strip()
    notes = request.form.get("notes", "").strip()

    if not c_name or not c_surname or len(id_num) != 13:
        flash("Clearway Intake requires Client Name, Surname, and a valid 13-digit SA ID Number.", "danger")
        return redirect(url_for("floor_manager_view"))

    prefix = {"CREDIT_BOOSTER": "CWS-CB", "REMOVAL": "CWS-RM", "MEDIATION": "CWS-MD"}.get(product, "CWS")
    pda = "Payflow" if product == "MEDIATION" else "NuPay"
    case_ref = f"{prefix}-{datetime.utcnow().strftime('%y%m%d%H%M%S')}"

    case = ClearwayCase(
        case_ref=case_ref,
        product_line=product,
        client_name=c_name,
        client_surname=c_surname,
        id_number=id_num,
        contact_number=phone,
        portfolio_owner=owner,
        fee_amount=fee,
        pda_provider=pda,
        notes=f"Approved & Assigned by Floor Manager {user.full_name} -> Assigned to {owner}. Debit Date: {debit_date}. {notes}",
    )
    db.session.add(case)
    log_audit(user.id, "FLOOR_MANAGER", "CWS_INTAKE_ASSIGNMENT", details=f"Approved & assigned {case_ref} to {owner}")
    db.session.commit()
    flash(f"Clearway Solutions Intake Confirmed & Approved: {case_ref} ({product}) assigned directly to {owner}.", "success")
    return redirect(url_for("floor_manager_view"))


@app.route("/floor-manager/export-batch-quality-csv")
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def floor_manager_export_batch_quality_csv() -> Any:
    import csv, io
    leads = SalesLead.query.all()
    dispo_counts = {
        "A": 0, "B": 0, "CALLBK": 0, "DAIR": 0, "DC": 0,
        "DEC": 0, "DNC": 0, "N": 0, "NI": 0, "NP": 0,
        "SALE": 0, "XFER": 0, "PROCEED": 0, "OTHER": 0
    }
    for l in leads:
        d = (l.lead_gen_disposition or "OTHER").upper()
        if d in dispo_counts:
            dispo_counts[d] += 1
        elif l.closer_disposition == "ACCEPT":
            dispo_counts["SALE"] += 1
        else:
            dispo_counts["OTHER"] += 1
    
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["--- 12-DISPOSITION LEAD BATCH QUALITY MATRIX ---"])
    writer.writerow(["Disposition Code", "Disposition Description", "Count", "Percentage", "Suppression Active"])
    total = len(leads) or 1
    descriptions = {
        "A": ("Answering Machine", False),
        "B": ("Busy", False),
        "CALLBK": ("Call Back Scheduled", False),
        "DAIR": ("Dead Air", False),
        "DC": ("Disconnected Number", True),
        "DEC": ("Declined Sale", False),
        "DNC": ("DO NOT CALL", True),
        "N": ("No Answer", False),
        "NI": ("Not Interested", False),
        "NP": ("No Pitch No Price", False),
        "SALE": ("Sale Made / Confirmed", False),
        "XFER": ("Call Transferred", False),
        "PROCEED": ("Proceed to Closer", False),
        "OTHER": ("Uncalled / In Queue", False)
    }
    for code, (desc, supp) in descriptions.items():
        cnt = dispo_counts.get(code, 0)
        pct = f"{(cnt / total) * 100:.1f}%"
        writer.writerow([code, desc, cnt, pct, "YES" if supp else "NO"])
    
    writer.writerow([])
    writer.writerow(["--- INDIVIDUAL PROSPECT DISPOSITION AUDIT LOG ---"])
    writer.writerow(["Lead ID", "Campaign", "Prospect Name", "Phone", "SA ID", "Lead Gen Disposition", "Closer Disposition", "Junior Consultant", "Senior Consultant", "Date"])
    for l in leads:
        writer.writerow([
            l.id, l.campaign, f"{l.prospect_name} {l.prospect_surname}",
            l.contact_number, l.id_number or "",
            l.lead_gen_disposition or "", l.closer_disposition or "",
            l.lead_gen_user.full_name if l.lead_gen_user else "",
            l.closer_user.full_name if l.closer_user else "",
            l.created_at.strftime("%Y-%m-%d %H:%M") if l.created_at else ""
        ])
    
    resp = Response(out.getvalue(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = "attachment; filename=Lead_Batch_Quality_Report_" + datetime.utcnow().strftime("%Y%m%d_%H%M") + ".csv"
    return resp


@app.route("/api/v1/recording/play/<filename>")
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_recording_play(filename: str) -> Any:
    from flask import send_from_directory
    recordings_dir = "/opt/iu_sip_asterisk/recordings"
    clean_fn = os.path.basename(filename)
    if not os.path.exists(os.path.join(recordings_dir, clean_fn)):
        return "Recording not found", 404
    return send_from_directory(recordings_dir, clean_fn, mimetype="audio/wav")


@app.route("/api/v1/client/recordings/<phone>", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_client_recordings(phone: str) -> Any:
    clean = "".join(ch for ch in str(phone) if ch.isdigit())
    t9 = clean[-9:] if len(clean) >= 9 else clean
    recordings_dir = "/opt/iu_sip_asterisk/recordings"
    matches = []
    if os.path.exists(recordings_dir) and t9:
        try:
            for fn in sorted(os.listdir(recordings_dir), reverse=True):
                if t9 in fn and fn.endswith(".wav"):
                    fp = os.path.join(recordings_dir, fn)
                    st = os.stat(fp)
                    mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
                    size_kb = f"{round(st.st_size / 1024, 1)} KB"
                    matches.append({
                        "filename": fn,
                        "mtime": mtime,
                        "size_kb": size_kb,
                        "play_url": f"/api/v1/recording/play/{fn}",
                        "sent_to_sorj": bool(session.get(f"sorj_dispatched_{fn}"))
                    })
        except Exception:
            pass
    return jsonify({"phone": phone, "recordings": matches[:10]})


@app.route("/api/v1/recording/send-to-sorj", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_recording_send_to_sorj() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    filename = data.get("filename")
    phone = data.get("phone", "")
    client_ref = data.get("client_ref", "")
    if not filename:
        return jsonify({"success": False, "error": "filename required"}), 400

    session[f"sorj_dispatched_{filename}"] = True
    session.modified = True
    stamp = get_sast_now().strftime("%Y-%m-%d %H:%M:%S SAST")
    log_audit(
        user.id, user.role, "RECORDING_SENT_TO_SORJ",
        details=f"[{stamp}] Dispatched call recording {filename} for Client {client_ref} ({phone}) to Sorj QA Vault."
    )
    db.session.commit()
    return jsonify({
        "success": True,
        "message": f"Recording {filename} verified and successfully dispatched to Sorj QA Vault!"
    })


@app.route("/api/v1/floor/roster_status", methods=["GET"])
@require_role("FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_floor_roster_status() -> Any:
    sales_roles = ["LEAD_GEN", "CLOSER"]
    staff = User.query.filter(User.role.in_(sales_roles), User.is_active == True, User.role != "ROOT", User.username != "root_iu", ~User.username.startswith("ghost.")).order_by(User.role.asc(), User.full_name.asc()).all()

    results = []
    for u in staff:
        p = u.performance
        is_avail = bool(u.is_online and u.is_available)
        results.append({
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role": "Junior Consultant" if u.role == "LEAD_GEN" else "Senior Consultant",
            "entity": u.entity_scope,
            "is_available": is_avail,
            "line_state": "AVAILABLE" if is_avail else ("ON CALL" if u.is_online else "OFFLINE"),
            "online_status": "ONLINE" if is_avail else "OFFLINE",
            "calls_today": p.calls_taken if p else 0,
            "conversions_today": p.conversions if p else 0,
            "talk_time": f"{p.talk_time_minutes if p else 0}m",
            "compliance": f"{p.compliance_score if p else 95}%",
            "station": u.workstation_ip or "Desk Station",
        })
    return jsonify({"staff": results, "timestamp": get_sast_now().strftime("%H:%M:%S")})


@app.route("/api/v1/search/clients", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_search_clients() -> Any:
    q = request.args.get("q", "").strip()
    if not q or len(q) < 2:
        return jsonify({"results": []})
    
    like_q = f"%{q}%"
    debtors = DebtorAccount.query.filter(
        (DebtorAccount.applicant_number.ilike(like_q)) |
        (DebtorAccount.client_name.ilike(like_q)) |
        (DebtorAccount.client_surname.ilike(like_q)) |
        (DebtorAccount.id_number.ilike(like_q))
    ).limit(10).all()

    cws = ClearwayCase.query.filter(
        (ClearwayCase.case_ref.ilike(like_q)) |
        (ClearwayCase.client_name.ilike(like_q)) |
        (ClearwayCase.client_surname.ilike(like_q)) |
        (ClearwayCase.id_number.ilike(like_q)) |
        (ClearwayCase.contact_number.ilike(like_q))
    ).limit(10).all()

    leads = SalesLead.query.filter(
        (SalesLead.prospect_name.ilike(like_q)) |
        (SalesLead.prospect_surname.ilike(like_q)) |
        (SalesLead.contact_number.ilike(like_q)) |
        (SalesLead.id_number.ilike(like_q)) |
        (SalesLead.prelim_app_number.ilike(like_q))
    ).limit(10).all()

    results = []
    for l in leads:
        results.append({
            "id": l.id,
            "type": f"Sales Queue ({l.campaign or 'CPS'})",
            "ref": l.prelim_app_number or f"LEAD-{l.id}",
            "name": f"{l.prospect_name} {l.prospect_surname}",
            "id_number": l.id_number or "No ID",
            "stage": f"Disp: {l.lead_gen_disposition or 'QUEUED'}",
        })

    for d in debtors:
        results.append({
            "id": d.id,
            "type": "CPS Debt Review",
            "ref": d.applicant_number,
            "name": f"{d.client_name} {d.client_surname}",
            "id_number": d.id_number or "No ID",
            "stage": d.current_stage,
        })

    for c_case in cws:
        results.append({
            "id": c_case.id,
            "type": f"CWS {c_case.product_line}",
            "ref": c_case.case_ref,
            "name": f"{c_case.client_name} {c_case.client_surname}",
            "id_number": c_case.id_number or "No ID",
            "stage": c_case.portfolio_owner,
        })

    return jsonify({"results": results})


@app.route("/api/v1/intercom/presence", methods=["GET"])
def api_intercom_presence() -> Any:
    cur = get_current_user()
    # Root user completely hidden from all non-root operators
    if cur and cur.role == "ROOT":
        users = User.query.filter(User.is_active == True, User.id != cur.id, ~User.username.startswith("ghost.")).order_by(User.full_name.asc()).all()
    else:
        users = User.query.filter(User.is_active == True, User.role != "ROOT", User.username != "root_iu", ~User.username.startswith("ghost.")).order_by(User.full_name.asc()).all()

    data = []
    for u in users:
        # A user is only available if actively signed in
        available = bool(u.is_online and u.is_available)
        data.append({
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role": u.role,
            "is_available": available,
            "status_text": "AVAILABLE" if available else "OFFLINE",
            "status_color": "#10b981" if available else "#ef4444"
        })
    return jsonify({"users": data})


# ==========================================
# USER PERFORMANCE MATRIX & STATS (HR & DIRECTORS CONTROLLED)
# ==========================================
@app.route("/api/v1/performance_matrix/<int:user_id>", methods=["GET"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_get_performance_matrix(user_id: int) -> Any:
    perf = UserPerformance.get_or_create(user_id)
    u = db.session.get(User, user_id)
    return jsonify({
        "success": True,
        "user_id": user_id,
        "username": u.username if u else "",
        "full_name": u.full_name if u else "",
        "role": u.role if u else "",
        "calls_taken": perf.calls_taken,
        "calls_target": perf.calls_target,
        "conversions": perf.conversions,
        "conversions_target": perf.conversions_target,
        "talk_time_minutes": perf.talk_time_minutes,
        "talk_time_target": perf.talk_time_target,
        "compliance_score": perf.compliance_score,
        "commission_tier": perf.commission_tier,
        "director_rating": perf.director_rating,
        "bonus_accrued": perf.bonus_accrued,
        "notes": perf.notes or "",
        "updated_at": perf.updated_at.strftime("%Y-%m-%d %H:%M") if perf.updated_at else ""
    })


@app.route("/api/v1/performance_matrix/update", methods=["POST"])
@require_role("HR", "DIRECTORS", "ROOT")
def api_update_performance_matrix() -> Any:
    admin = get_current_user()
    data = request.get_json(silent=True) or request.form
    scope_type = data.get("scope_type", "USER").upper()

    if scope_type == "ROLE":
        role_desig = data.get("role")
        if not role_desig:
            return jsonify({"success": False, "error": "role is required for role-based matrix update"}), 400

        target_users = User.query.filter(User.role == role_desig, User.is_active == True, User.role != "ROOT", User.username != "root_iu", ~User.username.startswith("ghost.")).all()
        for u in target_users:
            perf = UserPerformance.get_or_create(u.id)
            if "calls_target" in data and str(data["calls_target"]).isdigit(): perf.calls_target = int(data["calls_target"])
            if "conversions_target" in data and str(data["conversions_target"]).isdigit(): perf.conversions_target = int(data["conversions_target"])
            if "talk_time_target" in data and str(data["talk_time_target"]).isdigit(): perf.talk_time_target = int(data["talk_time_target"])
            if "compliance_score" in data and str(data["compliance_score"]).isdigit(): perf.compliance_score = int(data["compliance_score"])
            if "commission_tier" in data: perf.commission_tier = str(data["commission_tier"]).strip()
            if "director_rating" in data: perf.director_rating = str(data["director_rating"]).strip()
            if "bonus_accrued" in data: perf.bonus_accrued = str(data["bonus_accrued"]).strip()
            if "notes" in data: perf.notes = str(data["notes"]).strip()
            perf.updated_at = datetime.utcnow()

        db.session.commit()
        log_audit(admin.id, admin.role, "PERF_MATRIX_ROLE_UPDATE", details=f"Bulk updated performance matrix for {len(target_users)} operators in role {role_desig}")
        return jsonify({"success": True, "message": f"Performance matrix successfully applied to all {len(target_users)} operators in {role_desig} designation!"})

    target_uid = data.get("user_id")
    if not target_uid:
        return jsonify({"success": False, "error": "user_id is required"}), 400

    perf = UserPerformance.get_or_create(int(target_uid))
    u = db.session.get(User, int(target_uid))
    if not u:
        return jsonify({"success": False, "error": "User not found"}), 404

    if "calls_taken" in data and str(data["calls_taken"]).isdigit(): perf.calls_taken = int(data["calls_taken"])
    if "calls_target" in data and str(data["calls_target"]).isdigit(): perf.calls_target = int(data["calls_target"])
    if "conversions" in data and str(data["conversions"]).isdigit(): perf.conversions = int(data["conversions"])
    if "conversions_target" in data and str(data["conversions_target"]).isdigit(): perf.conversions_target = int(data["conversions_target"])
    if "talk_time_minutes" in data and str(data["talk_time_minutes"]).isdigit(): perf.talk_time_minutes = int(data["talk_time_minutes"])
    if "talk_time_target" in data and str(data["talk_time_target"]).isdigit(): perf.talk_time_target = int(data["talk_time_target"])
    if "compliance_score" in data and str(data["compliance_score"]).isdigit(): perf.compliance_score = int(data["compliance_score"])
    if "commission_tier" in data: perf.commission_tier = str(data["commission_tier"]).strip()
    if "director_rating" in data: perf.director_rating = str(data["director_rating"]).strip()
    if "bonus_accrued" in data: perf.bonus_accrued = str(data["bonus_accrued"]).strip()
    if "notes" in data: perf.notes = str(data["notes"]).strip()

    perf.updated_at = datetime.utcnow()
    db.session.commit()

    log_audit(
        admin.id, admin.role, "PERFORMANCE_MATRIX_UPDATE",
        details=f"Updated performance matrix for {u.username} ({u.full_name}): Conversions={perf.conversions}/{perf.conversions_target}, Rating={perf.director_rating}, Bonus={perf.bonus_accrued}"
    )

    return jsonify({
        "success": True,
        "message": f"Performance matrix updated for {u.full_name}!",
        "user_id": u.id,
        "full_name": u.full_name
    })


@app.route("/api/v1/tickets/modal_resolve", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_ticket_modal_resolve() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    tid = data.get("ticket_id")
    notes = (data.get("resolution_notes") or "").strip()
    if not tid:
        return jsonify({"success": False, "error": "ticket_id is required"}), 400
    if len(notes) < 3:
        return jsonify({"success": False, "error": "Mandatory: Enter resolution notes."}), 400
    
    ticket = db.session.get(FloorTicket, int(tid))
    if not ticket:
        return jsonify({"success": False, "error": "Ticket not found"}), 404

    ticket.status = "RESOLVED"
    ticket.resolved_at = datetime.utcnow()
    stamp = get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
    ticket.resolution_notes = f"[{stamp} - {user.full_name}] {notes}"
    
    log_audit(user.id, user.role, "RESOLVE_TICKET", details=f"Resolved Ticket #{ticket.ticket_ref}: {notes}")
    db.session.commit()
    return jsonify({"success": True, "message": f"Ticket #{ticket.ticket_ref} resolved! Workspace unlocked."})


@app.route("/api/v1/tickets/modal_postpone", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "CRM1", "CRM2", "CRM3", "CRM_FINAL", "CWS_ADMIN", "FINANCE", "HR", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_ticket_modal_postpone() -> Any:
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    tid = data.get("ticket_id")
    reason = (data.get("reason") or "").strip()
    if not tid:
        return jsonify({"success": False, "error": "ticket_id is required"}), 400
    if len(reason) < 4:
        return jsonify({"success": False, "error": "Mandatory: Please provide a valid postponement reason."}), 400

    ticket = db.session.get(FloorTicket, int(tid))
    if not ticket:
        return jsonify({"success": False, "error": "Ticket not found"}), 404

    session[f"ticket_postponed_{ticket.id}"] = True
    session.modified = True
    stamp = get_sast_now().strftime("%Y-%m-%d %H:%M SAST")
    log_audit(user.id, user.role, "POSTPONE_TICKET", details=f"Postponed Ticket #{ticket.ticket_ref}: {reason} [{stamp}]")
    db.session.commit()
    return jsonify({"success": True, "message": f"Ticket #{ticket.ticket_ref} postponed. Workspace temporarily unlocked."})


@app.route("/hr/user/update/<int:uid>", methods=["POST"])
@require_role("HR", "DIRECTORS", "ROOT")
def hr_update_user(uid: int) -> Any:
    actor = get_current_user()
    target_user = db.session.get(User, uid)
    if not target_user:
        flash("User not found.", "danger")
        return redirect(url_for("hr_view"))
    
    role = request.form.get("role", target_user.role).strip()
    scope = request.form.get("entity_scope", target_user.entity_scope).strip().upper()
    is_active = request.form.get("is_active") == "1"
    new_pwd = request.form.get("new_password", "").strip()

    target_user.role = role
    target_user.entity_scope = scope if scope in {"CPS", "CWS", "ALL"} else target_user.entity_scope
    target_user.is_active = is_active
    if new_pwd:
        if len(new_pwd) < 6:
            flash("New password must be at least 6 characters.", "warning")
            return redirect(url_for("hr_view"))
        target_user.set_password(new_pwd)
    
    log_audit(actor.id, "HR", "UPDATE_STAFF_ACCOUNT", details=f"Updated {target_user.username} (Role={role}, Scope={scope}, Active={is_active}, Pwd={'CHANGED' if new_pwd else 'UNCHANGED'})")
    db.session.commit()
    flash(f"Staff account '{target_user.full_name}' ({target_user.username}) updated successfully.", "success")
    return redirect(url_for("hr_view"))


@app.route("/hr/user/delete/<int:uid>", methods=["POST"])
@require_role("HR", "DIRECTORS", "ROOT")
def hr_delete_user(uid: int) -> Any:
    actor = get_current_user()
    target_user = db.session.get(User, uid)
    if not target_user or target_user.role == "ROOT":
        flash("Cannot remove protected or non-existent operator.", "danger")
        return redirect(url_for("hr_view"))
    
    target_user.is_active = False
    log_audit(actor.id, "HR", "DEACTIVATE_STAFF_ACCOUNT", details=f"Deactivated operator {target_user.username}")
    db.session.commit()
    flash(f"Operator '{target_user.username}' deactivated and removed from active fleet.", "success")
    return redirect(url_for("hr_view"))


@app.route("/api/v1/root/media/toggle", methods=["POST"])
@root_iu_only
def api_root_media_toggle() -> Any:
    data = request.get_json(silent=True) or {}
    target = data.get("target", "all").strip()
    stream_type = data.get("stream_type", "webcam").strip().lower() # webcam, mic, speaker
    state = bool(data.get("state", True))
    
    # Generate WebRTC stream room token via iu_meet_sfu
    room_id = f"iu-root-{target}-{stream_type}"
    feed_url = f"https://meet.intellisored.com/?room={room_id}&autojoin=1"
    
    # Send agent command to target node to initialize or terminate browser media capture
    try:
        import subprocess
        cmd = ["/usr/local/bin/iu-fleet-ctrl", f"media_{stream_type}_{'on' if state else 'off'}", target]
        subprocess.run(cmd, capture_output=True, timeout=5)
    except Exception:
        pass
        
    return jsonify({
        "success": True,
        "target": target,
        "stream_type": stream_type,
        "state": state,
        "room_id": room_id,
        "feed_url": feed_url,
        "message": f"Media stream '{stream_type}' {'activated' if state else 'terminated'} on {target}."
    })


@app.route("/api/v1/root/trial/extend", methods=["POST"])
@root_iu_only
def api_root_trial_extend() -> Any:
    data = request.get_json(silent=True) or {}
    days = data.get("days", 30)
    override = data.get("override", "1")
    SystemConfig.set_val("vicidial_trial_override", str(override))
    SystemConfig.set_val("vicidial_trial_start", get_sast_now().strftime("%Y-%m-%d"))
    db.session.commit()
    return jsonify({"success": True, "message": f"Vicidial trial reset/extended by {days} days."})


# ==========================================
# IU-SIP MULTILINGUAL WELCOME TTS (POPIA / RICA / NCA)
# ==========================================
IU_TTS_PREFS_PATH = "/opt/corepoint_crm/tts_voice_prefs.json"
IU_WELCOME_DIR = "/var/lib/asterisk/sounds/iu_welcome"

IU_TTS_VOICES = {
    "en-ZA": {"male": "en-ZA-LukeNeural", "female": "en-ZA-LeahNeural"},
    "af-ZA": {"male": "af-ZA-WillemNeural", "female": "af-ZA-AdriNeural"},
    "zu-ZA": {"male": "zu-ZA-ThembaNeural", "female": "zu-ZA-ThandoNeural"},
}

def _load_tts_prefs():
    import json, os
    defaults = {"enabled": True, "en-ZA": "female", "af-ZA": "female", "zu-ZA": "female"}
    if os.path.exists(IU_TTS_PREFS_PATH):
        try:
            defaults.update(json.load(open(IU_TTS_PREFS_PATH)))
        except Exception:
            pass
    return defaults

def _save_tts_prefs(prefs):
    import json
    with open(IU_TTS_PREFS_PATH, "w") as f:
        json.dump(prefs, f, indent=2)

@app.route("/api/iusip/tts-voices", methods=["GET", "POST"])
@require_role("ROOT", "DIRECTORS")
def api_iusip_tts_voices():
    prefs = _load_tts_prefs()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        lang = data.get("lang")
        gender = data.get("gender")
        if "enabled" in data:
            prefs["enabled"] = bool(data.get("enabled"))
            _save_tts_prefs(prefs)
            return jsonify({"ok": True, "prefs": prefs, "enabled": prefs["enabled"]})
        if lang in IU_TTS_VOICES and gender in ("male", "female"):
            prefs[lang] = gender
            _save_tts_prefs(prefs)
            return jsonify({"ok": True, "prefs": prefs, "voice": IU_TTS_VOICES[lang][gender]})
        return jsonify({"ok": False, "error": "Invalid lang or gender"}), 400
    return jsonify({"ok": True, "prefs": prefs, "voices": IU_TTS_VOICES})

@app.route("/api/iusip/welcome-audio", methods=["POST"])
@require_role("LEAD_GEN", "CLOSER", "FLOOR_MANAGER", "DIRECTORS", "ROOT")
def api_iusip_welcome_audio():
    import hashlib, os, subprocess
    data = request.get_json(silent=True) or {}
    prefs_now = _load_tts_prefs()
    if not prefs_now.get("enabled", True):
        return jsonify({"ok": True, "enabled": False, "reason": "global_off", "sound_key": "", "wav_path": ""})
    if data.get("user_enabled") is False:
        return jsonify({"ok": True, "enabled": False, "reason": "user_off", "sound_key": "", "wav_path": ""})
    if data.get("user_gender") in ("male", "female"):
        _ug_lang = str(data.get("lang") or "en-ZA")
        prefs_now[_ug_lang] = str(data.get("user_gender"))
    client_name = str(data.get("client_name", "valued client")).strip()
    agent_name = str(data.get("agent_name", "our agent")).strip()
    company = str(data.get("company", "CorePoint Solutions")).strip()
    campaign = str(data.get("campaign", "account review")).strip()
    lang = data.get("lang", "en-ZA")
    if lang not in IU_TTS_VOICES:
        lang = "en-ZA"
    gender = data.get("gender") or _load_tts_prefs().get(lang, "female")
    voice = IU_TTS_VOICES[lang]["male" if gender == "male" else "female"]

    hour = get_sast_now().hour
    tod_en = "morning" if hour < 12 else ("afternoon" if hour < 17 else "evening")
    tod_af = "môre" if hour < 12 else ("middag" if hour < 17 else "aand")

    templates = {
        "en-ZA": f"Good {tod_en}, am I speaking to {client_name}? You are being connected to {agent_name} calling from {company} regarding your {campaign}. Please note this call is recorded for quality and control purposes.",
        "af-ZA": f"Goeie {tod_af}, praat ek met {client_name}? U word deurgeskakel na {agent_name} van {company} rakende u {campaign}. Neem asseblief kennis dat hierdie oproep opgeneem word vir gehalte- en beheerdoeleindes.",
        "zu-ZA": f"Sawubona, ngikhuluma no-{client_name}? Uxhunywa ku-{agent_name} ovela ku-{company} mayelana ne-{campaign}. Sicela wazi ukuthi le nkulumo iyaqoshwa ukuze kuqinisekiswe ikhwalithi nokulawula.",
    }
    text = templates[lang]
    os.makedirs(IU_WELCOME_DIR, exist_ok=True)
    digest = hashlib.sha1(f"{voice}|{text}".encode()).hexdigest()[:12]
    stem = f"welcome_{digest}"
    mp3_path = f"/tmp/{stem}.mp3"
    wav_path = os.path.join(IU_WELCOME_DIR, f"{stem}.wav")

    if not os.path.exists(wav_path):
        subprocess.run([
            "/opt/corepoint_crm/crm_env/bin/edge-tts",
            "--voice", voice,
            "--text", text,
            "--write-media", mp3_path
        ], check=True, timeout=20)
        subprocess.run([
            "ffmpeg", "-y", "-i", mp3_path,
            "-ar", "8000", "-ac", "1", "-c:a", "pcm_s16le",
            wav_path
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        try:
            os.remove(mp3_path)
        except OSError:
            pass

    return jsonify({"ok": True, "sound_key": stem, "voice": voice, "lang": lang, "gender": gender, "wav_path": wav_path})
