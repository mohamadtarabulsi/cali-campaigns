"""The owner approval step in launch review (Store.approve)."""

import pytest

import bird_api
from support import APPROVAL_REFERENCE, approval_form, make_release, phone


def test_approval_requires_every_confirmation(take_snapshot, prepare_review, monkeypatch, frozen_clock):
    monkeypatch.setenv("CAMPAIGN_SEND_ENABLED", "true")
    snapshot = take_snapshot([phone(101), phone(102), phone(103)], categories={phone(103): "purchase_history"})
    store, campaign = prepare_review(snapshot)
    assert campaign["state"] == "ready" and campaign["consent_review_required"] == 1
    form = approval_form(campaign, confirm_review_history=True, approval_reference=APPROVAL_REFERENCE)

    incomplete = [
        ({"review_digest": "0" * 64}, "Reopen the current launch review"),
        ({"confirm_message": False}, "Confirm the recipients, message and cost allowance"),
        ({"confirm_recipients": "yes"}, "Confirm the recipients, message and cost allowance"),
        ({"confirm_review_history": None}, "current-consent confirmation"),
        ({"confirmation": "SEND"}, "exact release confirmation"),
        ({"confirmation": "send " + campaign["id"]}, "exact release confirmation"),
        ({"confirm_wallet": None}, "Bird balance can fund this broadcast"),
    ]
    for change, error in incomplete:
        with pytest.raises(ValueError, match=error):
            store.approve(campaign["id"], {**form, **change})
        assert store.get(campaign["id"])["approval"] is None

    approved = store.approve(campaign["id"], form)
    assert approved["state"] == "scheduled"
    assert approved["approval"]["reference"] == APPROVAL_REFERENCE
    assert approved["approval"]["review_digest"] == campaign["review_digest"]
    assert approved["approval"]["review_history_acknowledged"] is True
    assert approved["approval"]["approved_at"] == frozen_clock.isoformat()
    with pytest.raises(ValueError, match="already queued"):
        store.approve(campaign["id"], form)


def test_budget_shortfall_needs_an_explicit_partial_approval(take_snapshot, prepare_review, monkeypatch):
    monkeypatch.setenv("CAMPAIGN_SEND_ENABLED", "true")
    snapshot = take_snapshot([phone(101), phone(102), phone(103)])
    store, campaign = prepare_review(snapshot, budget_usd="0.02", segment_allowance_usd="0.01")
    assert campaign["planned_cost_allowance_usd"] == "0.03"
    assert campaign["budget_covers_selected"] is False

    with pytest.raises(ValueError, match=r"need \$0\.03 at your planning allowance"):
        store.approve(campaign["id"], approval_form(campaign))
    approved = store.approve(campaign["id"], approval_form(campaign, confirm_partial_budget=True))
    assert approved["state"] == "scheduled"


def test_sending_disabled_blocks_approval_and_submission(bird, take_snapshot, prepare_review, workspace):
    # CAMPAIGN_SEND_ENABLED is "false", as in .env.example.
    store, campaign = prepare_review(take_snapshot([phone(101)]))
    assert campaign["live_sending_enabled"] is False

    with pytest.raises(ValueError, match="Sending is disabled"):
        store.approve(campaign["id"], approval_form(campaign))
    assert store.get(campaign["id"])["state"] == "ready"

    read_only = bird.client()
    requests_before = len(bird.requests)
    with pytest.raises(bird_api.Disconnected):
        read_only.submit(b"{}", "cg-batch/test")
    ledger = bird_api.DispatchLedger(workspace.state / "dispatch.sqlite3")
    try:
        with pytest.raises(bird_api.Disconnected):
            ledger.dispatch(read_only, make_release([phone(101)]))
    finally:
        ledger.conn.close()
    assert len(bird.requests) == requests_before
    assert bird.submissions == []
