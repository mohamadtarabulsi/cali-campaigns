"""Preview and send a saved Cali draft to your own opted-in SMS recipients."""

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx

from app import db, preview

PHONE = re.compile(r"\+[1-9][0-9]{6,14}")
BATCH_SIZE = 100
LEDGER = Path(__file__).resolve().with_name("campaign-dispatch.sqlite3")


class BirdError(RuntimeError):
    def __init__(self, message, *, rejected=False):
        super().__init__(message)
        self.rejected = rejected


class Bird:
    def __init__(self, http):
        self.http = http
        token = os.environ.get("BIRD_API_KEY", "")
        region = re.match(r"^bk_(us1|eu1)_\S+$", token)
        if region is None:
            raise ValueError("Set BIRD_API_KEY to a regional Bird SMS key.")
        self.host = f"https://{region[1]}.platform.bird.com"
        self.headers = {"Authorization": f"Bearer {token}"}

    def _request(self, method, endpoint, *, params=None, data=None, request_key=None):
        headers = self.headers.copy()
        if request_key:
            headers["Idempotency-Key"] = request_key
        try:
            response = self.http.request(
                method, self.host + endpoint, headers=headers, params=params, json=data,
                follow_redirects=False,
            )
        except httpx.RequestError as exc:
            raise BirdError(f"Bird {method} request failed ({type(exc).__name__}).") from None
        if not response.is_success:
            rejected = response.status_code in (400, 401, 403, 404, 422, 429)
            raise BirdError(f"Bird {method} returned HTTP {response.status_code}.", rejected=rejected)
        try:
            return response.json()
        except ValueError:
            raise BirdError("Bird returned an unreadable response.") from None

    def suppressions(self, sender):
        params = {"originator": sender, "limit": BATCH_SIZE}
        cursors = set()
        blocked = set()
        while True:
            page = self._request("GET", "/v1/sms/suppressions", params=params)
            blocked.update(item["destination"] for item in page["data"] if item["blocking"])
            cursor = page["next_cursor"]
            if cursor is None:
                return blocked
            if not cursor or cursor in cursors:
                raise BirdError("Bird returned an invalid suppression cursor.")
            cursors.add(cursor)
            params["starting_after"] = cursor

    def send_batch(self, sender, recipients, message, request_key):
        data = {"messages": [
            {"to": recipient, "from": sender, "text": message, "category": "marketing",
             "options": {"smart_encoding": False}}
            for recipient in recipients
        ]}
        response = self._request("POST", "/v1/sms/batches", data=data, request_key=request_key)
        if response["summary"]["accepted_count"] != len(recipients):
            raise BirdError("Bird did not confirm acceptance of every message in the batch.")


def recipients_from(path):
    subscribed, excluded = set(), set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not {"phone", "status"} <= set(rows.fieldnames or ()):
            raise ValueError("The CSV needs phone and status columns.")
        for row in rows:
            number = (row["phone"] or "").strip()
            status = (row["status"] or "").strip().casefold()
            if status == "subscribed":
                if not PHONE.fullmatch(number):
                    raise ValueError(f"Invalid E.164 number on CSV row {rows.line_num}.")
                subscribed.add(number)
            else:
                excluded.add(number)
    return sorted(subscribed - excluded)


def load_draft(draft_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT name, payload FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError("Draft not found. Run with --list-drafts to see saved drafts.")
    return row[0], json.loads(row[1])


def campaign_ledger():
    os.close(os.open(LEDGER, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(LEDGER)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS campaigns (
            campaign_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS batches (
            campaign_id TEXT NOT NULL, batch INTEGER NOT NULL, state TEXT NOT NULL,
            PRIMARY KEY(campaign_id, batch)
        );
    """)
    return conn


def dispatch(bird, campaign_id, sender, recipients, message):
    # Keep the same campaign ID tied to the same audience and message on retries.
    plan = json.dumps([bird.host, sender, recipients, message], ensure_ascii=False)
    fingerprint = hashlib.sha256(plan.encode()).hexdigest()
    with closing(campaign_ledger()) as conn:
        with conn:
            conn.execute("INSERT OR IGNORE INTO campaigns VALUES (?, ?)", (campaign_id, fingerprint))
            saved = conn.execute(
                "SELECT fingerprint FROM campaigns WHERE campaign_id = ?", (campaign_id,)
            ).fetchone()
            if saved[0] != fingerprint:
                raise ValueError("This campaign ID belongs to a different sender, audience, or message.")

        blocked = bird.suppressions(sender)
        accepted = 0
        for offset in range(0, len(recipients), BATCH_SIZE):
            batch = offset // BATCH_SIZE + 1
            batch_recipients = [n for n in recipients[offset:offset + BATCH_SIZE] if n not in blocked]
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT state FROM batches WHERE campaign_id = ? AND batch = ?",
                    (campaign_id, batch),
                ).fetchone()
                if row is not None:
                    if row[0] == "accepted":
                        continue
                    raise BirdError(f"Batch {batch} may already have been sent. Reconcile it in Bird before sending again.")
                if not batch_recipients:
                    continue
                conn.execute("INSERT INTO batches VALUES (?, ?, 'pending')", (campaign_id, batch))

            request_key = hashlib.sha256(
                json.dumps([campaign_id, fingerprint, batch]).encode()
            ).hexdigest()
            try:
                bird.send_batch(sender, batch_recipients, message, request_key)
            except BirdError as exc:
                if exc.rejected:
                    with conn:
                        conn.execute("DELETE FROM batches WHERE campaign_id = ? AND batch = ?", (campaign_id, batch))
                raise
            with conn:
                conn.execute("UPDATE batches SET state = 'accepted' WHERE campaign_id = ? AND batch = ?",
                             (campaign_id, batch))
            accepted += len(batch_recipients)
            print(f"Batch {batch}: Bird accepted {len(batch_recipients)} messages.", flush=True)
        return accepted, len(blocked.intersection(recipients))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--list-drafts", action="store_true")
    source.add_argument("--draft-id", type=int)
    parser.add_argument("--audience", type=Path, help="CSV with phone and status columns")
    parser.add_argument("--campaign-id", help="A stable ID for this exact send")
    parser.add_argument("--max-recipients", type=int, help="Maximum recipients approved for this campaign")
    parser.add_argument("--send", action="store_true", help="Submit messages to Bird")
    args = parser.parse_args()

    if args.list_drafts:
        with closing(db()) as conn:
            for draft_id, name in conn.execute("SELECT id, name FROM drafts ORDER BY id DESC"):
                print(f"{draft_id}\t{name}")
        return 0
    if args.audience is None:
        parser.error("--audience is required with --draft-id")
    if args.send and (
        not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.campaign_id or "")
        or args.max_recipients is None or args.max_recipients < 1
    ):
        parser.error("--send requires a stable campaign ID and a positive --max-recipients")

    try:
        name, draft = load_draft(args.draft_id)
        recipients = recipients_from(args.audience)
        if not recipients:
            raise ValueError("No subscribed recipients in the CSV.")
        if args.max_recipients is not None and len(recipients) > args.max_recipients:
            raise ValueError("The subscribed count is above the approved recipient limit.")
        if not re.search(r"\bSTOP\b", draft["message"], flags=re.IGNORECASE):
            raise ValueError("The draft needs STOP opt-out instructions.")
        result = preview({**draft, "recipients": len(recipients)})
        print(f"{name}: {len(recipients)} subscribed before Bird suppressions, "
              f"{result['total_segments']} estimated segments, estimated ${result['estimated_cost']}.")
        if not args.send:
            print("Preview only. No API calls were made.")
            return 0
        sender = os.environ.get("BIRD_SMS_FROM", "")
        if not PHONE.fullmatch(sender):
            raise ValueError("Set BIRD_SMS_FROM to your registered two-way SMS number in E.164.")
        with httpx.Client(timeout=30) as http:
            accepted, suppressed = dispatch(Bird(http), args.campaign_id, sender, recipients, draft["message"])
        print(f"Newly accepted: {accepted}. Current Bird suppressions in this audience: {suppressed}.")
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, BirdError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
