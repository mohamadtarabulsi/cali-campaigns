"""Opt-outs: provider suppressions, revoked preferences and the STOP requirement."""

import json

import pytest

import bird_api
import campaigns
from support import GOOD_TEXT, OTHER_SENDER, REVIEW_DEFAULTS, SENDER, make_release, phone


def test_blocked_numbers_merge_sender_suppressions_and_revoked_preferences(bird):
    bird.suppress(phone(101))
    bird.suppress(phone(102), blocking=False)
    bird.suppress(phone(103), originator=OTHER_SENDER)
    bird.revoke(phone(104))
    bird.revoke(phone(105), sender_scope=SENDER)
    bird.revoke(phone(106), sender_scope=OTHER_SENDER)
    bird.revoke(phone(107), status="granted")

    assert bird.client().blocked_numbers() == {phone(101), phone(104), phone(105)}
    asked = {(path, params.get("originator"), params.get("channel")) for _, path, params in bird.requests}
    assert asked == {("/v1/sms/suppressions", SENDER, None), ("/v1/preferences", None, "sms")}


def test_message_without_stop_is_rejected_at_launch_review_and_release(take_snapshot):
    snapshot = take_snapshot([phone(101)])
    store = campaigns.Store()
    no_stop = "Example Store: nonstop new arrivals all week."

    with pytest.raises(ValueError, match="STOP instruction"):
        store.create({**REVIEW_DEFAULTS, "text": no_stop}, snapshot)
    assert store.list() == []

    with pytest.raises(ValueError, match="STOP wording"):
        make_release([phone(101)], text=no_stop).body()
    with pytest.raises(ValueError, match="owner approval reference"):
        make_release([phone(101)], reference=" ").body()
    with pytest.raises(ValueError, match="lacks confirmed consent"):
        make_release([phone(101), phone(102)], consent=[phone(101)]).body()

    body = json.loads(make_release([phone(101)]).body())
    assert body == {"messages": [{
        "to": phone(101), "from": SENDER, "text": GOOD_TEXT, "category": "marketing",
        "options": {"smart_encoding": False}, "reference": "campaign_test",
        "tags": [{"name": "campaign", "value": "campaign_test"}],
    }]}


def test_dispatch_refuses_a_batch_with_an_active_opt_out(bird, workspace):
    bird.revoke(phone(102))
    ledger = bird_api.DispatchLedger(workspace.state / "dispatch.sqlite3")
    try:
        with pytest.raises(ValueError, match="active opt-out"):
            ledger.dispatch(bird.client(enable_send=True), make_release([phone(101), phone(102)]))
        assert ledger.conn.execute("SELECT count(*) FROM batches").fetchone()[0] == 0
    finally:
        ledger.conn.close()
    assert bird.submissions == []
