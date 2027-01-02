"""The purpose note a harness asks the model to add to a tool call
(``__tool_use_purpose``) is dropped by the shared argument check, never refused
as an unknown field: ``cron_add`` refused it, and so did every core tool."""

from __future__ import annotations

import pytest

from kiro_crew import mcp_cron
from kiro_crew.acp.types import TOOL_PURPOSE_KEYS
from kiro_crew.mcp_tools import control
from kiro_crew.validation import validate_tool_args
from kiro_crew.validation_parts import field_engine


@pytest.mark.parametrize("key", TOOL_PURPOSE_KEYS)
def test_cron_add_drops_the_purpose_note(key):
    cleaned = mcp_cron._validate_args(
        "cron_add", {"name": "remind", "message": "go", "every": 120, key: "Remind me"}
    )
    assert key not in cleaned
    assert cleaned["name"] == "remind"


@pytest.mark.parametrize("key", TOOL_PURPOSE_KEYS)
def test_a_core_tool_drops_the_purpose_note(key):
    cleaned = validate_tool_args({"seconds": 60, "reason": "ci", key: "Wait"}, control.WAIT_SCHEMA)
    assert cleaned == {"seconds": 60, "reason": "ci"}


def test_another_unknown_field_is_still_refused():
    with pytest.raises(Exception, match="unknown field"):
        validate_tool_args({"seconds": 60, "reason": "ci", "__other": 1}, control.WAIT_SCHEMA)


def test_the_dropped_keys_are_the_harness_purpose_keys():
    assert field_engine._TOOL_PURPOSE_KEYS == frozenset(TOOL_PURPOSE_KEYS)
