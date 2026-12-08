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
