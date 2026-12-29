#!/usr/bin/env python3
import argparse
import csv
import hashlib
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/opt/corepoint_crm")
import iu_ev_scorer as ev

DB_PATH = Path("/opt/corepoint_crm/instance/corepoint_system_b.db")
STAGING = Path("/opt/corepoint_crm/import_staging")
BACKUP_DIR = Path("/var/backups/corepoint_savepoints")

SALES_FILES = [
    ("JULY", "SALES SHEET   - SALES SHEET JULY .csv"),
    ("AUGUST", "SALES SHEET   - SALES SHEET AUGUST .csv"),
    ("SEPTEMBER", "SALES SHEET   - SALES SHEET SEPTEMBER.csv"),
    ("OCTOBER", "SALES SHEET   - SALES SHEET OCTOBER .csv"),
    ("NOVEMBER", "SALES SHEET   - SALES SHEET NOVEMBER .csv"),
    ("DECEMBER", "SALES SHEET   - SALE SHEET DECEMBER .csv"),
    ("EASI_DEBIT", "SALES SHEET   - EASI DEBIT SALES .csv"),
]


def clean_digits(val: str) -> str:
    return re.sub(r"\D", "", (val or "").strip())


def clean_phone(val: str) -> str:
    d = clean_digits(val)
    if len(d) == 9 and d[0] in "678":
        return "0" + d
    return d


def luhn_sa_id(id13: str) -> bool:
    if not re.fullmatch(r"\d{13}", id13):
        return False
    digits = [int(c) for c in id13]
    odd_sum = sum(digits[0:12:2])
    even_doubled = str(int("".join(str(d) for d in digits[1:12:2])) * 2)
    total = odd_sum + sum(int(c) for c in even_doubled)
    return ((10 - (total % 10)) % 10) == digits[12]


def recover_sa_id(raw_id: str) -> tuple[str, str]:
    d = clean_digits(raw_id)
    if not d:
        return "", "MISSING"
    if len(d) == 13:
        return d, "OK" if luhn_sa_id(d) else "NEEDS_VERIFY"
    if len(d) in (11, 12):
        padded = d.zfill(13)
        if luhn_sa_id(padded):
            return padded, "RECOVERED_ZERO"
    return d, "NEEDS_VERIFY"


def parse_amount(val: str) -> float:
    m = re.search(r"(\d[\d\s,\.]*)", (val or "").replace(" ", ""))
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return 0.0


def classify_product(prod: str) -> str:
    p = (prod or "").upper()
    if any(k in p for k in ("DDR", "DRR", "DEBT REVIEW")):
        return "DEBT_REVIEW"
    if any(k in p for k in ("BOOSTER", "MEDIATION", "REMOVAL", "PRESCRIPTION")):
        return "CLEARWAY"
    return "CLEARWAY"


def load_sales_rows():
    rows = []
    stats = {"recovered_zeros": 0, "skipped_dividers": 0, "vertical_easi": 0, "needs_verify": 0, "missing_id": 0}

    for label, fname in SALES_FILES:
        fpath = STAGING / fname
        if not fpath.exists():
            continue
        with fpath.open("r", encoding="utf-8-sig", newline="") as f:
            reader = list(csv.reader(f))
        if not reader:
            continue

        headers = reader[0]
        norm_h = []
        for i, h in enumerate(headers):
            hs = h.strip().upper().replace("\\", "")
            if i == 0 and hs in ("", "UNNAMED: 0", "FIRST NAME", "NAME"):
                norm_h.append("NAME")
            elif label == "AUGUST" and i == 8 and hs == "":
                norm_h.append("BANK")
            elif hs in ("LEAD  GEN", "LEAD GEN"):
                norm_h.append("LEAD_GEN")
            elif hs in ("SOURCE", "LEAD SOURCE"):
                norm_h.append("SOURCE")
            else:
                norm_h.append(hs)

        for idx, raw in enumerate(reader[1:], start=2):
            if label == "EASI_DEBIT" and idx >= 15:
                continue
            rec = {norm_h[i]: (raw[i].strip() if i < len(raw) else "") for i in range(len(norm_h))}
            name, surname = rec.get("NAME", ""), rec.get("SURNAME", "")
            if not any(rec.get(k) for k in ("NAME", "SURNAME", "ID", "PHONE NUMBER")):
                continue
            if re.fullmatch(r"week\s*\d+", name, flags=re.IGNORECASE):
                stats["skipped_dividers"] += 1
                continue

            id_clean, id_flag = recover_sa_id(rec.get("ID", ""))
            if id_flag == "RECOVERED_ZERO":
                stats["recovered_zeros"] += 1
            elif id_flag == "NEEDS_VERIFY":
                stats["needs_verify"] += 1
            elif id_flag == "MISSING":
                stats["missing_id"] += 1

            phone_clean = clean_phone(rec.get("PHONE NUMBER", ""))
            if not phone_clean and id_flag == "NEEDS_VERIFY" and len(id_clean) == 9 and id_clean[0] in "678":
                phone_clean = "0" + id_clean
                id_clean = ""

            prod = (rec.get("APP") or "").upper()
            amt = parse_amount(rec.get("AMOUNT DRR") or rec.get("MED AMOUNT") or rec.get("AMOUNT DR") or "")
            debicheck = (rec.get("DEBICHECK") or "").upper()
            # Some sheets put APPROVED in MED AMOUNT
            approved = ("APPROVED" in debicheck) or ("APPROVED" in (rec.get("MED AMOUNT") or "").upper())

            rows.append({
                "sheet": label,
                "name": name,
                "surname": surname,
                "id_number": id_clean,
                "id_flag": id_flag,
                "phone": phone_clean,
                "sale_date": rec.get("SALE DATE", ""),
                "debit_date": rec.get("DEBIT DATE", ""),
                "product": prod,
                "bucket": classify_product(prod),
                "bank": rec.get("BANK", ""),
                "amount": amt,
                "debicheck": debicheck,
                "approved": approved,
                "lead_gen": rec.get("LEAD_GEN", ""),
                "closer": rec.get("CLOSER NAME") or rec.get("CLOSER", ""),
                "source": rec.get("SOURCE", ""),
            })

        if label == "EASI_DEBIT" and len(reader) >= 24:
            for v in (
                {"name": "Lukhe", "surname": "Candlovu", "id_number": "8704096097083", "phone": "", "product": "BOOSTER", "bank": "STANDARD BANK", "amount": 2000.0, "debit_date": "26/12/2026"},
                {"name": "Siyabulela", "surname": "Nkukwana", "id_number": "7904135347082", "phone": "", "product": "BOOSTER", "bank": "NEDBANK", "amount": 2000.0, "debit_date": "10/12/2026"},
                {"name": "Nompilo", "surname": "Nonhlanhla", "id_number": "9609220461080", "phone": "0727124418", "product": "REMOVAL", "bank": "ABSA", "amount": 8000.0, "debit_date": "30/12/2026"},
                {"name": "EasiDebit", "surname": "Pending-Col6", "id_number": "6407230333081", "phone": "0769362034", "product": "BOOSTER", "bank": "STANDARD BANK", "amount": 2000.0, "debit_date": "01/01/2026"},
            ):
                rows.append({
                    "sheet": "EASI_DEBIT_PENDING",
                    "name": v["name"], "surname": v["surname"], "id_number": v["id_number"],
                    "id_flag": "OK", "phone": v["phone"], "sale_date": "", "debit_date": v["debit_date"],
                    "product": v["product"], "bucket": "CLEARWAY", "bank": v["bank"],
                    "amount": v["amount"], "debicheck": "PENDING", "approved": False,
                    "lead_gen": "", "closer": "", "source": "EASI_DEBIT",
                })
                stats["vertical_easi"] += 1

    return rows, stats


def load_workflow_accounts(sales_by_name: dict):
    accounts = {}
    wf_path = STAGING / "WORKFLOW  DEBT REVIEW  - WORKFLOW.csv"
    if wf_path.exists():
        with wf_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            _owners = next(reader, [])
            headers = [h.strip() for h in next(reader, [])]
            for raw in reader:
                rec = {headers[i]: (raw[i].strip() if i < len(raw) else "") for i in range(len(headers)) if headers[i]}
                if not any(rec.get(k) for k in ("NAME", "SURNAME", "APP NUMBER")):
                    continue
                app_no = rec.get("APP NUMBER") or f"WF-{rec.get('NAME')}-{rec.get('SURNAME')}"
                notes = " | ".join(f"{k}: {rec[k]}" for k in ("Saafiyah Notes", "Kelsey Notes", "Aneeqah Notes") if rec.get(k))
                nkey = f"{rec.get('NAME', '').upper()} {rec.get('SURNAME', '').upper()}".strip()
                accounts[app_no] = {
                    "applicant_number": app_no,
                    "client_name": rec.get("NAME", ""),
                    "client_surname": rec.get("SURNAME", ""),
                    "id_number": sales_by_name.get(nkey, ""),
                    "sale_date": rec.get("DATE LOADED", ""),
                    "flagging_date": rec.get("FLAGGING", ""),
                    "status_171": rec.get("17.1", "") or "PENDING",
                    "status_doc": rec.get("D.O.C 3 DAY", "") or "PENDING",
                    "status_cob": rec.get("C.O.B 6 DAY", "") or "PENDING",
                    "status_172": rec.get("17.2", "") or "PENDING",
                    "status_prov_proposal": rec.get("PROPOSAL", "") or "PENDING",
                    "status_acceptances": rec.get("ACCEPTANCE", "") or "PENDING",
                    "status_final_proposal": rec.get("FINAL PROPOSAL", "") or "PENDING",
                    "status_legal": rec.get("Legal", "") or "NONE",
                    "current_stage": "ACTIVE",
                    "am_notes": notes,
                    "welcome_call_done": 0,
                    "dc_amount": 0.0,
                    "payment_status": "ACTIVE",
                }

    cn_path = STAGING / "WORKFLOW  DEBT REVIEW  - CANCEL.csv"
    if cn_path.exists():
        with cn_path.open("r", encoding="utf-8-sig", newline="") as f:
            for rec in csv.DictReader(f):
                rec = {k.strip(): (v or "").strip() for k, v in rec.items() if k}
                if not any(rec.get(k) for k in ("NAME", "SURNAME", "APP NUMBER")):
                    continue
                app_no = rec.get("APP NUMBER") or f"CN-{rec.get('NAME')}-{rec.get('SURNAME')}"
                base = accounts.get(app_no, {})
                nkey = f"{(rec.get('NAME') or base.get('client_name', '')).upper()} {(rec.get('SURNAME') or base.get('client_surname', '')).upper()}".strip()
                accounts[app_no] = {
                    "applicant_number": app_no,
                    "client_name": rec.get("NAME") or base.get("client_name", ""),
                    "client_surname": rec.get("SURNAME") or base.get("client_surname", ""),
                    "id_number": base.get("id_number") or sales_by_name.get(nkey, ""),
                    "sale_date": rec.get("DATE LOADED") or base.get("sale_date", ""),
                    "flagging_date": rec.get("FLAGGING") or base.get("flagging_date", ""),
                    "status_171": rec.get("17.1") or base.get("status_171", "PENDING"),
                    "status_doc": rec.get("D.O.C 3 DAY") or base.get("status_doc", "PENDING"),
                    "status_cob": rec.get("C.O.B 6 DAY") or base.get("status_cob", "PENDING"),
                    "status_172": rec.get("17.2") or base.get("status_172", "PENDING"),
                    "status_prov_proposal": rec.get("PROPOSAL") or base.get("status_prov_proposal", "PENDING"),
                    "status_acceptances": rec.get("ACCEPTANCE") or base.get("status_acceptances", "PENDING"),
                    "status_final_proposal": rec.get("FINAL PROPOSAL") or base.get("status_final_proposal", "PENDING"),
                    "status_legal": rec.get("LEGAL") or base.get("status_legal", "NONE"),
                    "current_stage": "CANCELLED",
                    "am_notes": (base.get("am_notes", "") + " | CANCELLED IN WORKFLOW").strip(" |"),
                    "welcome_call_done": base.get("welcome_call_done", 0),
                    "dc_amount": base.get("dc_amount", 0.0),
                    "payment_status": "CANCELLED",
                }

    cs_path = STAGING / "WORKFLOW  DEBT REVIEW  - CUSTOMER SERVICE .csv"
    if cs_path.exists():
        with cs_path.open("r", encoding="utf-8-sig", newline="") as f:
            for rec in csv.DictReader(f):
                rec = {k.strip(): (v or "").strip() for k, v in rec.items() if k}
                app_no = rec.get("APP NUMBER", "")
                if app_no and app_no in accounts and rec.get("WELCOME CALL"):
                    accounts[app_no]["welcome_call_done"] = 1

    return accounts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args()

    sales_rows, stats = load_sales_rows()
    seen = set()
    unique_sales = []
    dups = 0
    for r in sales_rows:
        key = (r["id_number"] or r["phone"] or f"{r['name']}:{r['surname']}", r["product"])
        if key in seen:
            dups += 1
            continue
        seen.add(key)
        unique_sales.append(r)

    sales_by_name = {f"{r['name'].upper()} {r['surname'].upper()}".strip(): r["id_number"] for r in unique_sales if r["id_number"]}
    wf_accounts = load_workflow_accounts(sales_by_name)
    wf_names = {f"{a['client_name'].upper()} {a['client_surname'].upper()}".strip() for a in wf_accounts.values()}

    dr_sales = [r for r in unique_sales if r["bucket"] == "DEBT_REVIEW"]
    cws_sales = [r for r in unique_sales if r["bucket"] == "CLEARWAY"]
    new_dr_from_sales = [r for r in dr_sales if f"{r['name'].upper()} {r['surname'].upper()}".strip() not in wf_names]
    mandate_rescue = [r for r in unique_sales if not r["approved"]]

    print("=== AGREED-CLIENTS MIGRATION DRY-RUN (ZERO COLD-QUEUE POLLUTION) ===")
    print(f"  Total unique agreed clients : {len(unique_sales)} (dups collapsed: {dups})")
    print(f"  sales_leads (QUEUED / cold) : 0  [all {len(unique_sales)} logged as PROMOTED for attribution only]")
    print(f"  debtor_accounts (total)     : {len(wf_accounts) + len(new_dr_from_sales)} (Workflow: {len(wf_accounts)} + Sales DR/DDR: {len(new_dr_from_sales)})")
    print(f"  clearway_cases (CWS)        : {len(cws_sales)} (Booster/Mediation/Removal/Prescription)")
    print(f"  EV Mandate-Rescue targets   : {len(mandate_rescue)} (unapproved/pending DebiCheck only)")

    if not args.commit:
        print("\nDRY-RUN COMPLETE (0 rows written). Re-run with --commit to execute.")
        return

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    snap = BACKUP_DIR / f"pre_import_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    shutil.copy2(DB_PATH, snap)
    print(f"\nPre-import backup: {snap} (sha256={hashlib.sha256(snap.read_bytes()).hexdigest()[:16]}...)")

    con = sqlite3.connect(str(DB_PATH))
    con.execute("PRAGMA foreign_keys = ON;")
    now_iso = datetime.utcnow().isoformat(sep=" ")

    # 1. Insert workflow debtor_accounts
    for a in wf_accounts.values():
        con.execute(
            """
            INSERT INTO debtor_accounts (
                row_version, applicant_number, client_name, client_surname,
                id_number, sale_date, flagging_date, welcome_call_done,
                current_stage, status_171, status_doc, status_cob, status_172,
                status_prov_proposal, status_acceptances, status_final_proposal,
                status_legal, dc_amount, payment_status, am_notes, created_at, updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                a["applicant_number"], a["client_name"], a["client_surname"],
                a["id_number"], a["sale_date"], a["flagging_date"],
                a["welcome_call_done"], a["current_stage"], a["status_171"],
                a["status_doc"], a["status_cob"], a["status_172"],
                a["status_prov_proposal"], a["status_acceptances"],
                a["status_final_proposal"], a["status_legal"],
                a["dc_amount"], a["payment_status"], a["am_notes"], now_iso, now_iso,
            ),
        )

    # 2. Insert Sales DDR/DRR/DEBT REVIEW accounts not already in WORKFLOW
    for idx, r in enumerate(new_dr_from_sales, start=1):
        note = f"Agreed Sale ({r['sheet']}) | Closer: {r['closer']} | Bank: {r['bank']} | Debit: {r['debit_date']}"
        if r["id_flag"] == "NEEDS_VERIFY":
            note += " | ID_NEEDS_VERIFY"
        con.execute(
            """
            INSERT INTO debtor_accounts (
                row_version, applicant_number, client_name, client_surname,
                id_number, sale_date, current_stage, dc_amount,
                payment_status, am_notes, created_at, updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"CPS-IMP-{idx:04d}", r["name"], r["surname"], r["id_number"],
                r["sale_date"], "ONBOARDING", r["amount"],
                "APPROVED" if r["approved"] else "PENDING_DEBICHECK",
                note, now_iso, now_iso,
            ),
        )

    # 3. Insert Clearway cases
    for idx, r in enumerate(cws_sales, start=1):
        p = r["product"]
        pline = "CREDIT_BOOSTER" if "BOOSTER" in p else ("MEDIATION" if "MEDIATION" in p else ("PRESCRIPTION" if "PRESCRIPTION" in p else "REMOVAL"))
        note = f"Agreed Sale ({r['sheet']}) | Debit: {r['debit_date']}"
        if r["id_flag"] == "NEEDS_VERIFY":
            note += " | ID_NEEDS_VERIFY"
        con.execute(
            """
            INSERT INTO clearway_cases (
                case_ref, product_line, client_name, client_surname, id_number,
                contact_number, portfolio_owner, pda_provider, fee_amount,
                payment_cleared, courtesy_call_done, current_status, notes,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"CWS-IMP-{idx:04d}", pline, r["name"], r["surname"], r["id_number"],
                r["phone"], r["closer"] or "UNASSIGNED", r["bank"] or "Direct",
                r["amount"], 1 if r["approved"] else 0, 0, "ACTIVE", note, now_iso, now_iso,
            ),
        )

    # 4. Log sales_leads strictly as PROMOTED (never QUEUED) + feed unapproved DebiChecks to EV Mandate-Rescue
    ev_inputs = []
    for r in unique_sales:
        disp = ("APPROVED" if r["approved"] else "PENDING_DEBICHECK") + (" | ID_NEEDS_VERIFY" if r["id_flag"] == "NEEDS_VERIFY" else "")
        cur = con.execute(
            """
            INSERT INTO sales_leads (
                campaign, prospect_name, prospect_surname, id_number,
                contact_number, lead_gen_disposition, closer_disposition,
                staging_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["product"] or r["sheet"], r["name"], r["surname"], r["id_number"],
                r["phone"], r["source"] or r["sheet"], disp,
                "PROMOTED", now_iso, now_iso,
            ),
        )
        if not r["approved"]:
            ev_inputs.append({
                "lead_id": int(cur.lastrowid),
                "balance_due": r["amount"] if r["amount"] > 0 else 1500.0,
                "segment": f"RESCUE_{r['product'] or 'DEFAULT'}",
            })

    con.commit()
    con.close()

    ev_summary = ev.rescore_all_leads(ev_inputs, db_path=DB_PATH)
    print("\n=== LIVE MIGRATION COMPLETE ===")
    print("  EV Mandate-Rescue summary:", ev_summary)
    con = sqlite3.connect(str(DB_PATH))
    for tbl in ("debtor_accounts", "clearway_cases", "sales_leads", "ev_lead_scores"):
        cnt = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"  VERIFIED {tbl:<18} rows={cnt}")
    queued = con.execute("SELECT COUNT(*) FROM sales_leads WHERE staging_status='QUEUED'").fetchone()[0]
    print(f"  VERIFIED cold QUEUED leads : {queued} (must be 0)")
    fk_err = con.execute("PRAGMA foreign_key_check;").fetchall()
    print(f"  PRAGMA foreign_key_check   : {'PASS (0 errors)' if not fk_err else fk_err}")
    con.close()


if __name__ == "__main__":
    main()
