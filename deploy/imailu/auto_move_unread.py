#!/opt/corepoint_crm/crm_env/bin/python
"""Ensure 'Unread' folder exists and move UNSEEN INBOX messages into it.
Per-domain IMAP routing, single-instance locking, UIDPLUS batching, and auth-fail backoff."""
import fcntl, hashlib, imaplib, json, os, sys, time
from pathlib import Path

os.chdir("/opt/corepoint_crm")
sys.path.insert(0, "/opt/corepoint_crm")
try:
    from dotenv import load_dotenv
    load_dotenv("/opt/corepoint_crm/.env")
except Exception:
    pass

from app import app, SystemConfig
import iu_mail_vault as v

DEFAULT_IMAP_HOST = os.getenv("IU_IMAP_HOST", "cp75.domains.co.za")
DEFAULT_IMAP_PORT = int(os.getenv("IU_IMAP_PORT", "993"))
TARGET_FOLDER = os.getenv("IU_UNREAD_FOLDER", "INBOX.Unread")
DOMAINS_DIR = Path("/opt/iu-mail/snappymail/_data_/_default_/domains")
STATE_DIR = Path("/var/lib/iu-mail")
LOCK_FILE = STATE_DIR / "auto_move_unread.lock"
BACKOFF_FILE = STATE_DIR / "auth_backoff.json"
AUTH_COOLDOWN_SEC = int(os.getenv("IU_AUTH_COOLDOWN_SEC", "21600"))  # 6 hours
DRY_RUN = "--apply" not in sys.argv
IGNORE_BACKOFF = "--retry-auth" in sys.argv

DOMAIN_FALLBACKS = {
    "kdebt.co.za": ("mail.kdebt.co.za", 993),
    "corepointsa.co.za": ("mail.corepointsa.co.za", 993),
    "clearwaysa.co.za": ("mail.clearwaysa.co.za", 993),
}

def load_backoff() -> dict:
    try:
        if BACKOFF_FILE.is_file():
            data = json.loads(BACKOFF_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}

def save_backoff(data: dict) -> None:
    if DRY_RUN:
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BACKOFF_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(BACKOFF_FILE)

def enc_fingerprint(enc: str) -> str:
    return hashlib.sha256(enc.encode("utf-8", errors="ignore")).hexdigest()[:16]

def resolve_imap_target(email_addr: str, rec: dict) -> tuple[str, int]:
    """Resolve (host, port) from vault record -> SnappyMail domain JSON -> fallback map -> default."""
    explicit_host = (rec.get("imap_host") or "").strip()
    if explicit_host:
        return explicit_host, int(rec.get("imap_port") or DEFAULT_IMAP_PORT)
    domain = email_addr.rsplit("@", 1)[-1].strip().lower() if "@" in email_addr else ""
    if domain:
        cfg_file = DOMAINS_DIR / f"{domain}.json"
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                imap_cfg = data.get("IMAP") or {}
                h = (imap_cfg.get("host") or "").strip()
                p = int(imap_cfg.get("port") or DEFAULT_IMAP_PORT)
                if h and h.lower() != "localhost":
                    return h, p
            except Exception as exc:
                print(f"[WARN] Failed reading {cfg_file.name}: {exc}")
        if domain in DOMAIN_FALLBACKS:
            return DOMAIN_FALLBACKS[domain]
    return DEFAULT_IMAP_HOST, DEFAULT_IMAP_PORT

def is_auth_error(exc: Exception) -> bool:
    msg = str(exc).upper()
    return "AUTHENTICATIONFAILED" in msg or ("AUTH" in msg and "FAIL" in msg)

def run() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "w", encoding="utf-8") as lfh:
        try:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[SKIP] Another auto_move_unread.py run is still active.")
            return

        backoff = load_backoff()
        dirty = False
        now = time.time()

        with app.app_context():
            reg_key = getattr(v, "REGISTRY_CFG_KEY", None) or getattr(v, "MAIL_REGISTRY_KEY", None)
            raw = SystemConfig.get_all_dict().get(reg_key)
            items = json.loads(raw) if raw else []
            for rec in items:
                em = (rec.get("email") or "").strip().lower()
                enc = rec.get("password_enc") or rec.get("enc_password")
                if not em or not enc:
                    continue
                fp = enc_fingerprint(enc)
                host, port = resolve_imap_target(em, rec)

                entry = backoff.get(em)
                if (
                    not IGNORE_BACKOFF
                    and isinstance(entry, dict)
                    and entry.get("fp") == fp
                    and entry.get("host") == f"{host}:{port}"
                    and now < float(entry.get("retry_after", 0))
                ):
                    rem_min = int((float(entry["retry_after"]) - now) / 60)
                    print(f"[HOLD] {em} ({host}:{port}): auth backoff active ({rem_min}m left; password change auto-resumes)")
                    continue

                M = None
                try:
                    pw = v.decrypt_secret(enc)
                    M = imaplib.IMAP4_SSL(host, port, timeout=15)
                    M.login(em, pw)
                    if em in backoff:
                        backoff.pop(em, None)
                        dirty = True
                    typ, folders = M.list()
                    names = [f.decode(errors="ignore") for f in (folders or [])]
                    if not any(TARGET_FOLDER in n for n in names) and not DRY_RUN:
                        M.create(TARGET_FOLDER)
                    M.select("INBOX", readonly=DRY_RUN)
                    typ, data = M.uid("SEARCH", None, "UNSEEN")
                    uids = (data[0] or b"").split() if typ == "OK" and data else []
                    print(f"[{'DRY' if DRY_RUN else 'MOVE'}] {em} ({host}:{port}): {len(uids)} unread in INBOX -> {TARGET_FOLDER}")
                    if not DRY_RUN and uids:
                        has_uidplus = b"UIDPLUS" in (M.capabilities or ())
                        any_moved = False
                        for i in range(0, len(uids), 200):
                            chunk = b",".join(uids[i:i + 200])
                            typ_cp, _ = M.uid("COPY", chunk, TARGET_FOLDER)
                            if typ_cp == "OK":
                                typ_st, _ = M.uid("STORE", chunk, "+FLAGS", "(\\Deleted)")
                                if typ_st == "OK":
                                    any_moved = True
                                    if has_uidplus:
                                        M.uid("EXPUNGE", chunk)
                        if any_moved and not has_uidplus:
                            M.expunge()
                except Exception as e:
                    if is_auth_error(e):
                        backoff[em] = {
                            "fp": fp,
                            "host": f"{host}:{port}",
                            "retry_after": now + AUTH_COOLDOWN_SEC,
                            "error": str(e)[:120],
                        }
                        dirty = True
                        print(f"[SKIP] {em} ({host}:{port}): {e} (backed off {AUTH_COOLDOWN_SEC // 3600}h)")
                    else:
                        print(f"[SKIP] {em} ({host}:{port}): {e}")
                finally:
                    if M is not None:
                        try:
                            M.logout()
                        except Exception:
                            pass

        if dirty:
            save_backoff(backoff)

if __name__ == "__main__":
    run()
