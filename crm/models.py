from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class SystemConfig(db.Model):
    __tablename__ = "system_config"
    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False, default="")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @staticmethod
    def get_all_dict() -> dict[str, str]:
        return {r.key: r.value for r in SystemConfig.query.all()}

    @staticmethod
    def set_val(key: str, value: str) -> None:
        row = db.session.get(SystemConfig, key)
        if row:
            row.value = value
        else:
            db.session.add(SystemConfig(key=key, value=value))


class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    # Roles: ROOT, DIRECTORS, FLOOR_MANAGER, LEAD_GEN, CLOSER, CRM1, CRM2, CRM3, CRM_FINAL, CWS_ADMIN, FINANCE, HR
    role = db.Column(db.String(32), nullable=False, default="LEAD_GEN")
    # Entity Isolation: CPS, CWS, ALL
    entity_scope = db.Column(db.String(16), nullable=False, default="CPS")
    is_available = db.Column(db.Boolean, default=True)
    is_active = db.Column(db.Boolean, default=True)
    must_change_password = db.Column(db.Boolean, default=False)
    last_login = db.Column(db.DateTime, nullable=True)
    last_seen = db.Column(db.DateTime, nullable=True)
    active_seconds_today = db.Column(db.Integer, default=0)
    last_active_date = db.Column(db.Date, nullable=True)
    workstation_ip = db.Column(db.String(64), nullable=True)

    @property
    def is_online(self) -> bool:
        if not self.last_seen:
            return False
        return (datetime.utcnow() - self.last_seen).total_seconds() < 300

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def record_heartbeat(self, ip_addr: str | None = None) -> None:
        now = datetime.utcnow()
        today = now.date()
        if self.last_active_date != today:
            self.active_seconds_today = 0
            self.last_active_date = today
        if self.last_seen:
            delta = (now - self.last_seen).total_seconds()
            if 0 < delta <= 300:
                self.active_seconds_today += int(delta)
        self.last_seen = now
        if ip_addr:
            self.workstation_ip = ip_addr

    @property
    def online_status(self) -> str:
        if not self.last_seen:
            return "OFFLINE"
        diff = (datetime.utcnow() - self.last_seen).total_seconds()
        if diff <= 180:
            return "ONLINE"
        if diff <= 900:
            return "IDLE"
        return "OFFLINE"


class SalesLead(db.Model):
    __tablename__ = "sales_leads"
    id = db.Column(db.Integer, primary_key=True)
    campaign = db.Column(db.String(16), default="CPS", index=True)
    prospect_name = db.Column(db.String(120), nullable=False)
    prospect_surname = db.Column(db.String(120), nullable=False)
    id_number = db.Column(db.String(13), default="")
    gender = db.Column(db.String(16), default="")
    contact_number = db.Column(db.String(32), default="")
    lead_gen_disposition = db.Column(db.String(32), default="PROCEED")
    closer_disposition = db.Column(db.String(32), default="PENDING", index=True)
    prelim_app_number = db.Column(db.String(64), default="")
    staging_status = db.Column(db.String(32), default="SALES_ACTIVE", index=True)

    lead_gen_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    closer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    locked_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    locked_at = db.Column(db.DateTime, nullable=True)
    promoted_account_id = db.Column(db.Integer, db.ForeignKey("debtor_accounts.id"), nullable=True)

    is_urgent = db.Column(db.Boolean, default=False)
    is_live_transfer = db.Column(db.Boolean, default=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    lead_gen_user = db.relationship("User", foreign_keys=[lead_gen_id])
    closer_user = db.relationship("User", foreign_keys=[closer_id])
    locked_by_user = db.relationship("User", foreign_keys=[locked_by_id])


class DebtorAccount(db.Model):
    __tablename__ = "debtor_accounts"
    id = db.Column(db.Integer, primary_key=True)
    row_version = db.Column(db.Integer, nullable=False, default=1)
    applicant_number = db.Column(db.String(64), unique=True, nullable=False, index=True)
    client_name = db.Column(db.String(120), nullable=False)
    client_surname = db.Column(db.String(120), nullable=False)
    id_number = db.Column(db.String(13), default="", index=True)
    sale_date = db.Column(db.Date, nullable=False)
    flagging_date = db.Column(db.Date, nullable=True)

    welcome_call_done = db.Column(db.Boolean, default=False)
    welcome_call_by = db.Column(db.String(120), default="")
    welcome_call_at = db.Column(db.DateTime, nullable=True)
    urgent_callback = db.Column(db.Boolean, default=False)

    current_stage = db.Column(db.String(32), nullable=False, default="CRM2", index=True)
    stage_entered_at = db.Column(db.DateTime, default=datetime.utcnow)

    lead_disposition = db.Column(db.String(32), default="PROCEED")
    lead_gen_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    captured_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    assigned_closer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    locked_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    locked_at = db.Column(db.DateTime, nullable=True)

    status_171 = db.Column(db.String(32), default="PENDING")
    date_171_completed = db.Column(db.DateTime, nullable=True)
    status_doc = db.Column(db.String(32), default="PENDING")
    status_cob = db.Column(db.String(32), default="PENDING")
    date_cob_completed = db.Column(db.DateTime, nullable=True)
    cob_sla_expiry = db.Column(db.DateTime, nullable=True)

    status_172 = db.Column(db.String(32), default="OUTSTANDING")
    status_dhs = db.Column(db.String(32), default="PENDING")
    status_prov_proposal = db.Column(db.String(32), default="PENDING")
    status_acceptances = db.Column(db.String(32), default="PENDING")

    status_final_proposal = db.Column(db.String(32), default="PENDING")
    status_legal = db.Column(db.String(32), default="PENDING")
    case_number = db.Column(db.String(64), default="")
    court_date = db.Column(db.Date, nullable=True)
    status_pda = db.Column(db.String(16), default="NO")

    dc_amount = db.Column(db.Float, default=0.0)
    actual_dc_fees = db.Column(db.Float, default=0.0)
    payment_cycle = db.Column(db.String(32), default="EARLY_MONTH")
    debit_date = db.Column(db.Integer, default=25)
    payment_status = db.Column(db.String(32), default="PENDING")
    payments_cleared_count = db.Column(db.Integer, default=0)
    commission_paid_out = db.Column(db.Boolean, default=False)
    am_notes = db.Column(db.Text, default="")

    last_modified_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    lead_gen_by = db.relationship("User", foreign_keys=[lead_gen_by_id])
    captured_by = db.relationship("User", foreign_keys=[captured_by_id])
    assigned_closer = db.relationship("User", foreign_keys=[assigned_closer_id])
    last_modified_by = db.relationship("User", foreign_keys=[last_modified_by_id])


class ClearwayCase(db.Model):
    __tablename__ = "clearway_cases"
    id = db.Column(db.Integer, primary_key=True)
    case_ref = db.Column(db.String(64), unique=True, nullable=False, index=True)
    product_line = db.Column(db.String(32), nullable=False, index=True)  # CREDIT_BOOSTER, REMOVAL, MEDIATION
    client_name = db.Column(db.String(120), nullable=False)
    client_surname = db.Column(db.String(120), nullable=False)
    id_number = db.Column(db.String(13), nullable=False)
    contact_number = db.Column(db.String(32), default="")
    portfolio_owner = db.Column(db.String(64), default="Fadia Sassman")
    pda_provider = db.Column(db.String(32), default="NuPay")
    debit_date = db.Column(db.Integer, default=25)
    fee_amount = db.Column(db.Float, default=0.0)
    debicheck_accepted = db.Column(db.Boolean, default=False)
    payment_cleared = db.Column(db.Boolean, default=False)
    courtesy_call_done = db.Column(db.Boolean, default=False)
    welcome_sms_sent = db.Column(db.Boolean, default=False)
    welcome_letter_sent = db.Column(db.Boolean, default=False)
    sms_confirmed = db.Column(db.Boolean, default=False)
    poa_welcome_pack = db.Column(db.String(32), default="PENDING")
    dhs_transfer_status = db.Column(db.String(32), default="PENDING")
    cob_6day_status = db.Column(db.String(32), default="PENDING")
    cob_due_date = db.Column(db.Date, nullable=True)
    proposal_10day_status = db.Column(db.String(32), default="PENDING")
    proposal_due_date = db.Column(db.Date, nullable=True)
    acceptances_status = db.Column(db.String(32), default="PENDING")
    legal_status = db.Column(db.String(32), default="NONE")
    case_number = db.Column(db.String(64), default="")
    court_date = db.Column(db.Date, nullable=True)
    current_status = db.Column(db.String(32), default="ACTIVE")
    notes = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FloorTicket(db.Model):
    __tablename__ = "floor_tickets"
    id = db.Column(db.Integer, primary_key=True)
    ticket_ref = db.Column(db.String(32), unique=True, nullable=False)
    entity = db.Column(db.String(16), default="CPS")
    client_ref = db.Column(db.String(64), default="")
    subject = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=False)
    priority = db.Column(db.String(16), default="NORMAL")
    status = db.Column(db.String(24), default="OPEN")
    raised_by = db.Column(db.String(120), nullable=False)
    assigned_to = db.Column(db.String(120), default="Nazeefah Marney")
    due_date = db.Column(db.Date, nullable=True)
    resolution_notes = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)


class IntercomMessage(db.Model):
    __tablename__ = "intercom_messages"
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    recipient_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    recipient_role = db.Column(db.String(32), default="")
    entity = db.Column(db.String(16), default="CPS")
    priority = db.Column(db.String(16), default="GENERAL")  # GENERAL, MEDIUM, URGENT
    client_ref = db.Column(db.String(64), default="")
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    read_at = db.Column(db.DateTime, nullable=True)

    sender = db.relationship("User", foreign_keys=[sender_id])
    recipient = db.relationship("User", foreign_keys=[recipient_id])


class HrEmployee(db.Model):
    __tablename__ = "hr_employees"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    full_name = db.Column(db.String(120), nullable=False)
    id_number = db.Column(db.String(13), default="")
    entity = db.Column(db.String(16), default="CPS")
    department = db.Column(db.String(64), default="Sales Floor")
    job_title = db.Column(db.String(80), default="Sales Agent")
    basic_salary = db.Column(db.Float, default=0.0)
    bank_name = db.Column(db.String(64), default="")
    account_number = db.Column(db.String(32), default="")
    branch_code = db.Column(db.String(16), default="")
    tax_number = db.Column(db.String(32), default="")
    contract_status = db.Column(db.String(32), default="SIGNED")
    contract_file = db.Column(db.String(255), default="")
    id_copy_file = db.Column(db.String(255), default="")
    warnings_count = db.Column(db.Integer, default=0)
    leave_days_taken = db.Column(db.Integer, default=0)
    hr_notes = db.Column(db.Text, default="")
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class PayrollRun(db.Model):
    __tablename__ = "payroll_runs"
    id = db.Column(db.Integer, primary_key=True)
    period_label = db.Column(db.String(32), nullable=False)
    employee_id = db.Column(db.Integer, db.ForeignKey("hr_employees.id"), nullable=False)
    employee_name = db.Column(db.String(120), nullable=False)
    entity = db.Column(db.String(16), default="CPS")
    basic_pay = db.Column(db.Float, default=0.0)
    commission_earned = db.Column(db.Float, default=0.0)
    attendance_bonus = db.Column(db.Float, default=0.0)
    deductions = db.Column(db.Float, default=0.0)
    uif_paye = db.Column(db.Float, default=0.0)
    net_pay = db.Column(db.Float, default=0.0)
    status = db.Column(db.String(24), default="DRAFT")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    account_id = db.Column(db.Integer, db.ForeignKey("debtor_accounts.id"), nullable=True)
    stage = db.Column(db.String(32), nullable=False)
    action = db.Column(db.String(120), nullable=False)
    is_net_milestone = db.Column(db.Boolean, default=False)
    details = db.Column(db.Text, default="")
    turnaround_minutes = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    user = db.relationship("User")
    account = db.relationship("DebtorAccount")


class HardwareTelemetry(db.Model):
    __tablename__ = "hardware_telemetry"
    id = db.Column(db.Integer, primary_key=True)
    endpoint_ip = db.Column(db.String(64), nullable=False, index=True)
    hostname = db.Column(db.String(120), default="workstation")
    active_user = db.Column(db.String(64), default="operator")
    cpu_load_percent = db.Column(db.Float, default=0.0)
    ram_usage_percent = db.Column(db.Float, default=0.0)
    disk_usage_percent = db.Column(db.Float, default=0.0)
    nic_speed_mbps = db.Column(db.Integer, default=1000)
    gateway_ping_ms = db.Column(db.Float, default=0.0)
    recorded_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class SystemIncident(db.Model):
    __tablename__ = "system_incidents"
    id = db.Column(db.Integer, primary_key=True)
    error_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    route = db.Column(db.String(120), default="")
    sanitized_trace = db.Column(db.Text, nullable=False)
    ai_diagnosis = db.Column(db.Text, default="Analyzing...")
    occurrence_count = db.Column(db.Integer, default=1)
    last_seen = db.Column(db.DateTime, default=datetime.utcnow)


def seed_defaults() -> None:
    defaults = {
        "motivation_message": "Own every call, verify every Finwise App ID, hit every 6-day COB window, and close strong.",
        "vicidial_url": "https://corepointsolutions.dialer.co.za/vicidial/welcome.php",
        "vicidial_trial_start": "2026-12-08",
        "vicidial_trial_override": "0",
        "airtime_url": "https://jupiter.dialer.co.za/mbilling/",
        "airtime_balance": "85.00",
        "airtime_threshold": "100.00",
        "finwise_url": "https://www.finwise.biz/FinwiseV2/Account/Login?ReturnUrl=%2FFinwiseV2%2FGeneral%2F",
        "idocs_url": "https://i-docs.co.za/login.xhtml",
        "pbverify_url": "https://secure.pbverify.com/",
        "nupay_url": "https://merchant.nupay.co.za/login",
        "payflo_url": "https://dc.pay-flo.co.za/login",
        "sms_portal_url": "https://portal.smsportal.com/",
        "dhs_url": "https://dhs.hyphen.co.za/",
        "datanamix_url": "https://datanamix.co.za/",
        "outlook_url": "https://outlook.office.com/",
        "whatsapp_url": "https://web.whatsapp.com",
        "system_locked": "0",
        "lock_reason": "Environment suspended pending clearance of scheduled milestone tranche (MSA Section 8.1).",
    }
    for k, v in defaults.items():
        if not db.session.get(SystemConfig, k):
            db.session.add(SystemConfig(key=k, value=v))
    db.session.commit()


class SuppressedNumber(db.Model):
    __tablename__ = "suppressed_numbers"
    id = db.Column(db.Integer, primary_key=True)
    phone_number = db.Column(db.String(32), unique=True, index=True, nullable=False)
    phone_tail9 = db.Column(db.String(12), index=True, nullable=True)
    reason = db.Column(db.String(32), nullable=False)
    added_by_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @staticmethod
    def is_suppressed(phone: str) -> bool:
        if not phone:
            return False
        clean = "".join(ch for ch in str(phone) if ch.isdigit())
        if not clean:
            return False
        tail9 = clean[-9:] if len(clean) >= 9 else clean
        return SuppressedNumber.query.filter(
            (SuppressedNumber.phone_number == clean) | (SuppressedNumber.phone_tail9 == tail9)
        ).first() is not None

    @staticmethod
    def add_suppression(phone: str, reason: str, user_id: int | None = None) -> None:
        if not phone:
            return
        clean = "".join(ch for ch in str(phone) if ch.isdigit())
        if not clean:
            return
        tail9 = clean[-9:] if len(clean) >= 9 else clean
        existing = SuppressedNumber.query.filter(
            (SuppressedNumber.phone_number == clean) | (SuppressedNumber.phone_tail9 == tail9)
        ).first()
        if not existing:
            db.session.add(SuppressedNumber(
                phone_number=clean,
                phone_tail9=tail9,
                reason=reason,
                added_by_id=user_id
            ))
            db.session.commit()


class UserPerformance(db.Model):
    __tablename__ = "user_performance"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False, index=True)
    calls_taken = db.Column(db.Integer, default=42)
    calls_target = db.Column(db.Integer, default=80)
    conversions = db.Column(db.Integer, default=8)
    conversions_target = db.Column(db.Integer, default=15)
    talk_time_minutes = db.Column(db.Integer, default=145)
    talk_time_target = db.Column(db.Integer, default=180)
    compliance_score = db.Column(db.Integer, default=96)
    commission_tier = db.Column(db.String(64), default="Tier 2 - Senior Executive")
    director_rating = db.Column(db.String(64), default="⭐ 5/5 Stellar")
    bonus_accrued = db.Column(db.String(32), default="R 3,500.00")
    notes = db.Column(db.String(255), default="High conversion velocity. Exceptional client engagement.")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship("User", backref=db.backref("performance", uselist=False))

    @staticmethod
    def get_or_create(user_id: int) -> "UserPerformance":
        perf = UserPerformance.query.filter_by(user_id=user_id).first()
        if not perf:
            perf = UserPerformance(user_id=user_id)
            db.session.add(perf)
            db.session.commit()
        return perf

