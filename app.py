"""Local SMS campaign planner with a synthetic audience and SQLite drafts."""

import json
import os
import secrets
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sms import segment_info

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8768
ORIGIN = f"http://{HOST}:{PORT}"
SESSION_TOKEN = secrets.token_urlsafe(32)
DRAFTS = ROOT / "drafts.sqlite3"
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


def preview(data):
    message = data.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
        raise ValueError("Enter a message of 1–2,000 characters.")
    try:
        recipients = int(str(data.get("recipients")))
        rate = Decimal(str(data.get("rate")))
        if not 1 <= recipients <= 100000 or not rate.is_finite() or not 0 <= rate <= 10:
            raise ValueError
    except (ValueError, InvalidOperation):
        raise ValueError("Enter a sample audience size and a cost per segment from $0 to $10.") from None

    detail = segment_info(message)
    total_segments = recipients * detail["segments"]
    return {"sms": detail, "total_segments": total_segments,
            "estimated_cost": f"{rate * total_segments:.2f}"}


def db():
    os.close(os.open(DRAFTS, os.O_CREAT | os.O_WRONLY, 0o600))
    connection = sqlite3.connect(DRAFTS)
    connection.execute("CREATE TABLE IF NOT EXISTS drafts (id INTEGER PRIMARY KEY, name TEXT, payload TEXT)")
    return connection


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, value, content_type="application/json"):
        contents = json.dumps(value).encode() if content_type == "application/json" else value
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(contents)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(contents)

    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{PORT}":
            return self.reply(403, {"error": "Use the local campaign URL."})
        if self.path in ASSETS:
            filename, content_type = ASSETS[self.path]
            return self.reply(200, (ROOT / filename).read_bytes(), content_type)
        if self.path == "/api/session":
            return self.reply(200, {"token": SESSION_TOKEN})
        if self.path == "/api/drafts":
            with closing(db()) as conn:
                rows = conn.execute("SELECT name, payload FROM drafts ORDER BY id DESC LIMIT 20")
                return self.reply(200, [{"name": n, "data": json.loads(p)} for n, p in rows])
        self.reply(404, {"error": "Page not found."})

    def do_POST(self):
        if (self.headers.get("Host") != f"{HOST}:{PORT}"
                or self.headers.get("Origin") != ORIGIN
                or self.headers.get("X-Campaign-Session") != SESSION_TOKEN):
            return self.reply(403, {"error": "Open the local campaign page first."})
        if self.path not in ("/api/preview", "/api/drafts"):
            return self.reply(404, {"error": "Page not found."})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16000:
                raise ValueError("Invalid request size.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Invalid draft.")
            result = preview(data)
        except ValueError as exc:
            return self.reply(400, {"error": str(exc)})
        if self.path == "/api/drafts":
            name = str(data.get("name", "")).strip()[:100] or "Untitled draft"
            draft = {key: data[key] for key in ("message", "recipients", "rate")}
            with closing(db()) as conn, conn:
                conn.execute("INSERT INTO drafts (name, payload) VALUES (?, ?)", (name, json.dumps(draft)))
            return self.reply(201, result)
        self.reply(200, result)


if __name__ == "__main__":
    with ThreadingHTTPServer((HOST, PORT), Handler) as server:
        print(f"Open {ORIGIN}", flush=True)
        server.serve_forever()
