"""Test helpers: an in-memory stand-in for the Bird API and shared test data.

All phone numbers are in the fictional 202-555-01xx range, plus one of the
Bird test destinations already listed in campaigns.py.
"""

import csv
import json
import re

SENDER = "+12025550100"  # set as BIRD_SENDER by conftest.py
OTHER_SENDER = "+12025550198"
BIRD_BASE = "https://us1.platform.bird.com"
FAKE_KEY = "bk_us1_fake_key_for_tests"
GOOD_TEXT = "Example Store: new arrivals are in. Reply STOP to opt out."
APPROVAL_REFERENCE = "Owner approved in launch review"

# Launch-review settings: a pilot of two, starting at the frozen test time.
REVIEW_DEFAULTS = {
    "name": "Test campaign",
    "text": GOOD_TEXT,
    "start_central": "2026-12-01T14:00",
    "recipient_limit": 100,
    "pilot_limit": 2,
    "budget_usd": "1.00",
    "segment_allowance_usd": "0.01",
}


def phone(n):
    """Return a fictional number, +1 202-555-0100 through 0199."""
    assert 100 <= n <= 199
    return f"+1202555{n:04d}"


def write_csv(path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def approval_form(campaign, **overrides):
    """Everything the launch review asks the owner to confirm."""
    form = {
        "review_digest": campaign["review_digest"],
        "confirm_recipients": True,
        "confirm_message": True,
        "confirm_cost_allowance": True,
        "confirm_wallet": True,
        "confirmation": "SEND " + campaign["id"],
    }
    form.update(overrides)
    return form


def make_release(phones, *, text=GOOD_TEXT, reference=APPROVAL_REFERENCE, consent=None):
    import bird_api

    phones = tuple(phones)
    consent = frozenset(phones if consent is None else consent)
    return bird_api.Release("campaign_test", text, phones, consent, frozenset(phones), 1, reference)


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.headers = {}
        self._payload = {} if payload is None else payload

    def json(self):
        return self._payload


class FakeBird:
    """Replaces the requests.Session inside a real BirdClient.

    Serves paginated audiences, suppressions, preferences and message records
    from memory, accepts batch submissions without sending anything, and
    records every request so tests can assert on what the app asked for.
    """

    def __init__(self, page_size=2):
        self.headers = {}
        self.page_size = page_size
        self.audiences = {}
        self.suppressions = []
        self.preferences = []
        self.messages = {}
        self.requests = []
        self.submissions = []
        self.submit_status = 202

    # Test setup helpers

    def add_audience(self, audience_id, phones):
        self.audiences[audience_id] = [
            {"contact": {"id": f"ct_{i}", **({"phone_number": p} if p else {})}}
            for i, p in enumerate(phones, 1)
        ]

    def suppress(self, number, *, originator=SENDER, blocking=True):
        self.suppressions.append({"destination": number, "originator": originator, "blocking": blocking})

    def revoke(self, number, *, sender_scope=None, status="revoked"):
        self.preferences.append({"channel": "sms", "handle": number, "status": status, "sender_scope": sender_scope})

    def deliver_all(self, cost):
        for message in self.messages.values():
            message.update(status="delivered", cost={"amount": cost, "currency_code": "USD"})

    def client(self, *, enable_send=False):
        import bird_api

        return bird_api.BirdClient(FAKE_KEY, allow_network=True, enable_send=enable_send, session=self)

    # The requests.Session interface that BirdClient uses

    def get(self, url, params=None, timeout=None, allow_redirects=True):
        path = self._path(url)
        params = dict(params or {})
        self.requests.append(("GET", path, params))
        if path == "/v1/sms/suppressions":
            return self._page(self.suppressions, params)
        if path == "/v1/preferences":
            return self._page(self.preferences, params)
        if path == "/v1/sms/messages":
            return self._page(list(self.messages.values()), params)
        if path.startswith("/v1/sms/messages/"):
            message = self.messages.get(path.rsplit("/", 1)[1])
            return FakeResponse(200, dict(message)) if message else FakeResponse(404)
        match = re.fullmatch(r"/v1/audiences/(\w+)/contacts", path)
        if match and match[1] in self.audiences:
            return self._page(self.audiences[match[1]], params)
        return FakeResponse(404)

    def post(self, url, data=None, headers=None, timeout=None, allow_redirects=True):
        path = self._path(url)
        self.requests.append(("POST", path, {}))
        body = json.loads(data)
        self.submissions.append({"path": path, "raw": data, "body": body, "headers": dict(headers or {})})
        if self.submit_status != 202:
            return FakeResponse(self.submit_status)
        accepted = []
        for message in body["messages"]:
            message_id = f"sms_{len(self.messages) + 1:04d}"
            self.messages[message_id] = {
                "id": message_id, "to": message["to"], "from": message["from"],
                "text": message["text"], "status": "accepted",
            }
            accepted.append({"id": message_id, "to": message["to"]})
        return FakeResponse(202, {"data": accepted, "summary": {"accepted_count": len(accepted)}})

    def _path(self, url):
        assert url.startswith(BIRD_BASE), url
        return url[len(BIRD_BASE):]

    def _page(self, rows, params):
        start = int(params.get("starting_after", 0))
        end = start + self.page_size
        return FakeResponse(200, {"data": rows[start:end], "next_cursor": str(end) if end < len(rows) else None})
