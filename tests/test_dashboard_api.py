"""Dashboard endpoints served by the real handler on a loopback test server."""

import sqlite3
from contextlib import closing

from support import GOOD_TEXT, approval_form, phone, write_csv


def test_draft_endpoint_rejects_a_message_without_stop(dashboard, workspace):
    write_csv(workspace.imports / "candidates.csv", ["phone_number"], [[phone(101)], [phone(102)]])
    drafts_db = workspace.state / "drafts.sqlite3"

    status, body = dashboard("/api/drafts", {"name": "Winter", "text": GOOD_TEXT, "audiences": ["candidates"]},
                             token="not-the-page-session")
    assert status == 403 and body["error"] == "Open the campaign page first."

    status, body = dashboard("/api/drafts", {"name": "Winter", "text": "Example Store: new arrivals are in.",
                                             "audiences": ["candidates"]})
    assert status == 400 and body["error"] == "Include the STOP opt-out instruction."
    assert not drafts_db.exists()

    status, body = dashboard("/api/drafts", {"name": "Winter", "text": GOOD_TEXT, "audiences": ["candidates"]})
    assert status == 201
    assert body["plan"]["draft_issues"] == [] and body["plan"]["unique_formatted_numbers"] == 2
    with closing(sqlite3.connect(drafts_db)) as conn:
        assert conn.execute("SELECT id, name FROM drafts").fetchall() == [(body["id"], "Winter")]


def test_approve_endpoint_records_its_own_approval_reference(dashboard, take_snapshot, prepare_review, monkeypatch):
    monkeypatch.setenv("CAMPAIGN_SEND_ENABLED", "true")
    store, campaign = prepare_review(take_snapshot([phone(101), phone(102)]))
    path = f"/api/campaigns/{campaign['id']}/approve"
    form = approval_form(campaign, approval_reference="Supplied by the browser")

    status, body = dashboard(path, {**form, "confirmation": "SEND"})
    assert status == 400 and "exact release confirmation" in body["error"]
    assert store.get(campaign["id"])["state"] == "ready"

    status, body = dashboard(path, form)
    assert status == 200 and body["state"] == "scheduled"
    assert body["approval"]["reference"] == "Confirmed in the local launch review"
    assert store.get(campaign["id"])["approval"]["reference"] == "Confirmed in the local launch review"
