import os
import re
import json
import hashlib
import threading
import queue
import urllib.request
from datetime import datetime, timedelta

GROQ_KEY = os.environ.get("GROQ_API_KEY", "")
OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "")
NTFY_TOPIC_URL = os.environ.get("IU_NTFY_URL", "")

_TRIAGE_QUEUE: queue.Queue[tuple[str, str, str]] = queue.Queue(maxsize=50)
_RECENT_HASHES: dict[str, datetime] = {}


def scrub_pii(text: str) -> str:
    """Strips 13-digit SA IDs, +27/0 phone numbers, and emails before external LLM calls (POPIA)."""
    text = re.sub(r"\b\d{13}\b", "[REDACTED_SA_ID]", text)
    text = re.sub(r"\b(?:\+27|0)\d{9}\b", "[REDACTED_PHONE]", text)
    text = re.sub(r"[\w\.-]+@[\w\.-]+\.\w+", "[REDACTED_EMAIL]", text)
    return text[:3500]


def _call_openai_compat(url: str, api_key: str, model: str, prompt: str) -> str:
    payload = json.dumps({
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a senior Linux/Flask SRE. Given a sanitized Python traceback, reply in 4 short bullets: "
                    "(1) Root Cause, (2) File/Function, (3) Exact Code Fix, (4) Floor Impact."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": 320,
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return body["choices"][0]["message"]["content"].strip()


def _worker_loop(app_obj) -> None:
    from models import db, SystemIncident

    while True:
        err_hash, route, clean_trace = _TRIAGE_QUEUE.get()
        try:
            providers = []
            if GROQ_KEY:
                providers.append(("https://api.groq.com/openai/v1/chat/completions", GROQ_KEY, "openai/gpt-oss-120b"))
            if OPENROUTER_KEY:
                providers.append(("https://openrouter.ai/api/v1/chat/completions", OPENROUTER_KEY, "meta-llama/llama-3.3-70b-instruct:free"))

            diagnosis = "No free LLM API key set in /opt/corepoint_crm/.env (GROQ_API_KEY / OPENROUTER_API_KEY)."
            for endpoint, key, model in providers:
                try:
                    diagnosis = _call_openai_compat(endpoint, key, model, f"Route: {route}\n\n{clean_trace}")
                    break
                except Exception as exc:
                    diagnosis = f"Fallback provider error: {exc}"

            with app_obj.app_context():
                inc = SystemIncident.query.filter_by(error_hash=err_hash).first()
                if inc:
                    inc.ai_diagnosis = diagnosis
                    db.session.commit()

            if NTFY_TOPIC_URL:
                try:
                    req = urllib.request.Request(
                        NTFY_TOPIC_URL,
                        data=f"[{route}] {diagnosis}".encode("utf-8"),
                        headers={"Title": "CorePoint CRM Alert", "Priority": "high"},
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=5)
                except Exception:
                    pass
        except Exception:
            pass
        finally:
            _TRIAGE_QUEUE.task_done()


def start_triage_worker(app_obj) -> None:
    t = threading.Thread(target=_worker_loop, args=(app_obj,), daemon=True)
    t.start()


def enqueue_incident(app_obj, route: str, raw_traceback: str) -> None:
    """Deduplicates identical tracebacks (max 1 LLM call/hour) and records incident safely."""
    from models import db, SystemIncident

    clean_trace = scrub_pii(raw_traceback)
    err_hash = hashlib.sha256(clean_trace.encode("utf-8")).hexdigest()[:24]
    now = datetime.utcnow()

    try:
        inc = SystemIncident.query.filter_by(error_hash=err_hash).first()
        if inc:
            inc.occurrence_count += 1
            inc.last_seen = now
        else:
            inc = SystemIncident(error_hash=err_hash, route=route, sanitized_trace=clean_trace)
            db.session.add(inc)
        db.session.commit()
    except Exception:
        db.session.rollback()

    last_sent = _RECENT_HASHES.get(err_hash)
    if last_sent and (now - last_sent) < timedelta(hours=1):
        return
    _RECENT_HASHES[err_hash] = now

    try:
        _TRIAGE_QUEUE.put_nowait((err_hash, route, clean_trace))
    except queue.Full:
        pass
