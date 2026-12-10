"""Shared fixtures.

Every test runs offline with a fake Bird session, a frozen clock and its own
temporary imports and state folders, so nothing is sent and nothing is
written inside the repository.
"""

import http.client
import ipaddress
import json
import os
import socket
import threading
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from support import FAKE_KEY, REVIEW_DEFAULTS, SENDER, FakeBird, write_csv

# Configure the app before it is imported. python-dotenv never overrides a
# variable that is already set, so these values also keep a local .env out of
# the tests. The imports folder is replaced per test below.
os.environ.update({
    "CAMPAIGN_DISK_ROOT": "",
    "CAMPAIGN_IMPORTS_DIR": "unused-replaced-per-test",
    "CAMPAIGN_BRAND": "Example Store",
    "CAMPAIGN_SEND_ENABLED": "false",
    "BIRD_API_KEY": FAKE_KEY,
    "BIRD_SENDER": SENDER,
    "BIRD_WORKSPACE_ID": "",
    "BIRD_ORGANIZATION_ID": "",
    "BIRD_CANDIDATE_AUDIENCE_ID": "adn_candidates",
    "BIRD_REVIEW_AUDIENCE_ID": "adn_consentreview",
    "BIRD_HISTORY_AUDIENCE_ID": "",
    "BIRD_FORMAT_AUDIENCE_ID": "",
})

import app  # noqa: E402
import bird_api  # noqa: E402
import campaigns  # noqa: E402
import connection  # noqa: E402
import jobs  # noqa: E402
import preflight  # noqa: E402

assert not app.DEMO and set(app.AUDIENCES) == {"candidates", "consent_review"}

# A Tuesday at 15:00 Central, inside the 14:00-17:00 sending window.
NOW = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)


def _is_loopback(host):
    if isinstance(host, bytes):
        host = host.decode()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Fail the test if anything tries to reach a non-loopback address."""
    attempts = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def check(host):
        if not _is_loopback(host):
            attempts.append(host)
            raise ConnectionRefusedError(f"Tests run offline; blocked a connection to {host!r}.")

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            check(address[0])
        return real_connect(sock, address)

    def connect_ex(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            check(address[0])
        return real_connect_ex(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host is not None:
            check(host)
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    # Connect directly, so a proxy on localhost cannot relay traffic past the guard.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    yield
    assert not attempts, f"Tests must not use the network: {attempts}"


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    """Point every module's imports and state folders at tmp_path."""
    imports, state = tmp_path / "imports", tmp_path / "state"
    imports.mkdir()
    for module in (app, preflight):
        monkeypatch.setattr(module, "IMPORTS", imports)
    for module in (app, preflight, connection, campaigns, jobs):
        monkeypatch.setattr(module, "STATE", state)
    monkeypatch.setenv("CAMPAIGN_SEND_ENABLED", "false")
    return SimpleNamespace(imports=imports, state=state)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class _FrozenTime:
    """Stands in for the time module inside bird_api (rate-limit bookkeeping)."""

    @staticmethod
    def time():
        return NOW.timestamp()

    @staticmethod
    def sleep(seconds):
        pass


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    monkeypatch.setattr(campaigns, "now_utc", lambda: NOW)
    monkeypatch.setattr(preflight, "datetime", _FrozenDatetime)
    monkeypatch.setattr(bird_api, "time", _FrozenTime)
    return NOW


@pytest.fixture
def bird():
    return FakeBird()


@pytest.fixture
def take_snapshot(bird, workspace):
    """Run the real audience check against a fake Bird candidates audience."""

    def take(phones, categories=None):
        # Source-audit category per phone; None leaves the phone out of the audit.
        categories = {p: (categories or {}).get(p, "subscribed_candidate") for p in phones if p}
        bird.add_audience("adn_candidates", phones)
        write_csv(workspace.imports / "source-audit.csv", ["phone_number", "category"],
                  [[p, c] for p, c in categories.items() if c is not None])
        return preflight.run(["candidates"], client=bird.client())

    return take


@pytest.fixture
def prepare_review():
    """Prepare a launch review (state "ready") from a snapshot."""

    def prepare(snapshot, **data):
        store = campaigns.Store()
        return store, store.create({**REVIEW_DEFAULTS, **data}, snapshot)

    return prepare


@pytest.fixture
def dashboard():
    """Serve the real request handler on an ephemeral loopback port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    def post(path, payload, *, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            conn.request("POST", path, json.dumps(payload), {
                # The handler only trusts its own local address and page session.
                "Host": f"{app.HOST}:{app.PORT}",
                "Origin": f"http://{app.HOST}:{app.PORT}",
                "X-Campaign-Session": app.TOKEN if token is None else token,
                "Content-Type": "application/json",
            })
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    yield post
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
