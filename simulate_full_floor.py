#!/usr/bin/env python3
"""
Simulates a live busy call centre floor across 10 Lead Gens, 8 Closers,
CRM1-CRM_FINAL, and Internal Finance so dashboards pulse with real-time activity.
"""
import random
import time
from datetime import datetime, timedelta
from app import app, db
from models import User, SalesLead, DebtorAccount, AuditLog
from sla_engine import calculate_n_plus_one_rsa

PROSPECTS = [
    ("Andile", "Ngcobo", "0734419820"), ("Mpho", "Mahlangu", "0827741290"),
    ("Riaan", "Van Der Merwe", "0793328811"), ("Zanele", "Khumalo", "0618824410"),
    ("Shaun", "Jacobs", "0845512098"), ("Precious", "Dube", "0729093341"),
    ("Warren", "Hendricks", "0761129482"), ("Lerato", "Moloi", "0836671104"),
    ("Clinton", "Petersen", "0714490023"), ("Nomsa", "Maseko", "0659982311"),
    ("Gareth", "Botha", "0823019945"), ("Sibusiso", "Vilakazi", "0782236712"),
    ("Chanelle", "Cupido", "0748891205"), ("Tshepo", "Mokoena", "0815547890"),
    ("ashley", "Williams", "0796023144"), ("Khanyi", "Zwane", "0634418872"),
    ("Daryl", "Abrahams", "0723189904"), ("Palesa", "Sithole", "0839901127"),
    ("Brendon", "Africa", "0768834120"), ("Thulisile", "Ndlovu", "0824497715"),
    ("Marlon", "Salie", "0719923401"), ("Karabo", "Phiri", "0647712093"),
    ("Wesley", "Cloete", "0842209811"), ("Mbali", "Tshabalala", "0736654902"),
]

def seed_morning_backlog() -> None:
    with app.app_context():
        if DebtorAccount.query.filter_by(applicant_number="FW-2026-7100").first():
            print("[SKIP] Morning floor backlog already seeded in database.")
            return
        lgs = User.query.filter_by(role="LEAD_GEN").all()
        closers = User.query.filter_by(role="CLOSER").all()
        crm1 = User.query.filter_by(role="CRM1").first()
        crm2 = User.query.filter_by(role="CRM2").first()
        crm3 = User.query.filter_by(role="CRM3").first()
        crmf = User.query.filter_by(role="CRM_FINAL").first()
        fin = User.query.filter_by(role="FINANCE").first()
        now = datetime.utcnow()

        # 1. Seed 18 active sales leads across the 10 Lead Gens & 8 Closers
        for i, (fn, ln, ph) in enumerate(PROSPECTS[:18]):
            lg = lgs[i % len(lgs)]
            cl = closers[i % len(closers)]
            if i < 6:
                st, c_disp = "SALES_ACTIVE", "PROCEED"
            elif i < 12:
                st, c_disp = "AWAITING_CRM1_ID", "ACCEPT"
            else:
                st, c_disp = "CLOSED_LOST", "DECLINED"

            lead = SalesLead(
                prospect_name=fn.title(),
                prospect_surname=ln,
                contact_number=ph,
                lead_gen_disposition="DECLINED" if i >= 15 else "PROCEED",
                closer_disposition=c_disp,
                prelim_app_number=f"FW-2026-{4100 + i}" if st == "AWAITING_CRM1_ID" else "",
                staging_status=st,
                lead_gen_id=lg.id,
                closer_id=cl.id,
                created_at=now - timedelta(minutes=180 - i * 7),
                updated_at=now - timedelta(minutes=90 - i * 4),
            )
            db.session.add(lead)
            db.session.add(AuditLog(
                user_id=lg.id, stage="LEAD_GEN", action="QUALIFY_PROSPECT",
                is_net_milestone=(i < 15), turnaround_minutes=round(random.uniform(3.2, 8.5), 1),
                details=f"{fn.title()} {ln} -> {cl.username}",
                created_at=now - timedelta(minutes=150 - i * 6),
            ))
            if st == "AWAITING_CRM1_ID":
                db.session.add(AuditLog(
                    user_id=cl.id, stage="CLOSER", action="CLOSER_ACCEPT",
                    is_net_milestone=True, turnaround_minutes=round(random.uniform(11.0, 24.0), 1),
                    details=f"Closed {fn.title()} {ln} -> CRM1 Staging",
                    created_at=now - timedelta(minutes=80 - i * 3),
                ))

        # 2. Seed 14 live debtor files across CRM2, CRM3, CRM_FINAL, and COMPLETED (Finance)
        stages = [
            ("CRM2", "PENDING", "PENDING", "PENDING", "OUTSTANDING", "PENDING", "PENDING", "PENDING", "PENDING", "PENDING", "NO", 1450.0, "EARLY_MONTH", "PENDING", 0),
            ("CRM2", "COMPLETED", "COMPLETED", "PENDING", "OUTSTANDING", "PENDING", "PENDING", "PENDING", "PENDING", "PENDING", "NO", 1750.0, "MID_MONTH", "PENDING", 0),
            ("CRM2", "COMPLETED", "PENDING", "PENDING", "OUTSTANDING", "PENDING", "PENDING", "PENDING", "PENDING", "PENDING", "NO", 1290.0, "LAST_MONTH", "PENDING", 0),
            ("CRM3", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "PENDING", "PENDING", "PENDING", "PENDING", "NO", 2100.0, "EARLY_MONTH", "PENDING", 0),
            ("CRM3", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COUNTER", "PENDING", "PENDING", "NO", 1680.0, "MID_MONTH", "PENDING", 0),
            ("CRM3", "COMPLETED", "COMPLETED", "COMPLETED", "OUTSTANDING", "PENDING", "PENDING", "PENDING", "PENDING", "PENDING", "NO", 1920.0, "LAST_MONTH", "PENDING", 0),
            ("CRM_FINAL", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "PENDING", "NO", 2350.0, "EARLY_MONTH", "PENDING", 0),
            ("CRM_FINAL", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_NCT", "NO", 1890.0, "MID_MONTH", "PENDING", 0),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_MAGISTRATE", "YES", 2450.0, "EARLY_MONTH", "YES", 2),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_NCT", "YES", 1980.0, "EARLY_MONTH", "YES", 3),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_MAGISTRATE", "YES", 1650.0, "MID_MONTH", "YES", 1),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_MAGISTRATE", "YES", 2200.0, "MID_MONTH", "NO", 0),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_NCT", "YES", 2790.0, "LAST_MONTH", "YES", 2),
            ("COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED_MAGISTRATE", "YES", 1540.0, "LAST_MONTH", "YES", 2),
        ]

        client_names = [
            ("Kagiso", "Mokoena"), ("Roxanne", "Van Wyk"), ("Themba", "Khumalo"),
            ("Charlene", "Pillay"), ("Morné", "Steyn"), ("Nontobeko", "Mthembu"),
            ("Faeez", "Abrahams"), ("Lindokuhle", "Dlamini"), ("Craig", "Hendricks"),
            ("Zoliswa", "Ngcobo"), ("Brandon", "September"), ("Refilwe", "Molefe"),
            ("Yaseen", "Kassiem"), ("Nomfundo", "Zulu"),
        ]

        for idx, st_cfg in enumerate(stages):
            (stg, s171, sdoc, scob, s172, sdhs, sprov, sacc, sfinp, sleg, spda, dc, cyc, pstat, cleared) = st_cfg
            fn, ln = client_names[idx]
            lg = lgs[idx % len(lgs)]
            cl = closers[idx % len(closers)]
            c171_dt = (now - timedelta(days=3)) if s171 == "COMPLETED" else None
            cob_exp = calculate_n_plus_one_rsa(c171_dt, 6) if c171_dt else None

            acc = DebtorAccount(
                applicant_number=f"FW-2026-{7100 + idx}",
                client_name=fn,
                client_surname=ln,
                sale_date=(now - timedelta(days=4)).date(),
                flagging_date=(now - timedelta(days=4)).date(),
                current_stage=stg,
                stage_entered_at=now - timedelta(minutes=45 + idx * 10),
                lead_disposition="PROCEED",
                lead_gen_by_id=lg.id,
                captured_by_id=crm1.id,
                assigned_closer_id=cl.id,
                status_171=s171,
                date_171_completed=c171_dt,
                status_doc=sdoc,
                status_cob=scob,
                date_cob_completed=(now - timedelta(days=1)) if scob == "COMPLETED" else None,
                cob_sla_expiry=cob_exp,
                status_172=s172,
                status_dhs=sdhs,
                status_prov_proposal=sprov,
                status_acceptances=sacc,
                status_final_proposal=sfinp,
                status_legal=sleg,
                status_pda=spda,
                dc_amount=dc,
                payment_cycle=cyc,
                payment_status=pstat,
                payments_cleared_count=cleared,
                commission_paid_out=(cleared >= 3),
                am_notes="[09:15 - finance_desk] PDA mandate active & verified on Finwise." if stg == "COMPLETED" else "",
                last_modified_by_id=fin.id if stg == "COMPLETED" else crm2.id,
            )
            db.session.add(acc)
            db.session.flush()

            for actor, stg_name, act_name in [
                (crm1, "CRM1", "CAPTURE_CLIENT"),
                (crm2, "CRM2", "UPDATE_TRIAGE"),
                (crm3, "CRM3", "UPDATE_PROPOSALS"),
                (crmf, "CRM_FINAL", "UPDATE_LEGAL_PDA"),
            ]:
                db.session.add(AuditLog(
                    user_id=actor.id, account_id=acc.id, stage=stg_name, action=act_name,
                    is_net_milestone=True, turnaround_minutes=round(random.uniform(14.0, 42.0), 1),
                    details=f"Processed {acc.applicant_number}",
                    created_at=now - timedelta(minutes=60 + idx * 5),
                ))

        db.session.commit()
        print("[PASS] Morning call-centre floor activity populated across all departments.")

def live_pulse_loop() -> None:
    """Keeps all 24 staff online and continuously injects background Lead Gen & Closer activity."""
    print("[LIVE] Floor background pulse started (Press Ctrl+C to stop)...")
    counter = 800
    while True:
        with app.app_context():
            now = datetime.utcnow()
            # Keep all non-root staff heartbeats fresh (ONLINE / IDLE)
            for idx, u in enumerate(User.query.filter(User.role != "ROOT").all()):
                u.last_seen = now - timedelta(seconds=(idx * 4) % 90)
                u.active_seconds_today = (u.active_seconds_today or 0) + 12

            # Every cycle, have a random Lead Gen dispatch a prospect to a random Closer
            lgs = User.query.filter_by(role="LEAD_GEN").all()
            closers = User.query.filter_by(role="CLOSER").all()
            fn, ln, ph = random.choice(PROSPECTS)
            lg = random.choice(lgs)
            cl = random.choice(closers)
            counter += 1

            lead = SalesLead(
                prospect_name=fn.title(),
                prospect_surname=f"{ln}-{counter}",
                contact_number=ph,
                lead_gen_disposition="PROCEED",
                closer_disposition="PROCEED",
                staging_status="SALES_ACTIVE",
                lead_gen_id=lg.id,
                closer_id=cl.id,
            )
            db.session.add(lead)
            db.session.add(AuditLog(
                user_id=lg.id, stage="LEAD_GEN", action="QUALIFY_PROSPECT",
                is_net_milestone=True, turnaround_minutes=4.5,
                details=f"Live Vicidial transfer {fn.title()} {ln}-{counter} -> {cl.username}",
            ))
            db.session.commit()
            print(f"[{now.strftime('%H:%M:%S')}] {lg.username} dispatched {fn.title()} {ln}-{counter} -> {cl.username}")
        time.sleep(12)

if __name__ == "__main__":
    seed_morning_backlog()
    live_pulse_loop()
