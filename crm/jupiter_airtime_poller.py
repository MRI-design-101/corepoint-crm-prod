#!/usr/bin/env python3
import os
import re
import json
import urllib.request
import urllib.parse
import http.cookiejar
from datetime import datetime, timezone
from sqlalchemy import create_engine, text

def load_env(path="/opt/corepoint_crm/.env"):
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

def fetch_jupiter_credit(base_url: str, user: str, pass_hash: str) -> float:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    origin = base_url.split("/mbilling")[0]
    opener.addheaders = [
        ("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"),
        ("Origin", origin),
        ("Referer", f"{base_url.rstrip('/')}/"),
        ("X-Requested-With", "XMLHttpRequest"),
    ]

    # Step 1: Authenticate with exact browser payload (user, password hash, empty key)
    login_url = f"{base_url.rstrip('/')}/index.php/authentication/login"
    payload = urllib.parse.urlencode({"user": user, "password": pass_hash, "key": ""}).encode("utf-8")
    req = urllib.request.Request(login_url, data=payload, method="POST")
    with opener.open(req, timeout=20) as resp:
        login_body = resp.read().decode("utf-8", errors="ignore")

    login_json = json.loads(login_body)
    if not login_json.get("success"):
        raise RuntimeError(f"Jupiter login rejected: {login_body[:250]}")

    # Step 2: Pull live credit from check or user/read
    for endpoint in [
        "/index.php/authentication/check",
        "/index.php/user/read?page=1&start=0&limit=5",
    ]:
        try:
            with opener.open(f"{base_url.rstrip('/')}{endpoint}", timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(body)
            if isinstance(data, dict) and data.get("credit") is not None:
                return float(data["credit"])
            rows = data.get("rows") if isinstance(data, dict) else None
            if isinstance(rows, list) and rows and rows[0].get("credit") is not None:
                return float(rows[0]["credit"])
        except Exception:
            continue

    m = re.search(r'"credit"\s*:\s*"?(-?\d+(?:\.\d+)?)"?', login_body)
    if m:
        return float(m.group(1))

    raise RuntimeError(f"Logged in, but could not parse credit. Login response: {login_body[:250]}")

def main():
    load_env()
    base_url = os.environ["JUPITER_URL"]
    user = os.environ["JUPITER_USER"]
    pass_hash = os.environ["JUPITER_PASS_HASH"]
    db_url = os.environ["DATABASE_URL"]

    credit = fetch_jupiter_credit(base_url, user, pass_hash)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    engine = create_engine(db_url)
    with engine.begin() as conn:
        for k, v in [
            ("airtime_balance", f"{credit:.2f}"),
            ("airtime_last_synced", now_str),
        ]:
            conn.execute(text("""
                INSERT INTO system_config (key, value)
                VALUES (:k, :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"k": k, "v": v})

    print(f"[{now_str}] SYNC OK -> Jupiter ({user}) Balance: R {credit:.2f}")

if __name__ == "__main__":
    main()
