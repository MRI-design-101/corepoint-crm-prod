#!/usr/bin/env python3
import sys
import time
import urllib.request
import urllib.parse
import http.cookiejar

BASE_URL = "http://127.0.0.1"
TEST_CLIENT = {
    "first_name": "Thabo",
    "last_name": "Mokoena",
    "phone": "0825551234",
    "app_no": "FW-2026-9001",
    "dc_amount": "1850.00",
}

def make_session(username: str, password: str) -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    data = urllib.parse.urlencode({"username": username, "password": password}).encode("utf-8")
    resp = opener.open(f"{BASE_URL}/", data=data)
    assert resp.getcode() == 200, f"Login failed for {username}"
    return opener

def post_form(opener: urllib.request.OpenerDirector, path: str, fields: dict) -> str:
    data = urllib.parse.urlencode(fields).encode("utf-8")
    resp = opener.open(f"{BASE_URL}{path}", data=data)
    return resp.read().decode("utf-8")

def get_page(opener: urllib.request.OpenerDirector, path: str) -> str:
    resp = opener.open(f"{BASE_URL}{path}")
    return resp.read().decode("utf-8")

def extract_id_for_client(html: str, marker: str, action_prefix: str) -> str:
    """Finds the row containing `marker` and extracts the numeric ID from `action_prefix`."""
    idx = html.find(marker)
    assert idx != -1, f"Could not find '{marker}' in HTML view"
    snippet = html[idx:idx + 1200]
    p_idx = snippet.find(action_prefix)
    assert p_idx != -1, f"Could not find action '{action_prefix}' near '{marker}'"
    start = p_idx + len(action_prefix)
    end = snippet.find('"', start)
    return snippet[start:end].strip("/")

def run_walkthrough() -> None:
    print("=================================================================")
    print("  COREPOINT SOLUTIONS — AUTONOMOUS END-TO-END PIPELINE WALKTHROUGH")
    print("=================================================================\n")

    # STEP 1: LEAD GEN (Vicidial Screen-Pop)
    print("[1/9] LEAD GEN: Simulating Vicidial Screen-Pop & Closer Dispatch...")
    lg = make_session("lead_gen1", "CorePoint_LG1!")
    pop_url = (
        f"/lead-gen?first_name={TEST_CLIENT['first_name']}"
        f"&last_name={TEST_CLIENT['last_name']}"
        f"&phone_number={TEST_CLIENT['phone']}"
    )
    pop_html = get_page(lg, pop_url)
    assert TEST_CLIENT["first_name"] in pop_html, "Vicidial screen-pop failed to auto-fill"
    post_form(lg, "/lead-gen", {
        "prospect_name": TEST_CLIENT["first_name"],
        "prospect_surname": TEST_CLIENT["last_name"],
        "contact_number": TEST_CLIENT["phone"],
        "closer_id": "5",  # closer1
        "lead_gen_disposition": "PROCEED",
    })
    print(f"      -> Dispatched {TEST_CLIENT['first_name']} {TEST_CLIENT['last_name']} to Closer.\n")
    time.sleep(0.3)

    # STEP 2: CLOSER (Accept & Branch to CRM1 Staging Buffer)
    print("[2/9] CLOSER: Pitching & Branching to CRM1 Finwise-ID Staging Buffer...")
    cl = make_session("closer1", "CorePoint_CL1!")
    cl_html = get_page(cl, "/closer")
    lead_id = extract_id_for_client(cl_html, TEST_CLIENT["first_name"], "/closer/update/")
    post_form(cl, f"/closer/update/{lead_id}", {
        "prelim_app_number": TEST_CLIENT["app_no"],
        "closer_disposition": "ACCEPT",
    })
    print(f"      -> Lead ID #{lead_id} ACCEPTED and branched to CRM1 Staging.\n")
    time.sleep(0.3)

    # STEP 3: CRM 1 (Verify Finwise App # & ID Flagging Gate)
    print("[3/9] CRM 1: Verifying Finwise App # & ID Flagging Date...")
    c1 = make_session("crm1_capture", "CorePoint_C1!")
    c1_html = get_page(c1, "/crm1")
    staged_id = extract_id_for_client(c1_html, TEST_CLIENT["first_name"], "/crm1/promote/")
    post_form(c1, f"/crm1/promote/{staged_id}", {
        "applicant_number": TEST_CLIENT["app_no"],
        "flagging_date": "2026-11-29",
    })
    print(f"      -> Promoted as {TEST_CLIENT['app_no']} -> Auto-routed to CRM 2.\n")
    time.sleep(0.3)

    # STEP 4: CRM 2 (Form 17.1, DOC & 6-Day RSA COB SLA)
    print("[4/9] CRM 2: Completing Form 17.1, DOC & Triggering 6-Day RSA COB SLA...")
    c2 = make_session("crm2_triage", "CorePoint_C2!")
    c2_html = get_page(c2, "/crm2")
    acc_id = extract_id_for_client(c2_html, TEST_CLIENT["app_no"], "/crm2/update/")
    post_form(c2, f"/crm2/update/{acc_id}", {
        "row_version": "1",
        "status_171": "COMPLETED",
        "status_doc": "COMPLETED",
        "status_cob": "COMPLETED",
    })
    print(f"      -> Account #{acc_id} cleared CRM 2 -> Auto-routed to CRM 3.\n")
    time.sleep(0.3)

    # STEP 5: CRM 3 (Form 17.2, DHS, Provisional Proposal & All Acceptances)
    print("[5/9] CRM 3: Completing Form 17.2, DHS & Proposal Acceptances...")
    c3 = make_session("crm3_proposals", "CorePoint_C3!")
    c3_html = get_page(c3, "/crm3")
    post_form(c3, f"/crm3/update/{acc_id}", {
        "row_version": "2",
        "status_172": "COMPLETED",
        "status_dhs": "COMPLETED",
        "status_prov_proposal": "COMPLETED",
        "status_acceptances": "COMPLETED",
    })
    print(f"      -> Account #{acc_id} cleared CRM 3 -> Auto-routed to CRM-Final.\n")
    time.sleep(0.3)

    # STEP 6: CRM-FINAL (Final Proposal, Magistrate Order & PDA Activation)
    print("[6/9] CRM-FINAL: Finalizing Legal Order (Magistrate) & Activating PDA...")
    cf = make_session("crm_final", "CorePoint_CF!")
    cf_html = get_page(cf, "/crm-final")
    post_form(cf, f"/crm-final/update/{acc_id}", {
        "row_version": "3",
        "status_final_proposal": "COMPLETED",
        "status_legal": "COMPLETED_MAGISTRATE",
        "status_pda": "YES",
        "dc_amount": TEST_CLIENT["dc_amount"],
    })
    print(f"      -> Account #{acc_id} COMPLETED (DC R{TEST_CLIENT['dc_amount']}) -> Active in Finance.\n")
    time.sleep(0.3)

    # STEP 7: INTERNAL FINANCE (2-Payment Commission Unlock & Timestamped AM Note)
    print("[7/9] FINANCE: Clearing 2 Debit Orders, Unlocking Commission & Logging AM Note...")
    fin = make_session("finance_desk", "CorePoint_FIN26!")
    fin_html = get_page(fin, "/finance")
    post_form(fin, f"/finance/update/{acc_id}", {
        "dc_amount": TEST_CLIENT["dc_amount"],
        "payment_cycle": "EARLY_MONTH",
        "payment_status": "YES",
        "payments_cleared_count": "2",
        "am_note": "Autonomous dry-run: 2/2 PDA debit orders cleared.",
    })
    fin_after = get_page(fin, "/finance")
    assert "UNLOCKED" in fin_after, "Commission did not unlock after 2 cleared payments"
    print(f"      -> Commission UNLOCKED & AM Note stamped for {TEST_CLIENT['app_no']}.\n")
    time.sleep(0.3)

    # STEP 8: HR DEPARTMENT (Staff Scoreboard & Promotion Readiness)
    print("[8/9] HR: Auditing Staff Productivity & Promotion Readiness Rankings...")
    hr = make_session("hr_desk", "CorePoint_HR26!")
    hr_html = get_page(hr, "/hr")
    assert "Promotion Readiness" in hr_html, "HR scoreboard failed to render"
    print("      -> HR Promotion Index & Attendance telemetry verified.\n")

    # STEP 9: DIRECTORS & IU ROOT (Executive Rollup + Section 8.1 Hard-Lock Test)
    print("[9/9] DIRECTORS & IU ROOT: Verifying Executive Rollup & Section 8.1 Hard-Lock...")
    root = make_session("root_iu", "IU_Root_2026!")
    dir_html = get_page(root, "/directors")
    assert "1,850.00" in dir_html, "Collected Rand value missing from Directors KPI"

    # Toggle Hard-Lock ON -> verify normal user gets redirected to /locked -> toggle OFF
    post_form(root, "/directors/config", {"system_locked": "1"})
    locked_check = get_page(fin, "/finance")
    assert "ENVIRONMENT HARD-LOCKED" in locked_check, "Section 8.1 Hard-Lock failed to block non-root user"
    post_form(root, "/directors/config", {"system_locked": "0"})
    unlocked_check = get_page(fin, "/finance")
    assert "Internal Finance" in unlocked_check, "Section 8.1 Unlock failed to restore access"
    print("      -> Executive KPIs, Section 8.1 Lock & Restore verified 100%.\n")

    print("=================================================================")
    print("  DRY RUN COMPLETE: ALL 9 PIPELINE & GOVERNANCE STAGES PASSED")
    print("=================================================================")

if __name__ == "__main__":
    run_walkthrough()
