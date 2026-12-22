"""i - mail - u: Fernet mailbox vault, role/user matrix, IMAP tester & SnappyMail SSO bridge."""
from __future__ import annotations

import hashlib
import imaplib
import json
import os
import re
import secrets
import ssl
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from flask import Response, jsonify, redirect, request

VAULT_KEY_PATH = Path("/etc/iu-mail/vault.key")
BRIDGE_DIR = Path("/opt/iu-mail/snappymail/_data_/_default_/iumail_bridge")
SNAPPY_UID = 82
SNAPPY_GID = 82
SNAPPY_PUBLIC_URL = "https://cps-cws.intellisored.com/mail/"
TOKEN_TTL_SECONDS = 60

ALLOWED_DOMAINS = {
    "corepointsa.co.za": "CPS",
    "clearwaysa.co.za": "CWS",
    "kdebt.co.za": "KDB",
}

REGISTRY_CFG_KEY = "iumail_registry"
ASSIGN_CFG_KEY = "iumail_assignments"
POLICY_CFG_KEY = "iumail_policy"

DEFAULT_POLICY = {
    "enforce_allowlist": True,
    "block_manual_login": True,
}

SEED_MAILBOXES: list[dict[str, Any]] = [
    # CorePoint Solutions (@corepointsa.co.za) — 14
    {"email": "nazeefah@corepointsa.co.za", "display_name": "Nazeefah Marney", "is_shared": False},
    {"email": "saafiyah@corepointsa.co.za", "display_name": "Saafiyah Abrahams", "is_shared": False},
    {"email": "aneeqa@corepointsa.co.za", "display_name": "Aneeqah Johnson", "is_shared": False},
    {"email": "admin@corepointsa.co.za", "display_name": "CorePoint Admin", "is_shared": True},
    {"email": "bulk@corepointsa.co.za", "display_name": "CorePoint Bulk", "is_shared": True},
    {"email": "cob@corepointsa.co.za", "display_name": "CorePoint COB", "is_shared": True},
    {"email": "defaults@corepointsa.co.za", "display_name": "CorePoint Defaults", "is_shared": True},
    {"email": "enquiries@corepointsa.co.za", "display_name": "CorePoint Enquiries", "is_shared": True},
    {"email": "info@corepointsa.co.za", "display_name": "CorePoint Info", "is_shared": True},
    {"email": "legal@corepointsa.co.za", "display_name": "CorePoint Legal", "is_shared": True},
    {"email": "proposals@corepointsa.co.za", "display_name": "CorePoint Proposals", "is_shared": True},
    {"email": "queries@corepointsa.co.za", "display_name": "CorePoint Queries", "is_shared": True},
    {"email": "restructure@corepointsa.co.za", "display_name": "CorePoint Restructure", "is_shared": True},
    {"email": "terminations@corepointsa.co.za", "display_name": "CorePoint Terminations", "is_shared": True},
    # ClearWay Solutions (@clearwaysa.co.za) — 7
    {"email": "leethan@clearwaysa.co.za", "display_name": "Leethan Dlablehleli", "is_shared": False},
    {"email": "fadia@clearwaysa.co.za", "display_name": "Fadia Sassman", "is_shared": False},
    {"email": "taryn@clearwaysa.co.za", "display_name": "Taryn Robyn Bloys", "is_shared": False},
    {"email": "nazeefah@clearwaysa.co.za", "display_name": "Nazeefah Marney", "is_shared": False},
    {"email": "admin@clearwaysa.co.za", "display_name": "ClearWay Admin", "is_shared": True},
    {"email": "prescriptions@clearwaysa.co.za", "display_name": "ClearWay Prescriptions", "is_shared": True},
    {"email": "queries@clearwaysa.co.za", "display_name": "ClearWay Queries", "is_shared": True},
]

SEED_USER_ASSIGNMENTS: dict[str, dict[str, Any]] = {
    "leethan.admin.cw01": {
        "primary": "leethan@clearwaysa.co.za",
        "mailboxes": [
            "leethan@clearwaysa.co.za",
            "admin@clearwaysa.co.za",
            "prescriptions@clearwaysa.co.za",
            "queries@clearwaysa.co.za",
        ],
    },
    "fadia.admin.cw03": {
        "primary": "fadia@clearwaysa.co.za",
        "mailboxes": [
            "fadia@clearwaysa.co.za",
            "admin@clearwaysa.co.za",
            "queries@clearwaysa.co.za",
        ],
    },
    "taryn.admin.cw02": {
        "primary": "taryn@clearwaysa.co.za",
        "mailboxes": [
            "taryn@clearwaysa.co.za",
            "queries@clearwaysa.co.za",
        ],
    },
    "nazeefah.adminmgr.cp01": {
        "primary": "nazeefah@corepointsa.co.za",
        "mailboxes": [
            "nazeefah@corepointsa.co.za",
            "nazeefah@clearwaysa.co.za",
            "admin@corepointsa.co.za",
            "bulk@corepointsa.co.za",
            "defaults@corepointsa.co.za",
            "enquiries@corepointsa.co.za",
            "info@corepointsa.co.za",
            "legal@corepointsa.co.za",
            "proposals@corepointsa.co.za",
            "queries@corepointsa.co.za",
            "restructure@corepointsa.co.za",
            "terminations@corepointsa.co.za",
            "cob@corepointsa.co.za",
            "admin@clearwaysa.co.za",
        ],
    },
    "saafiyah.crm1.cp01": {
        "primary": "saafiyah@corepointsa.co.za",
        "mailboxes": [
            "saafiyah@corepointsa.co.za",
            "queries@corepointsa.co.za",
            "cob@corepointsa.co.za",
        ],
    },
    "aneeqah.crm3.cp01": {
        "primary": "aneeqa@corepointsa.co.za",
        "mailboxes": [
            "aneeqa@corepointsa.co.za",
            "proposals@corepointsa.co.za",
            "cob@corepointsa.co.za",
        ],
    },
}

_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@([a-z0-9.-]+\.[a-z]{2,})$")


def _get_fernet() -> Fernet:
    key = VAULT_KEY_PATH.read_bytes().strip()
    return Fernet(key)


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, OSError):
        return ""


def _norm_email(raw: str) -> str:
    return (raw or "").strip().lower()


def _domain_of(email: str) -> str:
    parts = email.split("@", 1)
    return parts[1].lower() if len(parts) == 2 else ""


def _load_json_cfg(SystemConfig, key: str, default: Any) -> Any:
    raw = SystemConfig.get_all_dict().get(key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _empty_assignments() -> dict[str, dict[str, Any]]:
    return {"CAMPAIGN": {}, "ROLE": {}, "USER": {}}


def _sanitize_registry(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in sorted(items, key=lambda r: ({"CPS": 0, "CWS": 1, "KDB": 2}.get(r.get("brand"), 9), r.get("email", ""))):
        out.append({
            "email": row.get("email", ""),
            "domain": row.get("domain", ""),
            "brand": row.get("brand", ""),
            "display_name": row.get("display_name", ""),
            "is_shared": bool(row.get("is_shared", False)),
            "has_password": bool(row.get("enc_password")),
            "signature_html": row.get("signature_html", ""),
            "last_probe_status": row.get("last_probe_status", "UNSET"),
            "last_probe_msg": row.get("last_probe_msg", ""),
            "last_probe_at": row.get("last_probe_at", ""),
        })
    return out


def ensure_seeded(SystemConfig, db) -> None:
    reg = _load_json_cfg(SystemConfig, REGISTRY_CFG_KEY, None)
    if not isinstance(reg, list) or not reg:
        seeded = []
        for s in SEED_MAILBOXES:
            em = _norm_email(s["email"])
            dom = _domain_of(em)
            seeded.append({
                "email": em,
                "domain": dom,
                "brand": ALLOWED_DOMAINS[dom],
                "display_name": s["display_name"],
                "is_shared": bool(s["is_shared"]),
                "enc_password": "",
                "signature_html": "",
                "last_probe_status": "UNSET",
                "last_probe_msg": "Password not set yet",
                "last_probe_at": "",
            })
        SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(seeded))

    assigns = _load_json_cfg(SystemConfig, ASSIGN_CFG_KEY, None)
    if not isinstance(assigns, dict):
        assigns = _empty_assignments()
        assigns["USER"] = dict(SEED_USER_ASSIGNMENTS)
        SystemConfig.set_val(ASSIGN_CFG_KEY, json.dumps(assigns))

    policy = _load_json_cfg(SystemConfig, POLICY_CFG_KEY, None)
    if not isinstance(policy, dict):
        SystemConfig.set_val(POLICY_CFG_KEY, json.dumps(DEFAULT_POLICY))

    db.session.commit()


def _resolve_assignment(user, assigns: dict[str, dict[str, Any]], valid_emails: set[str]) -> tuple[str, list[str], str]:
    """Returns (primary_email, mailboxes_list, source_label)."""
    uname = getattr(user, "username", "") or ""
    role = getattr(user, "role", "") or ""
    scope = getattr(user, "entity_scope", "") or "CPS"
    if scope not in ("CPS", "CWS"):
        scope = "CPS"

    for lvl, key in (("USER", uname), ("ROLE", role), ("CAMPAIGN", scope)):
        entry = (assigns.get(lvl) or {}).get(key)
        if not isinstance(entry, dict):
            continue
        mbs = [_norm_email(e) for e in (entry.get("mailboxes") or []) if _norm_email(e) in valid_emails]
        mbs = list(dict.fromkeys(mbs))
        if mbs:
            prim = _norm_email(entry.get("primary") or "")
            if prim not in mbs:
                prim = mbs[0]
            return prim, mbs, f"{lvl}:{key}"
    return "", [], "NONE"


def _prune_expired_tokens() -> None:
    if not BRIDGE_DIR.is_dir():
        return
    now = time.time()
    for p in BRIDGE_DIR.glob("sso_*.json"):
        try:
            if now - p.stat().st_mtime > TOKEN_TTL_SECONDS + 30:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def _write_bridge_json(filename: str, payload: dict[str, Any]) -> None:
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    target = BRIDGE_DIR / filename
    tmp = BRIDGE_DIR / f".{filename}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    try:
        os.chown(str(tmp), SNAPPY_UID, SNAPPY_GID)
    except OSError:
        pass
    os.replace(str(tmp), str(target))


def _notice_html(title: str, detail: str, status: int = 403) -> Response:
    safe_t = (title or "").replace("<", "&lt;").replace(">", "&gt;")
    safe_d = (detail or "").replace("<", "&lt;").replace(">", "&gt;")
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>I-mail-U</title>
<style>
body{{background:#020612;color:#e2e8f0;font-family:Inter,system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;}}
.card{{max-width:520px;background:#071022;border:1px solid rgba(0,136,255,0.45);border-radius:12px;padding:28px 30px;box-shadow:0 0 32px rgba(0,136,255,0.18);}}
h1{{margin:0 0 10px;font-size:18px;color:#38bdf8;letter-spacing:0.6px;}}
p{{margin:0 0 14px;font-size:13.5px;line-height:1.55;color:#cbd5e1;}}
.tag{{display:inline-block;padding:3px 9px;border-radius:5px;font-size:11px;font-weight:800;background:rgba(245,158,11,0.15);color:#fbbf24;border:1px solid rgba(245,158,11,0.4);}}
</style></head><body><div class="card">
<h1>✉ <span style="color:#ff1a4a;font-weight:900;">I-</span><span style="color:#f8fafc;">mail</span><span style="color:#ff1a4a;font-weight:900;">-U</span> &middot; {safe_t}</h1>
<p>{safe_d}</p>
<span class="tag">Managed by CorePoint Root Matrix (root_iu)</span>
</div></body></html>"""
    return Response(html, status=status, mimetype="text/html")


def register_mail_routes(
    app,
    db,
    SystemConfig,
    User,
    get_current_user,
    resolve_effective_style,
    log_audit,
) -> None:
    def _require_root():
        u = get_current_user()
        if not u or u.username != "root_iu":
            return None
        return u

    def _get_reg() -> list[dict[str, Any]]:
        reg = _load_json_cfg(SystemConfig, REGISTRY_CFG_KEY, [])
        return reg if isinstance(reg, list) else []

    def _get_assigns() -> dict[str, dict[str, Any]]:
        a = _load_json_cfg(SystemConfig, ASSIGN_CFG_KEY, _empty_assignments())
        if not isinstance(a, dict):
            return _empty_assignments()
        for k in ("CAMPAIGN", "ROLE", "USER"):
            a.setdefault(k, {})
        return a

    def _get_policy() -> dict[str, Any]:
        p = _load_json_cfg(SystemConfig, POLICY_CFG_KEY, DEFAULT_POLICY)
        out = dict(DEFAULT_POLICY)
        if isinstance(p, dict):
            out.update(p)
        return out

    def _bridge_health() -> dict[str, Any]:
        plugin_dir = BRIDGE_DIR.parent / "plugins" / "iu-sso-matrix"
        return {
            "vault_key_present": VAULT_KEY_PATH.is_file(),
            "bridge_dir_writable": BRIDGE_DIR.is_dir() and os.access(BRIDGE_DIR, os.W_OK),
            "plugin_installed": (plugin_dir / "index.php").is_file(),
        }

    def _mint_launch_for_user(user) -> tuple[bool, dict[str, Any], int]:
        cfg = SystemConfig.get_all_dict()
        eff = resolve_effective_style(user, cfg)
        if str(eff.get("gateways_enabled", "1")) != "1" or str(eff.get("gw_outlook", "1")) != "1":
            return False, {"error": "i - mail - u access is disabled for your role/user in the permission matrix."}, 403

        reg = _get_reg()
        reg_map = {_norm_email(r.get("email", "")): r for r in reg if r.get("email")}
        assigns = _get_assigns()
        if (user.username or "").strip().lower() == "root_iu":
            mbs = sorted(reg_map.keys())
            primary = mbs[0] if mbs else ""
            source = "root_iu_all"
        else:
            primary, mbs, source = _resolve_assignment(user, assigns, set(reg_map.keys()))
        if not mbs:
            return False, {"error": f"No mailboxes assigned to @{user.username} yet. Ask root_iu to assign CPS/CWS mailboxes."}, 403

        ready_boxes: list[dict[str, str]] = []
        missing_pw: list[str] = []
        for em in mbs:
            rec = reg_map[em]
            pw = decrypt_secret(rec.get("enc_password") or "")
            if not pw:
                missing_pw.append(em)
                continue
            ready_boxes.append({
                "email": em,
                "domain": rec.get("domain") or _domain_of(em),
                "brand": rec.get("brand") or ALLOWED_DOMAINS.get(_domain_of(em), ""),
                "password": pw,
                "display_name": rec.get("display_name") or user.full_name or em,
                "signature_html": rec.get("signature_html") or "",
            })

        if not ready_boxes:
            return False, {
                "error": f"Mailboxes are assigned to @{user.username}, but none have passwords saved in the root_iu vault yet ({', '.join(missing_pw[:4])}{'...' if len(missing_pw)>4 else ''}).",
                "missing_passwords": missing_pw,
            }, 409

        ready_emails = [b["email"] for b in ready_boxes]
        if primary not in ready_emails:
            primary = ready_emails[0]

        _prune_expired_tokens()
        token = secrets.token_urlsafe(32)
        tok_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        now = int(time.time())
        policy = _get_policy()
        payload = {
            "crm_username": user.username,
            "crm_full_name": user.full_name or user.username,
            "crm_role": user.role,
            "source": source,
            "primary": primary,
            "mailboxes": ready_boxes,
            "missing_passwords": missing_pw,
            "enforce_allowlist": False if (user.username or "").strip().lower() == "root_iu" else bool(policy.get("enforce_allowlist", True)),
            "issued_at": now,
            "expires_at": now + TOKEN_TTL_SECONDS,
        }
        _write_bridge_json(f"sso_{tok_hash}.json", payload)
        log_audit(user.id, user.role, "IMAILU_LAUNCH_TOKEN", details=f"Minted i - mail - u SSO token for @{user.username} ({len(ready_boxes)} ready, {len(missing_pw)} missing pw, primary={primary})")
        return True, {
            "launch_url": f"{SNAPPY_PUBLIC_URL}?iu_sso={token}",
            "username": user.username,
            "primary": primary,
            "ready_count": len(ready_boxes),
            "missing_passwords": missing_pw,
            "expires_in": TOKEN_TTL_SECONDS,
        }, 200

    # --- ROOT API: FULL STATE ---
    @app.route("/api/v1/root/mail/state", methods=["GET"])
    def api_root_mail_state() -> Any:
        if not _require_root():
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        reg = _get_reg()
        assigns = _get_assigns()
        scope = (request.args.get("scope") or "ROLE").upper()
        target = (request.args.get("target") or "").strip()

        target_info: dict[str, Any] = {"scope": scope, "target": target, "override": False, "primary": "", "mailboxes": [], "inherited_from": "", "inherited_primary": "", "inherited_mailboxes": []}
        valid_emails = {_norm_email(r.get("email", "")) for r in reg}
        if scope in ("CAMPAIGN", "ROLE", "USER") and target:
            entry = (assigns.get(scope) or {}).get(target)
            if isinstance(entry, dict):
                mbs = [e for e in (_norm_email(x) for x in entry.get("mailboxes", [])) if e in valid_emails]
                prim = _norm_email(entry.get("primary") or "")
                target_info["override"] = True
                target_info["mailboxes"] = mbs
                target_info["primary"] = prim if prim in mbs else (mbs[0] if mbs else "")
            if scope == "USER":
                u_obj = User.query.filter_by(username=target).first()
                if u_obj:
                    inh_assigns = {"CAMPAIGN": assigns.get("CAMPAIGN", {}), "ROLE": assigns.get("ROLE", {}), "USER": {}}
                    iprim, imbs, isrc = _resolve_assignment(u_obj, inh_assigns, valid_emails)
                    target_info["inherited_from"] = isrc
                    target_info["inherited_primary"] = iprim
                    target_info["inherited_mailboxes"] = imbs

        # Count how many assignments reference each mailbox
        usage: dict[str, list[str]] = {}
        for lvl in ("CAMPAIGN", "ROLE", "USER"):
            for k, v in (assigns.get(lvl) or {}).items():
                if isinstance(v, dict):
                    for em in v.get("mailboxes") or []:
                        usage.setdefault(_norm_email(em), []).append(f"{lvl}:{k}")

        sanitized = _sanitize_registry(reg)
        for row in sanitized:
            row["assigned_to"] = usage.get(row["email"], [])

        return jsonify({
            "success": True,
            "mailboxes": sanitized,
            "target_assignment": target_info,
            "policy": _get_policy(),
            "health": _bridge_health(),
            "assignments_summary": {
                lvl: {k: len(v.get("mailboxes", [])) for k, v in (assigns.get(lvl) or {}).items() if isinstance(v, dict)}
                for lvl in ("CAMPAIGN", "ROLE", "USER")
            },
        })

    # --- ROOT API: SAVE ASSIGNMENT FOR CAMPAIGN / ROLE / USER ---
    @app.route("/api/v1/root/mail/assign", methods=["POST"])
    def api_root_mail_assign() -> Any:
        root_u = _require_root()
        if not root_u:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        data = request.get_json(silent=True) or {}
        scope = (data.get("scope") or "").strip().upper()
        target = (data.get("target") or "").strip()
        if scope not in ("CAMPAIGN", "ROLE", "USER") or not target:
            return jsonify({"success": False, "error": "Valid scope and target required."}), 400

        override = bool(data.get("override", True))
        reg = _get_reg()
        valid_emails = {_norm_email(r.get("email", "")) for r in reg}
        assigns = _get_assigns()

        if not override:
            assigns.setdefault(scope, {}).pop(target, None)
            SystemConfig.set_val(ASSIGN_CFG_KEY, json.dumps(assigns))
            db.session.commit()
            log_audit(root_u.id, "ROOT", "IMAILU_CLEAR_ASSIGN", details=f"Cleared mailbox override for {scope}:{target}")
            return jsonify({"success": True, "message": f"Cleared mailbox override for {scope}:{target} (now inherits)."})

        mbs = list(dict.fromkeys([_norm_email(x) for x in (data.get("mailboxes") or []) if _norm_email(x) in valid_emails]))
        primary = _norm_email(data.get("primary") or "")
        if mbs and primary not in mbs:
            primary = mbs[0]
        if not mbs:
            primary = ""

        assigns.setdefault(scope, {})[target] = {"primary": primary, "mailboxes": mbs}
        SystemConfig.set_val(ASSIGN_CFG_KEY, json.dumps(assigns))
        db.session.commit()
        log_audit(root_u.id, "ROOT", "IMAILU_SAVE_ASSIGN", details=f"Saved {len(mbs)} mailbox(es) for {scope}:{target} (primary={primary or 'none'})")
        return jsonify({"success": True, "primary": primary, "count": len(mbs), "message": f"Saved {len(mbs)} mailbox(es) for {scope}:{target}."})

    # --- ROOT API: ADD / UPDATE / DELETE MAILBOX ---
    @app.route("/api/v1/root/mail/mailbox/manage", methods=["POST"])
    def api_root_mail_manage() -> Any:
        root_u = _require_root()
        if not root_u:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        data = request.get_json(silent=True) or {}
        action = (data.get("action") or "").strip().lower()
        email = _norm_email(data.get("email") or "")
        reg = _get_reg()

        if action == "add":
            m = _EMAIL_RE.match(email)
            if not m:
                return jsonify({"success": False, "error": "Valid email address required."}), 400
            dom = m.group(1)
            if dom not in ALLOWED_DOMAINS:
                return jsonify({"success": False, "error": f"Domain must be one of: {', '.join(sorted(ALLOWED_DOMAINS))}"}), 400
            if any(_norm_email(r.get("email", "")) == email for r in reg):
                return jsonify({"success": False, "error": f"{email} already exists in registry."}), 409
            pw = data.get("password") or ""
            reg.append({
                "email": email,
                "domain": dom,
                "brand": ALLOWED_DOMAINS[dom],
                "display_name": (data.get("display_name") or email.split("@")[0].title()).strip(),
                "is_shared": bool(data.get("is_shared", False)),
                "enc_password": encrypt_secret(pw) if pw else "",
                "signature_html": (data.get("signature_html") or "").strip(),
                "last_probe_status": "PENDING" if pw else "UNSET",
                "last_probe_msg": "Saved (not tested yet)" if pw else "Password not set yet",
                "last_probe_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC") if pw else "",
            })
            SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(reg))
            db.session.commit()
            log_audit(root_u.id, "ROOT", "IMAILU_ADD_MAILBOX", details=f"Added mailbox {email}")
            return jsonify({"success": True, "message": f"Added {email}."})

        if action == "update_meta":
            for r in reg:
                if _norm_email(r.get("email", "")) == email:
                    if "display_name" in data:
                        r["display_name"] = str(data.get("display_name") or "").strip()
                    if "signature_html" in data:
                        r["signature_html"] = str(data.get("signature_html") or "")
                    if "is_shared" in data:
                        r["is_shared"] = bool(data.get("is_shared"))
                    SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(reg))
                    db.session.commit()
                    log_audit(root_u.id, "ROOT", "IMAILU_UPDATE_MAILBOX", details=f"Updated metadata/signature for {email}")
                    return jsonify({"success": True, "message": f"Updated {email}."})
            return jsonify({"success": False, "error": "Mailbox not found."}), 404

        if action == "delete":
            new_reg = [r for r in reg if _norm_email(r.get("email", "")) != email]
            if len(new_reg) == len(reg):
                return jsonify({"success": False, "error": "Mailbox not found."}), 404
            assigns = _get_assigns()
            for lvl in ("CAMPAIGN", "ROLE", "USER"):
                for k, v in list((assigns.get(lvl) or {}).items()):
                    if isinstance(v, dict):
                        mbs = [e for e in v.get("mailboxes", []) if _norm_email(e) != email]
                        v["mailboxes"] = mbs
                        if _norm_email(v.get("primary") or "") == email:
                            v["primary"] = mbs[0] if mbs else ""
            SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(new_reg))
            SystemConfig.set_val(ASSIGN_CFG_KEY, json.dumps(assigns))
            db.session.commit()
            log_audit(root_u.id, "ROOT", "IMAILU_DELETE_MAILBOX", details=f"Removed mailbox {email}")
            return jsonify({"success": True, "message": f"Removed {email}."})

        return jsonify({"success": False, "error": "Invalid action."}), 400

    # --- ROOT API: SET / ROTATE PASSWORD (WRITE-ONLY FERNET) ---
    @app.route("/api/v1/root/mail/mailbox/set-password", methods=["POST"])
    def api_root_mail_set_pw() -> Any:
        root_u = _require_root()
        if not root_u:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        data = request.get_json(silent=True) or {}
        email = _norm_email(data.get("email") or "")
        password = data.get("password") or ""
        if not email or not password:
            return jsonify({"success": False, "error": "Email and password required."}), 400
        reg = _get_reg()
        for r in reg:
            if _norm_email(r.get("email", "")) == email:
                r["enc_password"] = encrypt_secret(password)
                r["last_probe_status"] = "PENDING"
                r["last_probe_msg"] = "Password updated (click Test IMAP)"
                r["last_probe_at"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
                SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(reg))
                db.session.commit()
                log_audit(root_u.id, "ROOT", "IMAILU_SET_PASSWORD", details=f"Updated encrypted password for {email}")
                return jsonify({"success": True, "message": f"Encrypted password saved for {email}."})
        return jsonify({"success": False, "error": "Mailbox not found."}), 404

    # --- ROOT API: SINGLE-MAILBOX IMAP 993 TEST (AVOIDS cPHulk BURSTS) ---
    @app.route("/api/v1/root/mail/mailbox/test-imap", methods=["POST"])
    def api_root_mail_test_imap() -> Any:
        root_u = _require_root()
        if not root_u:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        data = request.get_json(silent=True) or {}
        email = _norm_email(data.get("email") or "")
        reg = _get_reg()
        rec = next((r for r in reg if _norm_email(r.get("email", "")) == email), None)
        if not rec:
            return jsonify({"success": False, "error": "Mailbox not found."}), 404

        pw = decrypt_secret(rec.get("enc_password") or "")
        if not pw:
            return jsonify({"success": False, "status": "UNSET", "error": "No password saved yet."}), 400

        dom = _domain_of(email)
        if dom not in ALLOWED_DOMAINS:
            return jsonify({"success": False, "error": "Domain not allowed."}), 400

        host = f"mail.{dom}"
        status = "FAIL"
        msg = ""
        folders_sample: list[str] = []
        ctx = ssl.create_default_context()
        try:
            M = imaplib.IMAP4_SSL(host, 993, ssl_context=ctx, timeout=8)
            try:
                M.login(email, pw)
                typ, flist = M.list()
                if typ == "OK" and flist:
                    for raw_f in flist[:12]:
                        dec = raw_f.decode("utf-8", errors="ignore")
                        folders_sample.append(dec.split('"')[-2] if '"' in dec else dec.strip())
                M.logout()
                status = "OK"
                msg = f"IMAP 993 OK ({len(folders_sample)} folders)"
            except imaplib.IMAP4.error:
                status = "AUTH_FAIL"
                msg = "IMAP login rejected (check mailbox spelling or password)"
            finally:
                try:
                    M.shutdown()
                except Exception:
                    pass
        except Exception as e:
            status = "CONN_ERR"
            msg = f"Connection/TLS error: {type(e).__name__}"

        rec["last_probe_status"] = status
        rec["last_probe_msg"] = msg
        rec["last_probe_at"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
        SystemConfig.set_val(REGISTRY_CFG_KEY, json.dumps(reg))
        db.session.commit()
        log_audit(root_u.id, "ROOT", "IMAILU_TEST_IMAP", details=f"IMAP test {email}: {status}")
        return jsonify({"success": status == "OK", "status": status, "message": msg, "folders": folders_sample, "tested_at": rec["last_probe_at"]})

    # --- ROOT API: SAVE POLICY ---
    @app.route("/api/v1/root/mail/policy", methods=["POST"])
    def api_root_mail_policy() -> Any:
        root_u = _require_root()
        if not root_u:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        data = request.get_json(silent=True) or {}
        policy = {
            "enforce_allowlist": bool(data.get("enforce_allowlist", True)),
            "block_manual_login": bool(data.get("block_manual_login", True)),
        }
        SystemConfig.set_val(POLICY_CFG_KEY, json.dumps(policy))
        db.session.commit()
        _write_bridge_json("policy.json", policy)
        log_audit(root_u.id, "ROOT", "IMAILU_POLICY_UPDATE", details=json.dumps(policy))
        return jsonify({"success": True, "policy": policy, "message": "Mail security policy saved."})

    # --- AUTHENTICATED USER API: STATUS FOR iu_browser.py ---
    @app.route("/api/v1/mail/my-status", methods=["GET"])
    def api_mail_my_status() -> Any:
        user = get_current_user()
        if not user:
            return jsonify({"success": False, "error": "Not logged in"}), 401
        cfg = SystemConfig.get_all_dict()
        eff = resolve_effective_style(user, cfg)
        allowed = str(eff.get("gateways_enabled", "1")) == "1" and str(eff.get("gw_outlook", "1")) == "1"
        reg = _get_reg()
        reg_map = {_norm_email(r.get("email", "")): r for r in reg if r.get("email")}
        primary, mbs, source = _resolve_assignment(user, _get_assigns(), set(reg_map.keys()))
        ready = sum(1 for e in mbs if reg_map.get(e, {}).get("enc_password"))
        return jsonify({
            "success": True,
            "username": user.username,
            "allowed": allowed,
            "assigned_count": len(mbs),
            "ready_count": ready,
            "primary": primary,
            "source": source,
        })

    # --- AUTHENTICATED USER API: MINT ONE-TIME LAUNCH URL (FOR iu_browser.py -> Chrome 159) ---
    @app.route("/api/v1/mail/launch-token", methods=["POST"])
    def api_mail_launch_token() -> Any:
        user = get_current_user()
        if not user:
            return jsonify({"success": False, "error": "Not logged in"}), 401
        ok, body, code = _mint_launch_for_user(user)
        return jsonify({"success": ok, **body}), code

    # --- AUTHENTICATED USER ROUTE: CRM SIDEBAR "I - MAIL - U" REDIRECT ---
    @app.route("/mail-launch", methods=["GET"])
    def mail_launch_redirect() -> Any:
        user = get_current_user()
        if not user:
            return redirect("/login")
        ok, body, code = _mint_launch_for_user(user)
        if not ok:
            return _notice_html("Access Pending", body.get("error", "Mail launch unavailable."), status=code)
        return redirect(body["launch_url"])

    # --- AUTHENTICATED USER API: REVOKE MAIL SESSION ON LOGOUT / LOCK ---
    @app.route("/api/v1/mail/logout-session", methods=["POST"])
    def api_mail_logout_session() -> Any:
        user = get_current_user()
        if not user:
            return jsonify({"success": False}), 401
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", user.username)
        _write_bridge_json(f"revoke_{safe}.json", {"crm_username": user.username, "revoked_at": int(time.time())})
        return jsonify({"success": True})
