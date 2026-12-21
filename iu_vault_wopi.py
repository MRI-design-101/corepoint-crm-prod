import datetime
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

import psycopg2
import psycopg2.extras
from flask import Blueprint, Response, abort, current_app, jsonify, render_template_string, request, session

iu_vault_bp = Blueprint("iu_vault_bp", __name__)

BLOB_DIR = Path("/var/lib/iu-vault/blobs")
HMAC_KEY_PATH = Path("/etc/iu-vault/hmac.key")
API_KEY_PATH = Path("/etc/iu-vault/api.key")
PUBLIC_BASE = os.environ.get("IU_PUBLIC_BASE", "https://cps-cws.intellisored.com")

ALLOWED_FOLDERS = {
    "01_Finwise_Inbox",
    "02_Client_Dossiers/Active_17.1",
    "02_Client_Dossiers/COB_Pending",
    "02_Client_Dossiers/Proposal_Legal",
    "03_Studio_Drafts",
    "04_Signed_Submissions",
    "05_Templates",
}

def _db():
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI") or os.environ.get("DATABASE_URL") or "dbname=corepoint_crm user=postgres"
    uri = re.sub(r"^postgresql\+[^:]+://", "postgresql://", uri)
    return psycopg2.connect(uri)

def _hmac_key() -> bytes:
    return HMAC_KEY_PATH.read_text(encoding="utf-8").strip().encode("utf-8")

def _api_key() -> str:
    return API_KEY_PATH.read_text(encoding="utf-8").strip()

def _require_laptop_key_or_session():
    if session.get("user_id"):
        return
    supplied = (request.headers.get("X-IU-Vault-Key") or "").strip()
    if supplied and hmac.compare_digest(supplied, _api_key()):
        return
    abort(401)

def _sign_stub(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(_hmac_key(), canonical, hashlib.sha256).hexdigest()

def _make_masked_label(raw_name: str, vault_id: str) -> str:
    base, ext = os.path.splitext(os.path.basename(raw_name))
    ext = (ext or ".pdf").lower()
    cleaned = re.sub(r"\d{5,}", lambda m: "****" + m.group(0)[-4:], base)
    cleaned = re.sub(r"[^A-Za-z0-9._*-]+", "_", cleaned).strip("_")[:42] or vault_id
    return f"{cleaned}{ext}"

def _build_intelligence_stub(row: dict) -> dict:
    core = {
        "schema": "iu.intelligence.v1",
        "vault_id": row["vault_id"],
        "masked_label": row["masked_label"],
        "folder_path": row["folder_path"],
        "orig_ext": row["orig_ext"],
        "mime_type": row["mime_type"],
        "sha256_prefix": row["sha256_hash"][:16],
        "size_bytes": int(row["size_bytes"]),
    }
    core["hmac_sha256"] = _sign_stub(core)
    return core

def _get_collabora_action_url(ext: str) -> str:
    ext_clean = ext.lstrip(".").lower()
    for url in ("http://127.0.0.1:9980/hosting/discovery", f"{PUBLIC_BASE}/hosting/discovery"):
        try:
            with urllib.request.urlopen(url, timeout=4) as r:
                root = ET.fromstring(r.read())
            for action in root.findall(".//action"):
                if (action.attrib.get("ext") or "").lower() == ext_clean:
                    src = action.attrib.get("urlsrc", "")
                    if src:
                        return re.sub(r"^https?://[^/]+", PUBLIC_BASE, src)
        except Exception:
            continue
    return f"{PUBLIC_BASE}/browser/dist/cool.html?"

# ── A. DIRECT DOCUMENT API (PROTECTED BY X-IU-Vault-Key OR FLASK SESSION) ────────
@iu_vault_bp.route("/api/v1/vault/upload", methods=["POST"])
def api_vault_upload():
    _require_laptop_key_or_session()
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "missing file"}), 400
    folder = (request.form.get("folder_path") or "01_Finwise_Inbox").strip("/")
    if folder not in ALLOWED_FOLDERS:
        folder = "01_Finwise_Inbox"
    agent = (request.form.get("agent_username") or "admin").strip()
    raw_bytes = f.read()
    if not raw_bytes:
        return jsonify({"error": "empty file"}), 400

    sha = hashlib.sha256(raw_bytes).hexdigest()
    vault_id = f"VLT-{datetime.datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"
    _, orig_ext = os.path.splitext(f.filename)
    orig_ext = (orig_ext or ".pdf").lower()
    masked_label = _make_masked_label(f.filename, vault_id)
    mime_type = f.mimetype or mimetypes.guess_type(f.filename)[0] or "application/octet-stream"

    BLOB_DIR.mkdir(parents=True, exist_ok=True)
    blob_path = BLOB_DIR / f"{vault_id}{orig_ext}"
    blob_path.write_bytes(raw_bytes)

    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            INSERT INTO public.vault_index
              (vault_id, masked_label, folder_path, orig_ext, blob_path, mime_type, sha256_hash, size_bytes, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (vault_id, masked_label, folder, orig_ext, str(blob_path), mime_type, sha, len(raw_bytes), agent),
        )
        row = cur.fetchone()
    stub = _build_intelligence_stub(row)
    return jsonify({"ok": True, "vault_id": vault_id, "stub_filename": f"{os.path.splitext(masked_label)[0]}.intelligence", "stub": stub})

@iu_vault_bp.route("/api/v1/vault/stubs", methods=["GET"])
def api_vault_stubs():
    _require_laptop_key_or_session()
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM public.vault_index ORDER BY updated_at DESC LIMIT 500")
        rows = cur.fetchall()
    out = []
    for r in rows:
        stub = _build_intelligence_stub(r)
        out.append({
            "folder_path": r["folder_path"],
            "stub_filename": f"{os.path.splitext(r['masked_label'])[0]}.intelligence",
            "stub": stub,
        })
    return jsonify({"stubs": out})

@iu_vault_bp.route("/api/v1/vault/request", methods=["POST"])
def api_vault_request():
    _require_laptop_key_or_session()
    data = request.get_json(force=True)
    vault_id = data.get("vault_id", "")
    workstation = data.get("workstation", "unknown")
    agent = data.get("agent_username", "agent")
    action = data.get("action_type", "OPEN_STUDIO")

    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT value FROM public.system_config WHERE key = 'vault_require_approval'")
        cfg = cur.fetchone()
        req_approval = (cfg["value"] == "1") if cfg else True

        token = secrets.token_urlsafe(32)
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30)
        if not req_approval:
            cur.execute(
                """
                INSERT INTO public.vault_access_requests
                  (vault_id, workstation, agent_username, action_type, status, release_token, decided_by, expires_at)
                VALUES (%s, %s, %s, %s, 'APPROVED', %s, 'auto-policy', %s)
                RETURNING id, status, release_token
                """,
                (vault_id, workstation, agent, action, token, expires),
            )
        else:
            cur.execute(
                """
                INSERT INTO public.vault_access_requests
                  (vault_id, workstation, agent_username, action_type, status)
                VALUES (%s, %s, %s, %s, 'PENDING')
                RETURNING id, status, release_token
                """,
                (vault_id, workstation, agent, action),
            )
        row = cur.fetchone()
    return jsonify({"request_id": row["id"], "status": row["status"], "release_token": row["release_token"]})

@iu_vault_bp.route("/api/v1/vault/status/<int:req_id>", methods=["GET"])
def api_vault_status(req_id: int):
    _require_laptop_key_or_session()
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT id, status, release_token, vault_id FROM public.vault_access_requests WHERE id = %s", (req_id,))
        row = cur.fetchone()
    if not row:
        abort(404)
    return jsonify(dict(row))

# ── B. root_iu APPROVAL ENDPOINTS (AUTO-PROTECTED BY /api/v1/root GEOFENCE) ──────
@iu_vault_bp.route("/api/v1/root/vault/pending", methods=["GET"])
def api_root_vault_pending():
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT r.id, r.vault_id, r.workstation, r.agent_username, r.action_type,
                   v.masked_label, r.created_at
            FROM public.vault_access_requests r
            JOIN public.vault_index v ON v.vault_id = r.vault_id
            WHERE r.status = 'PENDING'
            ORDER BY r.created_at ASC
            """
        )
        rows = cur.fetchall()
    return jsonify([dict(r, created_at=r["created_at"].isoformat()) for r in rows])

@iu_vault_bp.route("/api/v1/root/vault/decide", methods=["POST"])
def api_root_vault_decide():
    data = request.get_json(force=True)
    req_id = int(data["request_id"])
    decision = data.get("decision", "DENIED").upper()
    decided_by = data.get("decided_by", "root_iu")
    token = secrets.token_urlsafe(32) if decision == "APPROVED" else None
    expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30) if decision == "APPROVED" else None
    with _db() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.vault_access_requests
            SET status = %s, release_token = %s, decided_by = %s, expires_at = %s
            WHERE id = %s
            """,
            (decision, token, decided_by, expires, req_id),
        )
    return jsonify({"ok": True, "request_id": req_id, "status": decision})

# ── C. WOPI HOST ENDPOINTS (TOKEN-AUTHENTICATED, ZERO LOCAL BYTES ON LAPTOP) ─────
def _validate_wopi_token(vault_id: str):
    token = request.args.get("access_token", "")
    if not token:
        abort(401)
    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT r.*, v.masked_label, v.blob_path, v.size_bytes, v.updated_at, v.orig_ext
            FROM public.vault_access_requests r
            JOIN public.vault_index v ON v.vault_id = r.vault_id
            WHERE r.vault_id = %s AND r.release_token = %s
              AND r.status = 'APPROVED' AND r.expires_at > NOW()
            """,
            (vault_id, token),
        )
        row = cur.fetchone()
    if not row:
        abort(403)
    return row

@iu_vault_bp.route("/wopi/files/<vault_id>", methods=["GET"])
def wopi_check_file_info(vault_id: str):
    row = _validate_wopi_token(vault_id)
    blob = Path(row["blob_path"])
    size = blob.stat().st_size if blob.exists() else int(row["size_bytes"])
    sast_now = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M SAST")
    watermark = f"IU ZERO-LEAK | {row['agent_username']} | {row['workstation']} | {sast_now}"

    return jsonify({
        "BaseFileName": row["masked_label"],
        "OwnerId": "root_iu",
        "Size": size,
        "UserId": row["agent_username"],
        "UserFriendlyName": f"{row['agent_username']} ({row['workstation']})",
        "Version": row["updated_at"].isoformat(),
        "UserCanWrite": row["orig_ext"] in (".docx", ".xlsx", ".odt", ".ods", ".pptx", ".csv", ".txt"),
        "SupportsUpdate": True,
        "DisablePrint": True,
        "HidePrintOption": True,
        "DisableExport": True,
        "HideExportOption": True,
        "DisableCopy": True,
        "HideRepairOption": True,
        "WatermarkText": watermark,
    })

@iu_vault_bp.route("/wopi/files/<vault_id>/contents", methods=["GET", "POST"])
def wopi_file_contents(vault_id: str):
    row = _validate_wopi_token(vault_id)
    blob = Path(row["blob_path"])
    if request.method == "GET":
        if not blob.exists():
            abort(404)
        return Response(blob.read_bytes(), mimetype="application/octet-stream")

    new_bytes = request.get_data()
    blob.write_bytes(new_bytes)
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    with _db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE public.vault_index SET sha256_hash = %s, size_bytes = %s, updated_at = NOW() WHERE vault_id = %s",
            (new_sha, len(new_bytes), vault_id),
        )
    return jsonify({"LastModifiedTime": datetime.datetime.now(datetime.timezone.utc).isoformat()})

STUDIO_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>IU Document Studio — {{ label }}</title>
  <style>
    html, body { margin:0; padding:0; width:100%; height:100%; background:#060b14; color:#e2e8f0; font-family:system-ui,sans-serif; overflow:hidden; }
    #iu-bar { height:40px; background:#0f172a; border-bottom:1px solid #1e293b; display:flex; align-items:center; justify-content:space-between; padding:0 14px; font-size:13px; }
    .iu-badge { color:#38bdf8; font-weight:700; letter-spacing:0.06em; }
    .iu-pill { background:#022c22; color:#34d399; border:1px solid #065f46; padding:2px 8px; border-radius:999px; font-size:11px; }
    iframe { width:100%; height:calc(100% - 40px); border:none; display:block; background:#0b1120; }
  </style>
</head>
<body>
  <div id="iu-bar">
    <div><span class="iu-badge">⚡ IU DOCUMENT STUDIO</span> &nbsp;|&nbsp; {{ label }}</div>
    <div class="iu-pill">🔒 ZERO-LEAK STREAM · PRINT/DOWNLOAD BLOCKED</div>
  </div>
  <form id="wopi_form" action="{{ action_url }}" method="post" target="iu_studio_frame">
    <input name="access_token" value="{{ token }}" type="hidden" />
    <input name="ui_defaults" value="UIMode=notebookbar;DarkTheme=true;" type="hidden" />
    <input name="css_variables" value="--color-primary=#38bdf8;--color-primary-dark=#0284c7;--color-main-background=#0b1120;--color-background-dark=#0f172a;--color-background-lighter=#1e293b;--color-canvas=#060b14;" type="hidden" />
  </form>
  <iframe name="iu_studio_frame" allowfullscreen></iframe>
  <script>document.getElementById('wopi_form').submit();</script>
</body>
</html>"""

@iu_vault_bp.route("/vault/studio/<vault_id>", methods=["GET"])
def vault_studio_view(vault_id: str):
    row = _validate_wopi_token(vault_id)
    token = request.args.get("access_token", "")
    wopi_src = quote(f"{PUBLIC_BASE}/wopi/files/{vault_id}", safe="")
    base_action = _get_collabora_action_url(row["orig_ext"])
    sep = "&" if "?" in base_action else "?"
    action_url = f"{base_action}{sep}WOPISrc={wopi_src}"
    return render_template_string(STUDIO_HTML, label=row["masked_label"], action_url=action_url, token=token)


@iu_vault_bp.route("/api/v1/root/vault/gate", methods=["GET", "POST"])
def api_root_vault_gate():
    if request.method == "POST":
        data = request.get_json(force=True) or {}
        enabled = bool(data.get("require_approval"))
        val = "1" if enabled else "0"
        with _db() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.system_config (key, value, updated_at)
                VALUES ('vault_require_approval', %s, NOW())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                """,
                (val,),
            )
        return jsonify({"ok": True, "require_approval": enabled, "value": val})

    with _db() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT value FROM public.system_config WHERE key = 'vault_require_approval'")
        row = cur.fetchone()
    val = row["value"] if row else "1"
    return jsonify({"require_approval": val == "1", "value": val})
