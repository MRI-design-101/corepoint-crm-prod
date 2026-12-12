import re

# 1. Replace lead_gen_view() cleanly by route boundary in app.py
with open("/opt/corepoint_crm/app.py", "r") as f:
    code = f.read()

pattern = re.compile(
    r'@app\.route\("/lead-gen".*?(?=@app\.route\("/closer")',
    re.DOTALL
)

new_routes = '''@app.route("/lead-gen", methods=["GET", "POST"])
@require_role("LEAD_GEN", "FLOOR_MANAGER")
def lead_gen_view() -> Any:
    user = get_current_user()
    if request.method == "POST":
        queued_id = request.form.get("queued_lead_id", "").strip()
        p_name = request.form.get("prospect_name", "").strip()
        p_surname = request.form.get("prospect_surname", "").strip()
        phone = request.form.get("contact_number", "").strip()
        disp = request.form.get("lead_gen_disposition", "PROCEED").strip()
        closer_id = request.form.get("closer_id")

        if queued_id.isdigit():
            lead = db.session.get(SalesLead, int(queued_id))
            if not lead:
                flash("Selected dialer record no longer exists.", "warning")
                return redirect(url_for("lead_gen_view"))
            lead.lead_gen_disposition = disp
            lead.staging_status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"
            lead.lead_gen_id = user.id
            lead.closer_id = int(closer_id) if closer_id else None
        else:
            if not p_name or not p_surname:
                flash("Select a dialer lead or launch via Vicidial screen-pop.", "danger")
                return redirect(url_for("lead_gen_view"))
            status = "CLOSED_LOST" if disp == "DECLINED" else "SALES_ACTIVE"
            lead = SalesLead(
                prospect_name=p_name,
                prospect_surname=p_surname,
                contact_number=phone,
                lead_gen_disposition=disp,
                staging_status=status,
                lead_gen_id=user.id,
                closer_id=int(closer_id) if closer_id else None,
            )
            db.session.add(lead)

        log_audit(
            user.id, "LEAD_GEN", "QUALIFY_PROSPECT",
            details=f"{lead.prospect_name} {lead.prospect_surname} | Disp={disp} | CloserID={closer_id}",
            is_net_milestone=(disp == "PROCEED"),
        )
        db.session.commit()
        flash(f"Dispatched {lead.prospect_name} {lead.prospect_surname} ({disp}).", "success")
        return redirect(url_for("lead_gen_view"))

    vici_pop = {
        "first_name": request.args.get("first_name", "").strip(),
        "last_name": request.args.get("last_name", "").strip(),
        "phone_number": request.args.get("phone_number", "").strip(),
        "lead_id": request.args.get("lead_id", "").strip(),
    }
    queued_leads = SalesLead.query.filter_by(staging_status="QUEUED").order_by(SalesLead.id.asc()).limit(250).all()
    available_closers = User.query.filter_by(role="CLOSER", is_active=True).all()
    my_leads = SalesLead.query.filter(SalesLead.staging_status != "QUEUED").order_by(SalesLead.updated_at.desc()).limit(60).all()
    return render_template(
        "lead_gen.html",
        available_closers=available_closers,
        queued_leads=queued_leads,
        vici_pop=vici_pop,
        leads=my_leads,
    )


@app.route("/floor-manager/upload-list", methods=["POST"])
@require_role("FLOOR_MANAGER")
def floor_manager_upload_list() -> Any:
    user = get_current_user()
    file = request.files.get("lead_csv")
    if not file or not file.filename:
        flash("Select a CSV lead list first.", "danger")
        return redirect(url_for("floor_manager_view"))

    raw = file.stream.read().decode("utf-8-sig", errors="ignore")
    reader = csv.DictReader(io.StringIO(raw))
    added = 0
    for row in reader:
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        fn = norm.get("first_name") or norm.get("name") or norm.get("client_name") or ""
        ln = norm.get("last_name") or norm.get("surname") or norm.get("client_surname") or ""
        ph = norm.get("phone_number") or norm.get("phone") or norm.get("contact") or norm.get("cell") or ""
        if fn and ln:
            db.session.add(SalesLead(
                prospect_name=fn,
                prospect_surname=ln,
                contact_number=ph,
                lead_gen_disposition="QUEUED",
                staging_status="QUEUED",
            ))
            added += 1

    log_audit(user.id, "FLOOR_MANAGER", "BULK_UPLOAD_LEADS", details=f"Loaded {added} queued prospects from CSV")
    db.session.commit()
    flash(f"Loaded {added} dialer prospects into the zero-typing Lead Gen queue.", "success")
    return redirect(url_for("floor_manager_view"))


'''

updated_code, count = pattern.subn(new_routes, code, count=1)
assert count == 1, "Could not locate /lead-gen -> /closer boundary in app.py"
with open("/opt/corepoint_crm/app.py", "w") as f:
    f.write(updated_code)
print("[1/3] app.py routes updated cleanly")

# 2. Inject CorePoint & Intelligence Uncensored logos into base.html and login.html
with open("/opt/corepoint_crm/templates/base.html", "r") as f:
    bhtml = f.read()

bhtml = re.sub(
    r'<div class="brand-box">.*?</div>\s*</div>',
    '''<div class="brand-box" style="flex-direction:column; align-items:flex-start; gap:8px;">
        <img src="/static/img/corepoint_logo.jpg" alt="CorePoint Solutions" style="width:100%; max-height:74px; object-fit:contain; border-radius:8px; background:#050811; padding:4px; border:1px solid #1e2d4d;" />
        <div class="brand-sub" style="width:100%; text-align:center;">CONNECT. SOLVE. EMPOWER</div>
      </div>''',
    bhtml,
    count=1,
    flags=re.DOTALL,
)

if "iu_logo.jpeg" not in bhtml:
    bhtml = bhtml.replace(
        '<div class="user-card">',
        '''<div class="user-card">
      <div style="display:flex; align-items:center; gap:8px; padding-bottom:8px; margin-bottom:8px; border-bottom:1px solid #1e2d4d;">
        <img src="/static/img/iu_logo.jpeg" alt="Intelligence Uncensored" style="width:28px; height:28px; border-radius:6px; object-fit:cover; border:1px solid #38bdf8;" />
        <div style="font-size:9.5px; color:#94a3b8; line-height:1.2;">ENGINEERED BY<br/><strong style="color:#f1f5f9;">INTELLIGENCE UNCENSORED</strong></div>
      </div>''',
        1,
    )

with open("/opt/corepoint_crm/templates/base.html", "w") as f:
    f.write(bhtml)

with open("/opt/corepoint_crm/templates/login.html", "r") as f:
    lhtml = f.read()

lhtml = re.sub(
    r'<div class="logo">.*?</div>',
    '''<div class="logo">
      <img src="/static/img/corepoint_logo.jpg" alt="CorePoint Solutions" style="width:100%; max-height:110px; object-fit:contain; border-radius:10px; background:#050811; padding:8px; border:1px solid #1e2d4d;" />
      <p style="margin-top:8px;">CONNECT. SOLVE. EMPOWER</p>
    </div>''',
    lhtml,
    count=1,
    flags=re.DOTALL,
)

lhtml = lhtml.replace(
    '<div class="foot">Powered by Intelligence Uncensored (Pty) Ltd · System B</div>',
    '''<div class="foot" style="display:flex; align-items:center; justify-content:center; gap:8px;">
      <img src="/static/img/iu_logo.jpeg" alt="IU" style="width:22px; height:22px; border-radius:5px; object-fit:cover;" />
      <span>Powered by Intelligence Uncensored (Pty) Ltd · System B</span>
    </div>''',
    1,
)

with open("/opt/corepoint_crm/templates/login.html", "w") as f:
    f.write(lhtml)
print("[2/3] Authentic CorePoint & Intelligence Uncensored logos applied")

# 3. Add CSV uploader card to floor_manager.html if not already present
with open("/opt/corepoint_crm/templates/floor_manager.html", "r") as f:
    fm = f.read()

if "floor_manager_upload_list" not in fm:
    upload_card = '''<div class="card" style="border-color: var(--blue-glow);">
  <div class="card-title">Load Daily Vicidial Lead List (CSV Auto-Populate for Lead Gen)</div>
  <form method="POST" action="{{ url_for('floor_manager_upload_list') }}" enctype="multipart/form-data" style="display:flex; gap:10px; align-items:center;">
    <input type="file" name="lead_csv" accept=".csv" required style="max-width:360px;" />
    <button type="submit" class="btn">UPLOAD DIALER CSV</button>
    <span style="font-size:11px; color:#94a3b8;">Columns: <code>first_name, last_name, phone_number</code></span>
  </form>
</div>

<div class="kpi-grid">'''
    fm = fm.replace('<div class="kpi-grid">', upload_card, 1)
    with open("/opt/corepoint_crm/templates/floor_manager.html", "w") as f:
        f.write(fm)
print("[3/3] Floor Manager CSV uploader applied")
