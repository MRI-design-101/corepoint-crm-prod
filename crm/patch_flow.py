with open("/opt/corepoint_crm/app.py", "r") as f:
    code = f.read()

claim_route = '''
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
'''

if "/lead-gen/claim/" not in code:
    code = code.replace('@app.route("/floor-manager/upload-list"', claim_route + '\n\n@app.route("/floor-manager/upload-list"')

old_lg = '''    queued_leads = SalesLead.query.filter_by(staging_status="QUEUED").order_by(SalesLead.id.asc()).limit(250).all()
    available_closers = User.query.filter_by(role="CLOSER", is_active=True).all()
    my_leads = SalesLead.query.filter(SalesLead.staging_status != "QUEUED").order_by(SalesLead.updated_at.desc()).limit(60).all()
    return render_template(
        "lead_gen.html",
        available_closers=available_closers,
        queued_leads=queued_leads,
        vici_pop=vici_pop,
        leads=my_leads,
    )'''

new_lg = '''    cutoff = datetime.utcnow() - timedelta(minutes=15)
    SalesLead.query.filter(
        SalesLead.staging_status == "QUEUED",
        SalesLead.locked_by_id.isnot(None),
        SalesLead.locked_at < cutoff
    ).update({"locked_by_id": None, "locked_at": None})
    db.session.commit()

    claimed_id = request.args.get("claimed_id", "").strip()
    active_claim = db.session.get(SalesLead, int(claimed_id)) if claimed_id.isdigit() else SalesLead.query.filter_by(staging_status="QUEUED", locked_by_id=user.id).first()
    queued_leads = SalesLead.query.filter_by(staging_status="QUEUED").order_by(SalesLead.id.asc()).limit(200).all()
    available_closers = User.query.filter_by(role="CLOSER", is_active=True).all()
    my_leads = SalesLead.query.filter(SalesLead.staging_status != "QUEUED").order_by(SalesLead.updated_at.desc()).limit(80).all()
    return render_template(
        "lead_gen.html",
        available_closers=available_closers,
        queued_leads=queued_leads,
        active_claim=active_claim,
        vici_pop=vici_pop,
        leads=my_leads,
    )'''

if "active_claim=" not in code:
    code = code.replace(old_lg, new_lg)

# Also unlock row when dispositioned
code = code.replace(
    'lead.staging_status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"',
    'lead.staging_status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"\n            lead.locked_by_id = None'
)

with open("/opt/corepoint_crm/app.py", "w") as f:
    f.write(code)
print("[+] Patched app.py with atomic Lead Gen locking.")
