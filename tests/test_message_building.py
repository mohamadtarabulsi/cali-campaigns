"""Message rules and the local draft preview (app.prepare)."""

import pytest

import app
from support import GOOD_TEXT, phone, write_csv


def test_message_must_name_the_brand():
    assert app.identifies_brand("EXAMPLE STORE: new arrivals are in. Reply STOP to opt out.")
    assert not app.identifies_brand("New arrivals are in. Reply STOP to opt out.")


def test_stop_instruction_must_be_a_whole_word():
    for text in ("Reply STOP to opt out.", "reply stop to end", "Text STOP."):
        assert app.has_stop_instruction(text), text
    for text in ("Nonstop deals all week", "Our unstoppable lineup", "Reply STOPALL to end"):
        assert not app.has_stop_instruction(text), text


def test_segments_follow_gsm7_and_unicode_limits():
    assert app.segment_info("")["segments"] == 0
    assert app.segment_info("a" * 160) == {"encoding": "GSM-7", "characters": 160, "units": 160, "segments": 1}
    assert app.segment_info("a" * 161)["segments"] == 2  # 153-unit parts once split
    assert app.segment_info("a" * 307)["segments"] == 3
    assert app.segment_info("€" * 80)["units"] == 160  # extended characters take two units
    assert app.segment_info("€" * 81)["segments"] == 2
    assert app.segment_info("✓" * 70) == {"encoding": "Unicode", "characters": 70, "units": 70, "segments": 1}
    assert app.segment_info("✓" * 71)["segments"] == 2  # 67-unit parts once split
    assert app.segment_info("✓" * 135)["segments"] == 3
    assert app.segment_info("😀" * 35)["units"] == 70  # emoji count as two UTF-16 units


def test_prepare_counts_source_records_and_lists_draft_issues(workspace):
    write_csv(workspace.imports / "candidates.csv", ["phone_number"], [
        [phone(101)], [phone(102)], [phone(101)],  # one duplicate
        ["202-555-0103"], ["+1 202 555 0104"],  # not E.164
    ])

    plan = app.prepare({"text": "New arrivals are in.", "audiences": ["candidates"]})
    assert plan["source_records"] == 5
    assert plan["unique_formatted_numbers"] == 2
    assert plan["duplicate_records"] == 1
    assert plan["invalid_format_records"] == 2
    assert plan["draft_issues"] == ["Identify Example Store in the message.", "Include the STOP opt-out instruction."]
    assert plan["sending_enabled"] is False

    ok = app.prepare({"text": GOOD_TEXT, "audiences": ["candidates", "candidates"]})
    assert ok["draft_issues"] == []
    assert ok["audiences"] == ["candidates"]
    assert ok["sms"]["segments"] == 1
    assert ok["source_segment_upper_count"] == 2
    assert app.prepare({"text": GOOD_TEXT, "audiences": ["candidates"]})["digest"] == ok["digest"]
    assert plan["digest"] != ok["digest"]

    long_text = GOOD_TEXT + " " + "x" * (12 * 153)
    assert "Bird supports at most 12 segments per SMS request." in app.prepare(
        {"text": long_text, "audiences": ["candidates"]})["draft_issues"]


def test_prepare_rejects_unknown_audiences_and_oversized_text(workspace):
    write_csv(workspace.imports / "candidates.csv", ["phone_number"], [[phone(101)]])
    for audiences in ([], ["everyone"], "candidates", ["candidates", "history_review"]):
        with pytest.raises(ValueError, match="Choose an imported audience"):
            app.prepare({"text": GOOD_TEXT, "audiences": audiences})
    with pytest.raises(ValueError, match="at most 2,000 characters"):
        app.prepare({"text": "x" * 2001, "audiences": ["candidates"]})
    with pytest.raises(ValueError, match="at most 2,000 characters"):
        app.prepare({"text": None, "audiences": ["candidates"]})
