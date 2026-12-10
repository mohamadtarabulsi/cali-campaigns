"""Run one broadcaster on a persistent disk behind Render's HTTPS proxy."""

import base64
import os
import re
import secrets
import signal
import threading
from pathlib import Path
from urllib.parse import urlsplit

import app


class HostedHandler(app.Handler):
    timeout = 30
    hostnames: frozenset[str]
    authorization: str
    worker: threading.Thread

    def trusted_host(self):
        return self.headers.get("Host", "").lower() in self.hostnames

    def allowed_origin(self):
        return "https://" + self.headers["Host"].lower()

    def reply(self, status, content, kind="application/json", *, headers=None):
        headers = {
            "Referrer-Policy": "no-referrer",
            "Strict-Transport-Security": "max-age=31536000",
            **(headers or {}),
        }
        return super().reply(status, content, kind, headers=headers)

    def trusted_request(self):
        if not self.trusted_host():
            self.reply(403, {"error": "Use the campaign dashboard URL."})
            return False
        if self.headers.get("X-Forwarded-Proto") != "https":
            self.reply(403, {"error": "Use the secure campaign dashboard URL."})
            return False
        supplied = self.headers.get("Authorization", "").encode("latin-1")
        if not secrets.compare_digest(supplied, self.authorization.encode("ascii")):
            self.reply(401, {"error": "Sign in to Cali Campaigns."},
                       headers={"WWW-Authenticate": 'Basic realm="Cali Campaigns", charset="UTF-8"'})
            return False
        return True

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz" and self.trusted_host():
            alive = self.worker.is_alive()
            return self.reply(200 if alive else 503, {"ok": alive})
        return super().do_GET()


def main():
    hostnames = frozenset(filter(None, (
        os.environ.get("CAMPAIGN_PUBLIC_HOST", ""),
        os.environ.get("RENDER_EXTERNAL_HOSTNAME"),
    )))
    password = os.environ.get("CAMPAIGN_PASSWORD", "")
    if not hostnames or any(not re.fullmatch(r"[a-z0-9.-]+\.[a-z0-9-]+", host) for host in hostnames):
        raise SystemExit("Set the public dashboard hostname before starting the hosted app.")
    if not re.fullmatch(r"[\x21-\x7e]{24,}", password):
        raise SystemExit("Set a generated dashboard password of at least 24 characters.")
    disk = Path(os.environ.get("CAMPAIGN_DISK_ROOT", ""))
    if not disk.is_absolute() or not disk.is_dir() or disk == disk.parent:
        raise SystemExit("Attach the persistent disk before starting the hosted app.")

    # All queue, draft, dispatch and snapshot writes go to the mounted disk.
    # Configure the paths before loading any modules that use them.
    os.umask(0o077)
    app.MODE = "hosted"
    app.STATE = disk / "campaign-state"
    app.db().close()
    from campaigns import Store, worker

    Store()
    HostedHandler.hostnames = hostnames
    HostedHandler.authorization = "Basic " + base64.b64encode(f"operator:{password}".encode()).decode()
    stop = threading.Event()
    HostedHandler.worker = threading.Thread(target=worker, args=(stop,), daemon=True)
    with app.ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), HostedHandler) as server:
        def shutdown(_signal, _frame):
            stop.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, shutdown)
        HostedHandler.worker.start()
        try:
            server.serve_forever()
        finally:
            stop.set()
            HostedHandler.worker.join(timeout=20)


if __name__ == "__main__":
    main()
