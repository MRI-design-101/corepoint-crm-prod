import os
import sqlite3
from datetime import datetime

DB_PATH = "/opt/corepoint_crm/instance/corepoint.db"
if not os.path.exists(DB_PATH):
    for root, _, files in os.walk("/opt/corepoint_crm"):
        for f in files:
            if f.endswith(".db"):
                DB_PATH = os.path.join(root, f)
                break

print(f"[*] Migrating SQLite DB: {DB_PATH}")
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

def add_col_if_missing(table: str, col: str, col_def: str):
    cols = [r[1] for r in cur.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")
        print(f"  [+] Added {table}.{col}")

# 1. Upgrade sales_leads for Dual-Campaign (CPS vs CWS) & SA ID
add_col_if_missing("sales_leads", "campaign", "VARCHAR(16) DEFAULT 'CPS'")
add_col_if_missing("sales_leads", "id_number", "VARCHAR(13) DEFAULT ''")
add_col_if_missing("sales_leads", "gender", "VARCHAR(16) DEFAULT ''")

# 2. Upgrade debtor_accounts for 13-digit SA ID, Welcome Call Gate, Actual DC Fees, Urgent Callback
add_col_if_missing("debtor_accounts", "id_number", "VARCHAR(13) DEFAULT ''")
add_col_if_missing("debtor_accounts", "welcome_call_done", "BOOLEAN DEFAULT 0")
add_col_if_missing("debtor_accounts", "welcome_call_by", "VARCHAR(120) DEFAULT ''")
add_col_if_missing("debtor_accounts", "welcome_call_at", "DATETIME")
add_col_if_missing("debtor_accounts", "actual_dc_fees", "FLOAT DEFAULT 0.0")
add_col_if_missing("debtor_accounts", "urgent_callback", "BOOLEAN DEFAULT 0")

# 3. Create Clearway Solutions (CWS) Multi-Pipeline Table (Credit Booster, Removal, Mediation)
cur.executescript("""
CREATE TABLE IF NOT EXISTS clearway_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_ref VARCHAR(64) UNIQUE NOT NULL,
    product_line VARCHAR(32) NOT NULL, -- CREDIT_BOOSTER, REMOVAL, MEDIATION
    client_name VARCHAR(120) NOT NULL,
    client_surname VARCHAR(120) NOT NULL,
    id_number VARCHAR(13) NOT NULL,
    contact_number VARCHAR(32) DEFAULT '',
    portfolio_owner VARCHAR(64) DEFAULT 'Fadia', -- Fadia, Tarryn, Leethan, Nazeefah
    pda_provider VARCHAR(32) DEFAULT 'NuPay', -- NuPay (Booster), Payflow (Mediation), Direct (Removal)
    fee_amount FLOAT DEFAULT 0.0,
    payment_cleared BOOLEAN DEFAULT 0,
    courtesy_call_done BOOLEAN DEFAULT 0,
    poa_welcome_pack VARCHAR(32) DEFAULT 'PENDING',
    dhs_transfer_status VARCHAR(32) DEFAULT 'PENDING',
    cob_6day_status VARCHAR(32) DEFAULT 'PENDING',
    cob_due_date DATE,
    proposal_10day_status VARCHAR(32) DEFAULT 'PENDING',
    proposal_due_date DATE,
    acceptances_status VARCHAR(32) DEFAULT 'PENDING',
    legal_status VARCHAR(32) DEFAULT 'NONE',
    current_status VARCHAR(32) DEFAULT 'ACTIVE',
    notes TEXT DEFAULT '',
    created_at DATETIME,
    updated_at DATETIME
);

CREATE TABLE IF NOT EXISTS floor_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_ref VARCHAR(32) UNIQUE NOT NULL,
    entity VARCHAR(16) DEFAULT 'CPS',
    client_ref VARCHAR(64) DEFAULT '',
    subject VARCHAR(160) NOT NULL,
    description TEXT NOT NULL,
    priority VARCHAR(16) DEFAULT 'NORMAL',
    status VARCHAR(24) DEFAULT 'OPEN',
    raised_by VARCHAR(120) NOT NULL,
    assigned_to VARCHAR(120) DEFAULT 'Nazeefah Marney',
    resolution_notes TEXT DEFAULT '',
    created_at DATETIME,
    resolved_at DATETIME
);

CREATE TABLE IF NOT EXISTS hr_employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    full_name VARCHAR(120) NOT NULL,
    id_number VARCHAR(13) DEFAULT '',
    entity VARCHAR(16) DEFAULT 'CPS',
    department VARCHAR(64) DEFAULT 'Sales Floor',
    job_title VARCHAR(80) DEFAULT 'Sales Agent',
    basic_salary FLOAT DEFAULT 0.0,
    bank_name VARCHAR(64) DEFAULT '',
    account_number VARCHAR(32) DEFAULT '',
    branch_code VARCHAR(16) DEFAULT '',
    tax_number VARCHAR(32) DEFAULT '',
    contract_status VARCHAR(32) DEFAULT 'SIGNED',
    contract_file VARCHAR(255) DEFAULT '',
    id_copy_file VARCHAR(255) DEFAULT '',
    warnings_count INTEGER DEFAULT 0,
    leave_days_taken INTEGER DEFAULT 0,
    hr_notes TEXT DEFAULT '',
    active BOOLEAN DEFAULT 1,
    created_at DATETIME
);

CREATE TABLE IF NOT EXISTS payroll_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_label VARCHAR(32) NOT NULL,
    employee_id INTEGER NOT NULL,
    employee_name VARCHAR(120) NOT NULL,
    entity VARCHAR(16) DEFAULT 'CPS',
    basic_pay FLOAT DEFAULT 0.0,
    commission_earned FLOAT DEFAULT 0.0,
    attendance_bonus FLOAT DEFAULT 0.0,
    deductions FLOAT DEFAULT 0.0,
    uif_paye FLOAT DEFAULT 0.0,
    net_pay FLOAT DEFAULT 0.0,
    status VARCHAR(24) DEFAULT 'DRAFT',
    created_at DATETIME
);
""")

# 4. Seed SystemConfig keys for One Mobile Airtime Monitor & Dual-Entity Branding
configs = [
    ("airtime_url", "https://jupiter.dialer.co.za/mbilling/"),
    ("airtime_balance", "85.00"),
    ("airtime_threshold", "100.00"),
    ("cps_reg", "2026/412728/07"),
    ("cws_reg", "2026/474108/07"),
    ("ncrdc_reg", "NCRDC 4355"),
]
for k, v in configs:
    cur.execute("INSERT OR IGNORE INTO system_config (key, value, updated_at) VALUES (?, ?, ?)", (k, v, datetime.utcnow()))

# 5. Update Admin Staff Display Names to Nazeefah's Roster (preserving exact login usernames/passwords)
staff_names = [
    ("Saafiyah Abrahams (CRM1 · Flagging / 17.1 / DOC)", "crm1_capture"),
    ("Intisar (CRM2 · 6-Day COB SLA)", "crm2_triage"),
    ("Aneeqah Johnson (CRM3 · Budget / 17.2 / Proposals)", "crm3_proposals"),
    ("Nazeefah Marney (Admin Manager · Legal / PDA)", "crm_final"),
]
for fname, uname in staff_names:
    cur.execute("UPDATE users SET full_name = ? WHERE username = ?", (fname, uname))

# Seed initial Clearway Solutions portfolio cases (Fadia, Tarryn, Leethan) if empty
if cur.execute("SELECT COUNT(*) FROM clearway_cases").fetchone()[0] == 0:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    cws_seed = [
        ("CWS-CB-1001", "CREDIT_BOOSTER", "Lerato", "Ndlovu", "9204150284083", "0734419920", "Fadia", "NuPay", 1850.0, 1, 1, "SENT", "N/A", "N/A", None, "N/A", None, "N/A", "NONE", "ACTIVE", "NuPay mandate active; POA & Welcome Pack dispatched.", now, now),
        ("CWS-RM-1002", "REMOVAL", "Brandon", "Petersen", "8711085192081", "0827741033", "Tarryn", "Direct", 4500.0, 1, 1, "COMPLETED", "DHS_REQUESTED", "N/A", None, "N/A", None, "N/A", "MAGISTRATE_PREP", "ACTIVE", "Full payment cleared; courtesy call logged; DHS transfer initiated.", now, now),
        ("CWS-MD-1003", "MEDIATION", "Nomsa", "Khumalo", "8906220841089", "0619928411", "Leethan", "Payflow", 3200.0, 1, 1, "COMPLETED", "N/A", "IN_PROGRESS", "2026-12-09", "DRAFTING", "2026-12-15", "PENDING", "NONE", "ACTIVE", "Payflow debit loaded; 6-day COB requests sent to ABSA & FNB.", now, now),
    ]
    cur.executemany("""
        INSERT INTO clearway_cases (
            case_ref, product_line, client_name, client_surname, id_number, contact_number,
            portfolio_owner, pda_provider, fee_amount, payment_cleared, courtesy_call_done,
            poa_welcome_pack, dhs_transfer_status, cob_6day_status, cob_due_date,
            proposal_10day_status, proposal_due_date, acceptances_status, legal_status,
            current_status, notes, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, cws_seed)

# Seed HR Employees from active staff roster if empty
if cur.execute("SELECT COUNT(*) FROM hr_employees").fetchone()[0] == 0:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    hr_seed = [
        (None, "Nazeefah Marney", "8801010000081", "CPS/CWS", "Admin & Legal", "Operations & Admin Manager", 16500.0, "FNB", "62000000001", "250655", "9001001001", "SIGNED", 0, 0, "Full oversight across CPS Debt Review & CWS Removal/Mediation.", 1, now),
        (None, "Saafiyah Abrahams", "9405120000082", "CPS", "Admin Operations", "CRM 1 Specialist", 11500.0, "Capitec", "1400000002", "470010", "9001001002", "SIGNED", 0, 0, "Handles Welcome Calls, DHS Flagging & Form 17.1.", 1, now),
        (None, "Intisar", "9608200000083", "CPS", "Admin Operations", "CRM 2 COB Specialist", 11000.0, "ABSA", "4090000003", "632005", "9001001003", "SIGNED", 0, 0, "6-Business-Day COB SLA enforcement.", 1, now),
        (None, "Aneeqah Johnson", "9503140000084", "CPS", "Admin Operations", "CRM 3 Proposals Specialist", 12000.0, "Standard Bank", "0700000004", "051001", "9001001004", "SIGNED", 0, 0, "Budgets, Form 17.2 & Creditor Proposals.", 1, now),
        (None, "Fadia", "9107190000085", "CWS", "Clearway Operations", "Credit Booster Portfolio Lead", 12500.0, "FNB", "62000000005", "250655", "9001001005", "SIGNED", 0, 0, "NuPay PDA & Credit Booster portfolio.", 1, now),
        (None, "Tarryn", "9309250000086", "CWS", "Clearway Operations", "Removal Portfolio Lead", 12500.0, "Capitec", "1400000006", "470010", "9001001006", "SIGNED", 0, 0, "Debt Review Removal & DHS Transfers.", 1, now),
        (None, "Leethan", "9211300000087", "CWS", "Clearway Operations", "Mediation Portfolio Lead", 12500.0, "Nedbank", "1100000007", "198765", "9001001007", "SIGNED", 0, 0, "Payflow PDA & Creditor Mediation.", 1, now),
    ]
    cur.executemany("""
        INSERT INTO hr_employees (
            user_id, full_name, id_number, entity, department, job_title, basic_salary,
            bank_name, account_number, branch_code, tax_number, contract_status,
            warnings_count, leave_days_taken, hr_notes, active, created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, hr_seed)

conn.commit()
conn.close()
print("[+] Database migration and seed complete.")
