"""The allowlist and tracked-channel lists stay inside Slack's 50-block message limit."""

import pytest

from kiro_crew.slack.blocks import allowlist_list_block, channel_list_block


@pytest.mark.parametrize("build", [allowlist_list_block, channel_list_block])
def test_long_list_leaves_room_for_the_removal_note(build):
    blocks = build([f"U{i:04d}" for i in range(120)])
    assert len(blocks) + 1 <= 50
    assert "73 more" in blocks[-1]["elements"][0]["text"]


@pytest.mark.parametrize("build", [allowlist_list_block, channel_list_block])
def test_short_list_has_no_more_row(build):
    assert len(build(["U1", "U2"])) == 3


def test_review_edit_modal_warns_when_the_draft_is_cut():
    from kiro_crew.slack.blocks import review_edit_modal

    long = review_edit_modal("x" * 3500, "C|1.0|k")["blocks"][0]
    assert len(long["element"]["initial_value"]) == 3000
    assert "3500" in long["hint"]["text"]
    assert "hint" not in review_edit_modal("short", "C|1.0|k")["blocks"][0]


@pytest.mark.parametrize("build", [allowlist_list_block, channel_list_block])
def test_a_list_of_48_shows_every_entry(build):
    blocks = build([f"U{i:04d}" for i in range(48)])
    assert len(blocks) == 49  # header + 48 rows; the removal note makes 50
    assert blocks[-1]["type"] == "section"


@pytest.mark.parametrize("build", [allowlist_list_block, channel_list_block])
def test_a_list_of_49_is_capped_with_a_more_row(build):
    blocks = build([f"U{i:04d}" for i in range(49)])
    assert len(blocks) + 1 <= 50
    assert "2 more" in blocks[-1]["elements"][0]["text"]
