import os
from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])

stmts = [
    "ALTER TABLE sales_leads ADD COLUMN IF NOT EXISTS campaign VARCHAR(16) DEFAULT 'CPS'",
    "ALTER TABLE sales_leads ADD COLUMN IF NOT EXISTS id_number VARCHAR(13) DEFAULT ''",
    "ALTER TABLE sales_leads ADD COLUMN IF NOT EXISTS gender VARCHAR(16) DEFAULT ''",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS id_number VARCHAR(13) DEFAULT ''",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS welcome_call_done BOOLEAN DEFAULT FALSE",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS welcome_call_by VARCHAR(120) DEFAULT ''",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS welcome_call_at TIMESTAMP",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS actual_dc_fees DOUBLE PRECISION DEFAULT 0.0",
    "ALTER TABLE debtor_accounts ADD COLUMN IF NOT EXISTS urgent_callback BOOLEAN DEFAULT FALSE",
]

with engine.begin() as conn:
    for s in stmts:
        conn.execute(text(s))
        print("[+]", s)

    staff_names = [
        ("Saafiyah Abrahams (CRM1 · Flagging / 17.1 / DOC)", "crm1_capture"),
        ("Intisar (CRM2 · 6-Day COB SLA)", "crm2_triage"),
        ("Aneeqah Johnson (CRM3 · Budget / 17.2 / Proposals)", "crm3_proposals"),
        ("Nazeefah Marney (Admin Manager · Legal / PDA)", "crm_final"),
    ]
    for fname, uname in staff_names:
        conn.execute(text("UPDATE users SET full_name = :f WHERE username = :u"), {"f": fname, "u": uname})

print("[+] PostgreSQL migration complete.")
