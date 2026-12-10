"""Audience check (preflight) over live Bird audience members, using the fake Bird."""

import stat

import phonenumbers
import pytest

import preflight
from support import phone, write_csv

BIRD_TEST_DESTINATION = "+15005550006"  # non-geographic test number used in campaigns.SANDBOX


def test_preflight_reads_every_page_and_merges_phones_shared_by_groups(bird, workspace):
    candidates = [phone(n) for n in range(101, 106)]
    review = [phone(104), phone(105), phone(106)]
    bird.add_audience("adn_candidates", candidates)
    bird.add_audience("adn_consentreview", review)
    write_csv(workspace.imports / "source-audit.csv", ["phone_number", "category"],
              [[p, "subscribed_candidate"] for p in candidates + review])

    snapshot = preflight.run(["consent_review", "candidates"], client=bird.client())

    cursors = [params.get("starting_after") for method, path, params in bird.requests
               if path == "/v1/audiences/adn_candidates/contacts"]
    assert cursors == [None, "2", "4"]  # five members, two per page
    assert snapshot["audiences"] == ["candidates", "consent_review"]
    assert [(g["key"], g["members"]) for g in snapshot["groups"]] == [("candidates", 5), ("consent_review", 3)]
    assert snapshot["source_members"] == 8
    assert snapshot["unique_phones"] == 6
    assert [r["phone"] for r in snapshot["recipients"]] == [phone(n) for n in range(101, 107)]
    shared = next(r for r in snapshot["recipients"] if r["phone"] == phone(104))
    assert shared["groups"] == ["candidates", "consent_review"]
    assert snapshot["counts"] == {"us_not_blocked": 6, "source_positive_candidate": 6}

    # The full snapshot stays private; the dashboard summary has no recipients.
    saved = workspace.state / "snapshots" / (snapshot["id"] + ".json")
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert preflight.load(snapshot["id"]) == snapshot
    summary = preflight.public(snapshot)
    assert "recipients" not in summary and summary["digest"] == snapshot["digest"]


def test_preflight_holds_back_ineligible_numbers_and_flags_consent(bird, take_snapshot, monkeypatch):
    real_region = phonenumbers.region_code_for_number

    def region(number):
        # Keep real foreign numbers out of the repo: treat one fictional number as Canadian.
        e164 = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
        return "CA" if e164 == phone(199) else real_region(number)

    monkeypatch.setattr(phonenumbers, "region_code_for_number", region)
    bird.suppress(phone(104))  # sender suppression
    bird.revoke(phone(105))  # revoked SMS preference
    members = [
        phone(101),  # subscribed in the source audit
        phone(102),  # other source category
        phone(103),  # missing from the source audit
        phone(104), phone(105),
        "+1202555010",  # one digit short
        BIRD_TEST_DESTINATION,  # valid, but not a mobile numbering type
        phone(199),  # outside the US
        None,  # member without a phone number
    ]

    snapshot = take_snapshot(members, categories={phone(102): "purchase_history", phone(103): None})

    assert snapshot["source_members"] == 9
    assert snapshot["unique_phones"] == 8
    assert snapshot["counts"] == {
        "us_not_blocked": 3,
        "source_positive_candidate": 1,
        "consent_review_required": 2,
        "active_opt_out": 2,
        "invalid": 1,
        "non_mobile_numbering_type": 1,
        "outside_us": 1,
    }
    assert [(r["phone"], r["source_category"], r["requires_consent_review"]) for r in snapshot["recipients"]] == [
        (phone(101), "subscribed_candidate", False),
        (phone(102), "purchase_history", True),
        (phone(103), "not_in_original_import", True),
    ]


def test_preflight_rejects_unknown_or_missing_audiences(bird):
    for keys in ([], ["everyone"], "candidates"):
        with pytest.raises(ValueError, match="Choose a known audience"):
            preflight.run(keys, client=bird.client())
    assert bird.requests == []
