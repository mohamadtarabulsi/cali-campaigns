"""Guarded API building blocks. Not wired to the preparation web app.

Network access and paid sending are separate, explicit gates. Nothing in this
module creates credentials, changes preferences, or sends on import.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import re
from dataclasses import dataclass
from pathlib import Path

import requests

SENDER = os.getenv("BIRD_SENDER", "")
WORKSPACE = os.getenv("BIRD_WORKSPACE_ID", "")
ORGANIZATION = os.getenv("BIRD_ORGANIZATION_ID", "")


class Disconnected(RuntimeError):
    pass


class NeedsReconciliation(RuntimeError):
    pass


class BirdError(RuntimeError):
    def __init__(self, status, retry_after=0):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"Bird request returned HTTP {status}. No automatic retry was made.")


class BirdClient:
    def __init__(self, api_key: str, *, allow_network=False, enable_send=False, session=None):
        self.allow_network = allow_network
        self.enable_send = enable_send
        region = "us1" if api_key.startswith("bk_us1_") else "eu1" if api_key.startswith("bk_eu1_") else None
        if not region:
            raise ValueError("Use a current regional Bird key; never paste it in the campaign page.")
        self.base = f"https://{region}.platform.bird.com"
        self.session = session or requests.Session()
        self.next_read_at = 0
        self.next_submit_at = 0
        self.last_rate = {}
        self.session.headers["Authorization"] = f"Bearer {api_key}"
        if WORKSPACE:
            self.session.headers["X-Workspace-ID"] = WORKSPACE
        if ORGANIZATION:
            self.session.headers["X-Organization-ID"] = ORGANIZATION

    def read(self, path, params=None):
        if not self.allow_network:
            raise Disconnected("Bird API connection has not been approved or enabled.")
        if not path.startswith("/v1/") or "?" in path or ".." in path:
            raise ValueError("Use a documented Bird API path.")
        for attempt in range(4):
            time.sleep(max(0, self.next_read_at - time.time()))
            response = self.session.get(self.base + path, params=params, timeout=(10, 30), allow_redirects=False)
            delay = self.rate_delay(response)
            self.next_read_at = time.time() + delay
            if response.status_code == 429 and attempt < 3:
                self.next_read_at = time.time() + max(delay, 2 ** attempt)
                continue
            if response.status_code != 200:
                raise BirdError(response.status_code, delay)
            return response.json()

    def rate_delay(self, response):
        headers = response.headers
        self.last_rate = {k: headers[k] for k in ('RateLimit', 'RateLimit-Policy', 'Retry-After') if k in headers}
        remaining = re.search(r'(?:^|;)r=(\d+)', headers.get('RateLimit', '').replace(' ', ''))
        reset = re.search(r'(?:^|;)t=(\d+)', headers.get('RateLimit', '').replace(' ', ''))
        delay = int(reset[1]) if remaining and remaining[1] == '0' and reset else 0
        try:
            delay = max(delay, float(headers.get('Retry-After', 0)))
        except (ValueError, TypeError):
            pass
        return max(0, delay)

    def pages(self, path, params=None):
        query = dict(params or {})
        query.setdefault("limit", 100)
        seen = set()
        while True:
            page = self.read(path, query)
            if not isinstance(page.get("data"), list) or "next_cursor" not in page:
                raise NeedsReconciliation("Unexpected Bird page format; preparation stopped.")
            yield from page["data"]
            cursor = page["next_cursor"]
            if cursor is None:
                return
            if cursor in seen:
                raise NeedsReconciliation("Bird repeated a page cursor; preparation stopped.")
            seen.add(cursor)
            query["starting_after"] = cursor

    def audience_contacts(self, audience_id):
        if not audience_id.startswith("adn_") or not audience_id.replace("_", "").isalnum():
            raise ValueError("Invalid audience identifier.")
        return list(self.pages(f"/v1/audiences/{audience_id}/contacts"))

    def blocked_numbers(self):
        blocked = set()
        for row in self.pages("/v1/sms/suppressions", {"originator": SENDER}):
            if row.get("originator") == SENDER and row.get("blocking") is True:
                blocked.add(row["destination"])
        for row in self.pages("/v1/preferences", {"channel": "sms"}):
            # Conservatively retain topic-specific opt-outs too until the owner
            # has explicitly reviewed how those map to this campaign.
            if row.get("channel") == "sms" and row.get("status") == "revoked" and row.get("sender_scope") in (None, SENDER):
                blocked.add(row["handle"])
        return blocked

    def submit(self, body: bytes, idempotency_key: str):
        if not self.allow_network or not self.enable_send:
            raise Disconnected("Paid SMS sending is not enabled.")
        # Never retry POST here. The caller must reconcile an ambiguous outcome.
        self.submit_started_at = time.time()
        response = self.session.post(self.base + "/v1/sms/batches", data=body, headers={"Content-Type": "application/json", "Idempotency-Key": idempotency_key}, timeout=(10, 45), allow_redirects=False)
        delay = self.rate_delay(response)
        self.next_submit_at = time.time() + delay
        if response.status_code != 202:
            raise BirdError(response.status_code, delay)
        return response.json()


@dataclass(frozen=True)
class Release:
    """A reviewed batch, not a substitute for the owner's real send approval."""

    campaign_id: str
    text: str
    recipients: tuple[str, ...]
    consent_confirmed: frozenset[str]
    us_destinations_verified: frozenset[str]
    maximum_segments: int
    owner_approval_reference: str

    def body(self):
        from app import has_stop_instruction, identifies_brand, segment_info, valid_e164

        if not self.owner_approval_reference.strip():
            raise ValueError("An actual owner approval reference is required.")
        if not self.campaign_id or len(self.campaign_id) > 80 or not self.campaign_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError("Use a short, non-personal campaign identifier.")
        if not 1 <= len(self.recipients) <= 100 or len(set(self.recipients)) != len(self.recipients):
            raise ValueError("Each batch must contain 1–100 distinct recipients.")
        if not self.text.strip() or not identifies_brand(self.text) or not has_stop_instruction(self.text):
            raise ValueError("Review the business identity and STOP wording.")
        segments = segment_info(self.text)["segments"]
        if not 1 <= segments <= min(12, self.maximum_segments):
            raise ValueError("Message exceeds the approved segment count.")
        for phone in self.recipients:
            if not valid_e164(phone) or phone not in self.consent_confirmed or phone not in self.us_destinations_verified:
                raise ValueError("A recipient lacks confirmed consent or verified US destination eligibility.")
        # No messaging profile and no suppression-bypass option: normal Bird
        # suppression checks remain in force for this marketing send.
        messages = [{"to": phone, "from": SENDER, "text": self.text, "category": "marketing", "options": {"smart_encoding": False}, "reference": self.campaign_id, "tags": [{"name": "campaign", "value": self.campaign_id}]} for phone in self.recipients]
        return json.dumps({"messages": messages}, sort_keys=True, separators=(",", ":")).encode()


class DispatchLedger:
    """Persist a reservation BEFORE calling Bird; unresolved work never replays."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.conn = sqlite3.connect(path)
        path.chmod(0o600)
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS batches (digest TEXT PRIMARY KEY, campaign TEXT NOT NULL, state TEXT NOT NULL, ids TEXT);
            CREATE TABLE IF NOT EXISTS recipients (campaign TEXT NOT NULL, phone_digest TEXT NOT NULL, batch_digest TEXT NOT NULL, UNIQUE(campaign, phone_digest));
        """)

    def dispatch(self, client: BirdClient, release: Release):
        # Also checked before reads, so a disabled send path does not contact Bird.
        if not client.allow_network or not client.enable_send:
            raise Disconnected("Paid SMS sending is not enabled.")
        body = release.body()
        digest = hashlib.sha256(body).hexdigest()
        existing = self.conn.execute("SELECT state, ids FROM batches WHERE digest=?", (digest,)).fetchone()
        if existing:
            if existing[0] == "accepted":
                return json.loads(existing[1])
            if existing[0] != 'rate_limited':
                raise NeedsReconciliation("This batch has an unresolved or rejected attempt. Reconcile it before releasing more work.")
        if set(release.recipients) & client.blocked_numbers():
            raise ValueError("A recipient has an active opt-out. Rebuild and review the batch; nothing was submitted.")
        if not existing:
            try:
                with self.conn:
                    self.conn.execute("INSERT INTO batches VALUES (?, ?, 'reserved', NULL)", (digest, release.campaign_id))
                    self.conn.executemany("INSERT INTO recipients VALUES (?, ?, ?)", [(release.campaign_id, hashlib.sha256(p.encode()).hexdigest(), digest) for p in release.recipients])
            except sqlite3.IntegrityError:
                raise NeedsReconciliation("A recipient was already reserved for this campaign. No duplicate batch was submitted.") from None
        try:
            response = client.submit(body, "cg-batch/" + digest)
            accepted = response.get("data", [])
            if response.get("summary", {}).get("accepted_count") != len(release.recipients) or len(accepted) != len(release.recipients):
                raise NeedsReconciliation("Unexpected accepted count; check Bird records before proceeding.")
            ids = [row.get("id") for row in accepted]
            if not all(isinstance(x, str) and x.startswith("sms_") for x in ids) or len(set(ids)) != len(ids):
                raise NeedsReconciliation("Missing or duplicate message IDs; check Bird records before proceeding.")
            with self.conn:
                self.conn.execute("UPDATE batches SET state='accepted', ids=? WHERE digest=?", (json.dumps(ids), digest))
            return ids
        except Exception as exc:
            with self.conn:
                state = 'rate_limited' if isinstance(exc, BirdError) and exc.status == 429 else "rejected" if isinstance(exc, BirdError) and 400 <= exc.status < 500 else "unresolved"
                self.conn.execute("UPDATE batches SET state=? WHERE digest=?", (state, digest))
            raise
