#!/opt/corepoint_crm/crm_env/bin/python
"""Ensure 'Unread' folder exists and move UNSEEN INBOX messages into it."""
import imaplib, json, os, sys

os.chdir("/opt/corepoint_crm")
sys.path.insert(0, "/opt/corepoint_crm")
try:
    from dotenv import load_dotenv
    load_dotenv("/opt/corepoint_crm/.env")
except Exception:
    pass

from app import app, SystemConfig
import iu_mail_vault as v

IMAP_HOST = os.getenv("IU_IMAP_HOST", "cp75.domains.co.za")
IMAP_PORT = int(os.getenv("IU_IMAP_PORT", "993"))
TARGET_FOLDER = os.getenv("IU_UNREAD_FOLDER", "INBOX.Unread")
DRY_RUN = "--apply" not in sys.argv

def run():
    with app.app_context():
        reg_key = getattr(v, "REGISTRY_CFG_KEY", None) or getattr(v, "MAIL_REGISTRY_KEY", None)
        raw = SystemConfig.get_all_dict().get(reg_key)
        items = json.loads(raw) if raw else []
        for rec in items:
            em = (rec.get("email") or "").strip().lower()
            enc = rec.get("password_enc")
            if not em or not enc:
                continue
            try:
                pw = v.decrypt_secret(enc)
                M = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=15)
                M.login(em, pw)
                typ, folders = M.list()
                names = [f.decode(errors="ignore") for f in (folders or [])]
                if not any(TARGET_FOLDER in n for n in names) and not DRY_RUN:
                    M.create(TARGET_FOLDER)
                M.select("INBOX")
                typ, data = M.uid("SEARCH", None, "UNSEEN")
                uids = (data[0] or b"").split() if typ == "OK" and data else []
                print(f"[{'DRY' if DRY_RUN else 'MOVE'}] {em}: {len(uids)} unread in INBOX -> {TARGET_FOLDER}")
                if not DRY_RUN and uids:
                    for uid in uids:
                        M.uid("COPY", uid, TARGET_FOLDER)
                        M.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                    M.expunge()
                M.logout()
            except Exception as e:
                print(f"[SKIP] {em}: {e}")

if __name__ == "__main__":
    run()
