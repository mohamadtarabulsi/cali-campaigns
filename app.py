"""Private local SMS app with explicit approval before each paid broadcast."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import sys
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
env_file = ROOT / ".env"
if env_file.is_file() and env_file.stat().st_mode & 0o044:
    print("Warning: .env is readable by other users. Run: chmod 600 .env", file=sys.stderr, flush=True)
load_dotenv(env_file)
disk_root = os.environ.get("CAMPAIGN_DISK_ROOT")
imports_dir = os.environ.get("CAMPAIGN_IMPORTS_DIR")
DEMO = not (imports_dir or disk_root)
IMPORTS = (
    Path(imports_dir).expanduser() if imports_dir else
    Path(disk_root) / "audience-imports" if disk_root else ROOT / "demo"
)
BRAND = ((os.getenv("CAMPAIGN_BRAND") or "").strip() or "Example Store") if not DEMO else "Example Store"
STATE = ROOT / ("demo-state" if DEMO else "private")
HOST, PORT = "127.0.0.1", 8768
TOKEN = secrets.token_urlsafe(32)
MODE = "demo" if DEMO else "local"

AUDIENCE_GROUPS = (
    ("candidates", "Subscribed candidates", "BIRD_CANDIDATE_AUDIENCE_ID", "candidates.csv",
     "Current source consent is reviewed and Bird opt-outs are rechecked before dispatch."),
    ("consent_review", "Consent review", "BIRD_REVIEW_AUDIENCE_ID", "consent-review.csv",
     "Confirm consent before dispatching to contacts in this group."),
    ("history_review", "Historical status review", "BIRD_HISTORY_AUDIENCE_ID", "history-review.csv",
     "Mixed source history requires current consent confirmation."),
    ("format_review", "Phone format review", "BIRD_FORMAT_AUDIENCE_ID", "format-review.csv",
     "Review numbers that need formatting or eligibility checks."),
)
AUDIENCES = {
    key: {"name": name, "bird_id": os.getenv(env, ""), "file": filename,
          "note": "Fictional recipients for the local demo." if DEMO else note}
    for key, name, env, filename, note in AUDIENCE_GROUPS
    if DEMO or os.getenv(env)
}


GSM_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./"
    "0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("\f^{}\\[~]|€")


def segment_info(text: str) -> dict:
    """Count the exact unmodified message; no hidden smart-encoding changes."""
    if all(c in GSM_BASIC or c in GSM_EXTENDED for c in text):
        encoding = "GSM-7"
        units = sum(2 if c in GSM_EXTENDED else 1 for c in text)
        single, multipart = 160, 153
    else:
        encoding = "Unicode"
        units = len(text.encode("utf-16-be")) // 2
        single, multipart = 70, 67
    segments = 0 if not units else (1 if units <= single else math.ceil(units / multipart))
    return {"encoding": encoding, "characters": len(text), "units": units, "segments": segments}


def source_numbers(key: str) -> list[str]:
    with (IMPORTS / AUDIENCES[key]["file"]).open(newline="", encoding="utf-8-sig") as f:
        return [(r.get("phone_number") or "").strip() for r in csv.DictReader(f)]


def valid_e164(phone: str) -> bool:
    return phone.startswith("+") and phone[1:].isascii() and phone[1:].isdigit() and 5 <= len(phone) <= 16


def identifies_brand(text: str) -> bool:
    return bool(BRAND.strip()) and BRAND.casefold() in text.casefold()


def has_stop_instruction(text: str) -> bool:
    return bool(re.search(r"\bSTOP\b", text, re.IGNORECASE))


def prepare(data: dict) -> dict:
    text = data.get("text", "")
    if not isinstance(text, str) or len(text) > 2000:
        raise ValueError("Enter a message of at most 2,000 characters.")
    keys = data.get("audiences", [])
    if not isinstance(keys, list) or not keys or any(k not in AUDIENCES for k in keys):
        raise ValueError("Choose an imported audience.")
    keys = sorted(set(keys))
    source = [p for k in keys for p in source_numbers(k)]
    syntactic = {p for p in source if valid_e164(p)}
    detail = segment_info(text)
    issues = []
    if not text.strip():
        issues.append("Enter your campaign message.")
    if not identifies_brand(text):
        issues.append(f"Identify {BRAND} in the message.")
    if not has_stop_instruction(text):
        issues.append("Include the STOP opt-out instruction.")
    if detail["segments"] > 12:
        issues.append("Bird supports at most 12 segments per SMS request.")
    numbers_digest = hashlib.sha256("\n".join(sorted(syntactic)).encode()).hexdigest()
    canonical = {"text": text, "audiences": keys, "source_digest": numbers_digest}
    plan_digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    return {
        "text": text,
        "audiences": keys,
        "source_records": len(source),
        "unique_formatted_numbers": len(syntactic),
        "duplicate_records": len(source) - len(set(source)),
        "invalid_format_records": sum(not valid_e164(p) for p in source),
        "sms": detail,
        "source_segment_upper_count": len(syntactic) * detail["segments"],
        "minimum_batch_requests_before_eligibility": math.ceil(len(syntactic) / 100),
        "digest": plan_digest,
        "draft_issues": issues,
        "live_eligibility": "Not checked",
        "sending_enabled": False,
        "scheduled_at": None,
        "review_groups_selected": any(k != "candidates" for k in keys),
        "note": "Local source-file preview only. E.164 formatting does not establish a valid US mobile, consent, or live eligibility.",
    }


def db():
    STATE.mkdir(mode=0o700, exist_ok=True)
    os.chmod(STATE, 0o700)
    path = STATE / "drafts.sqlite3"
    conn = sqlite3.connect(path)
    os.chmod(path, 0o600)
    conn.execute("CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, name TEXT NOT NULL, plan TEXT NOT NULL)")
    return conn


def context():
    from connection import status
    from bird_api import ORGANIZATION, SENDER
    from campaigns import Store, live_enabled
    groups = []
    for key, item in AUDIENCES.items():
        records = source_numbers(key)
        groups.append({"key": key, "name": item["name"], "records": len(records), "note": item["note"]})
    with db() as conn:
        drafts = [{"id": r[0], "created_at": r[1], "name": r[2], "plan": json.loads(r[3])} for r in conn.execute("SELECT * FROM drafts ORDER BY created_at DESC LIMIT 20")]
    last = STATE / 'last-preflight.json'
    test_path=STATE/'api-test-result.json'
    test=json.loads(test_path.read_text()) if test_path.exists() else {}
    readiness={'api_test_passed':test.get('simulation_expected_statuses_match') is True and test.get('state')=='completed','test_messages':test.get('send_count',0),'observed_test_cost_usd':test.get('observed_cost_usd','0')}
    campaigns=Store().list()
    readiness['customer_messages_submitted']=sum(c['send_count'] for c in campaigns if not c.get('sandbox_test'))
    return {"mode":MODE,"sender": SENDER if not DEMO else "Demo sender", "brand": BRAND, "bird_organization": "" if DEMO else ORGANIZATION, "connection": status(), "sending_enabled": live_enabled(), "audiences": groups, "drafts": drafts, "campaigns":campaigns, "last_preflight":json.loads(last.read_text()) if last.exists() else None, "readiness":readiness}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Do not log submitted message bodies or contact information.
        return

    def reply(self, status, content, kind="application/json", *, headers=None):
        raw = json.dumps(content).encode() if kind == "application/json" else content
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def trusted_host(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}"

    def trusted_request(self):
        if not self.trusted_host():
            self.reply(403, {"error": "Local access only."})
            return False
        return True

    def allowed_origin(self):
        return f"http://{HOST}:{PORT}"

    def do_GET(self):
        if not self.trusted_request():
            return
        path = urlparse(self.path).path
        if path == "/api/context":
            try:
                return self.reply(200, context())
            except FileNotFoundError:
                return self.reply(503, {"error": "The private audience files need to be installed."})
        if path == "/api/session":
            return self.reply(200, {"token": TOKEN})
        if path == '/api/preflight-status':
            from jobs import status
            return self.reply(200,status())
        if path == '/api/campaigns':
            from campaigns import Store
            return self.reply(200,Store().list())
        files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
        if path not in files:
            return self.reply(404, {"error": "Not found."})
        name, kind = files[path]
        self.reply(200, (ROOT / name).read_bytes(), kind)

    def do_POST(self):
        if not self.trusted_request():
            return
        if self.headers.get("Origin") != self.allowed_origin() or self.headers.get("X-Campaign-Session") != TOKEN:
            return self.reply(403, {"error": "Open the campaign page first."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.reply(400, {"error": "Invalid request size."})
        if not 0 < size <= 20000:
            return self.reply(400, {"error": "Invalid request size."})
        try:
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Invalid campaign.")
            path = urlparse(self.path).path
            if path == "/api/check-connection":
                from connection import check
                return self.reply(200, check())
            if path == '/api/preflight':
                from jobs import start
                return self.reply(202,start(data.get('audiences')))
            if path == '/api/campaigns':
                from campaigns import Store
                return self.reply(201,Store().create(data))
            if path.startswith('/api/campaigns/'):
                from campaigns import Store
                parts=path.split('/')
                if len(parts)!=5:
                    raise ValueError('Unknown campaign action.')
                campaign_id,action=parts[3:]
                store=Store()
                if action=='approve':
                    data['approval_reference'] = (
                        'Confirmed using the shared team login'
                        if MODE == 'hosted' else 'Confirmed in the local launch review'
                    )
                    return self.reply(200,store.approve(campaign_id,data))
                if action=='report':
                    return self.reply(200,store.report(campaign_id))
                if action=='reconcile':
                    return self.reply(200,store.reconcile(campaign_id))
                return self.reply(200,store.action(campaign_id,action,data))
            if path not in ("/api/preview", "/api/drafts"):
                return self.reply(403, {"error": "Live sending is not connected. No messages were sent."})
            plan = prepare(data)
            if path == "/api/preview":
                return self.reply(200, plan)
            if plan["draft_issues"]:
                return self.reply(400, {"error": " ".join(plan["draft_issues"])})
            name = str(data.get("name", "")).strip()[:100] or "Untitled campaign"
            draft_id = "draft_" + secrets.token_hex(8)
            created = datetime.now(timezone.utc).isoformat()
            with db() as conn:
                conn.execute("INSERT INTO drafts VALUES (?, ?, ?, ?)", (draft_id, created, name, json.dumps(plan)))
            return self.reply(201, {"id": draft_id, "created_at": created, "name": name, "plan": plan})
        except (ValueError, TypeError, KeyError) as e:
            self.reply(400, {"error": str(e)})
        except Exception:
            self.reply(500, {"error": "Campaign could not be prepared. No messages were sent."})


if __name__ == "__main__":
    sys.modules.setdefault("app", sys.modules[__name__])
    os.umask(0o077)
    db().close()
    from campaigns import worker
    if not DEMO:
        stop = threading.Event()
        threading.Thread(target=worker, args=(stop,), daemon=True).start()
    print(f"Campaign manager: http://{HOST}:{PORT} — each broadcast requires owner confirmation", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
