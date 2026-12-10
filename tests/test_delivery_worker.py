"""The delivery worker after approval, with every Bird call answered by the fake."""

import hashlib
from datetime import timedelta

import pytest

import bird_api
from support import GOOD_TEXT, SENDER, approval_form, make_release, phone


def test_worker_sends_the_pilot_then_waits_for_owner_review(
        bird, take_snapshot, prepare_review, monkeypatch, frozen_clock):
    monkeypatch.setenv("CAMPAIGN_SEND_ENABLED", "true")
    members = [phone(n) for n in range(101, 106)]
    bird.suppress(members[4])  # opted out before the audience check
    snapshot = take_snapshot(members)
    assert [r["phone"] for r in snapshot["recipients"]] == members[:4]
    store, campaign = prepare_review(snapshot, pilot_limit=2)
    store.approve(campaign["id"], approval_form(campaign))
    bird.revoke(members[0])  # opts out after approval, before the pilot goes out
    client = bird.client(enable_send=True)

    first = store.tick(campaign["id"], client, at=frozen_clock)

    assert first["state"] == "running" and first["send_count"] == 2
    assert len(bird.submissions) == 1
    batch = bird.submissions[0]
    assert batch["path"] == "/v1/sms/batches"
    assert batch["headers"]["Idempotency-Key"] == "cg-batch/" + hashlib.sha256(batch["raw"]).hexdigest()
    assert [m["to"] for m in batch["body"]["messages"]] == [members[1], members[2]]
    assert {(m["from"], m["text"], m["reference"], m["category"]) for m in batch["body"]["messages"]} == {
        (SENDER, GOOD_TEXT, campaign["id"], "marketing")}
    assert store.counts(campaign["id"]) == {"accepted": 2, "blocked": 1, "pending": 1}

    # Delivery reports arrive; the next check stops at the pilot.
    bird.deliver_all(cost="0.01")
    held = store.tick(campaign["id"], client, at=frozen_clock + timedelta(minutes=1))
    assert held["state"] == "pilot_review"
    assert held["observed_cost_usd"] == held["reserved_usd"] == "0.02"
    store.tick(campaign["id"], client, at=frozen_clock + timedelta(minutes=2))
    assert len(bird.submissions) == 1

    # Only the owner's resume releases the rest.
    store.action(campaign["id"], "resume")
    resumed = store.tick(campaign["id"], client, at=frozen_clock + timedelta(minutes=3))
    assert resumed["state"] == "running" and resumed["send_count"] == 3
    assert [m["to"] for m in bird.submissions[1]["body"]["messages"]] == [members[3]]
    keys = {s["headers"]["Idempotency-Key"] for s in bird.submissions}
    assert len(keys) == 2
    sent = {m["to"] for s in bird.submissions for m in s["body"]["messages"]}
    assert sent.isdisjoint({members[0], members[4]})


def test_dispatch_ledger_never_resubmits_a_batch(bird, workspace):
    client = bird.client(enable_send=True)
    ledger = bird_api.DispatchLedger(workspace.state / "dispatch.sqlite3")
    try:
        release = make_release([phone(101), phone(102)])
        assert ledger.dispatch(client, release) == ["sms_0001", "sms_0002"]
        assert ledger.dispatch(client, release) == ["sms_0001", "sms_0002"]
        assert len(bird.submissions) == 1
        key = bird.submissions[0]["headers"]["Idempotency-Key"]
        assert key == "cg-batch/" + hashlib.sha256(release.body()).hexdigest()

        # An ambiguous server error is recorded and never replayed automatically.
        bird.submit_status = 500
        uncertain = make_release([phone(103)])
        with pytest.raises(bird_api.BirdError):
            ledger.dispatch(client, uncertain)
        bird.submit_status = 202
        with pytest.raises(bird_api.NeedsReconciliation):
            ledger.dispatch(client, uncertain)

        # A recipient already reserved for this campaign cannot go out again.
        with pytest.raises(bird_api.NeedsReconciliation, match="already reserved"):
            ledger.dispatch(client, make_release([phone(101), phone(104)]))
    finally:
        ledger.conn.close()
    assert len(bird.submissions) == 2
