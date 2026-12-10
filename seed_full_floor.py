#!/usr/bin/env python3
from datetime import datetime, timedelta
from app import app, db
from models import (
    User, SalesLead, DebtorAccount, AuditLog,
    HardwareTelemetry, SystemIncident, SystemConfig
)

ROSTER = [
    # Executive & Governance
    ("root_iu", "Ishaam Le Roux (IU Root)", "IshPass@ClearPoint_!!!", "ROOT"),
    ("directors", "Tashreeq & Faiyaz (Directors)", "CorePoint_Dir26!", "DIRECTORS"),
    ("floor_mgr", "Yusuf Abrahams (Floor Manager)", "CorePoint_FM26!", "FLOOR_MANAGER"),
    ("hr_desk", "Nadia Daniels (HR Governance)", "CorePoint_HR26!", "HR"),
    ("finance_desk", "Zainab Hendricks (Internal Finance)", "CorePoint_FIN26!", "FINANCE"),

    # Track B: Admin & Legal
    ("crm1_capture", "Rushana Jacobs (CRM1 Capture)", "CorePoint_C1!", "CRM1"),
    ("crm2_triage", "Tamlyn Petersen (CRM2 · 17.1/COB)", "CorePoint_C2!", "CRM2"),
    ("crm3_proposals", "Amina Davids (CRM3 · 17.2/DHS)", "CorePoint_C3!", "CRM3"),
    ("crm_final", "Riyaad Isaacs (CRM-Final · Legal/PDA)", "CorePoint_CF!", "CRM_FINAL"),

    # Track A: 10 Lead Generators
    ("lead_gen1", "Sipho Khumalo (LG-01)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen2", "Chloe Meyer (LG-02)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen3", "Tariq Arendse (LG-03)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen4", "Buhle Zulu (LG-04)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen5", "Keegan Williams (LG-05)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen6", "Zintle Mthembu (LG-06)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen7", "Devin Cloete (LG-07)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen8", "Ayanda Sithole (LG-08)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen9", "Mikhail Adams (LG-09)", "CorePoint_LG1!", "LEAD_GEN"),
    ("lead_gen10", "Naledi Molefe (LG-10)", "CorePoint_LG1!", "LEAD_GEN"),

    # Track A: 8 Closers
    ("closer1", "Shane Cupido (CL-01)", "CorePoint_CL1!", "CLOSER"),
    ("closer2", "Fatima Salie (CL-02)", "CorePoint_CL1!", "CLOSER"),
    ("closer3", "Thabiso Dlamini (CL-03)", "CorePoint_CL1!", "CLOSER"),
    ("closer4", "Lauren Fortuin (CL-04)", "CorePoint_CL1!", "CLOSER"),
    ("closer5", "Imraan Kassiem (CL-05)", "CorePoint_CL1!", "CLOSER"),
    ("closer6", "Kabelo Nkosi (CL-06)", "CorePoint_CL1!", "CLOSER"),
    ("closer7", "Bianca Solomon (CL-07)", "CorePoint_CL1!", "CLOSER"),
    ("closer8", "Junaid Lakay (CL-08)", "CorePoint_CL1!", "CLOSER"),
]

with app.app_context():
    # Wipe prior dry-run transactional data
    db.session.query(AuditLog).delete()
    db.session.query(SalesLead).delete()
    db.session.query(DebtorAccount).delete()
    db.session.query(HardwareTelemetry).delete()
    db.session.query(SystemIncident).delete()
    db.session.query(User).delete()
    db.session.commit()

    SystemConfig.set_val("system_locked", "0")

    now = datetime.utcnow()
    for idx, (uname, fname, pwd, role) in enumerate(ROSTER, start=1):
        u = User(
            username=uname,
            full_name=fname,
            role=role,
            is_available=(idx % 4 != 0),  # Realistic mix of AVAILABLE and ON CALL
            is_active=True,
            last_login=now - timedelta(hours=3, minutes=idx),
            last_seen=now - timedelta(seconds=15 + idx),
            active_seconds_today=12600 + (idx * 340),  # ~3.5 to 5.5 active floor hours
            last_active_date=now.date(),
            workstation_ip=f"10.10.20.{10 + idx}",
        )
        u.set_password(pwd)
        db.session.add(u)

    db.session.commit()

    # Seed 24 workstation hardware telemetry nodes (including 1 degraded switch cable on CP-WS-19)
    for ws_num in range(1, 25):
        nic = 100 if ws_num == 19 else 1000
        db.session.add(HardwareTelemetry(
            endpoint_ip=f"10.10.20.{10 + ws_num}",
            hostname=f"CP-WS-{ws_num:02d}",
            active_user="agent",
            cpu_load_percent=round(18.5 + (ws_num % 17) * 1.8, 1),
            ram_usage_percent=round(34.0 + (ws_num % 11) * 2.4, 1),
            disk_usage_percent=round(22.0 + (ws_num % 9) * 1.5, 1),
            nic_speed_mbps=nic,
            gateway_ping_ms=round(0.42 + (ws_num % 5) * 0.14, 2),
        ))

    db.session.commit()
    print(f"[PASS] Seeded {len(ROSTER)} active staff accounts and 24 workstation telemetry probes.")
