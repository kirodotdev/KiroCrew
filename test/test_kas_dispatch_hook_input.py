"""What the session handle gives the dashboard about a KAS sub-agent dispatch.

The parent's ``agent-subtask`` frames are taken for the roster and never reach the shared
parser, so the call's input and reply reach the hooks on the roster event of the frame that
carries them, and nowhere else. The permission request, the shell cache and the raw params
cache stay as they were: they decide the spawn governance and the durable grants.
"""

from __future__ import annotations

import pytest
from kas_dispatch_hook_helpers import (
    DROP,
    feed,
    handle,
    live_dispatch,
    not_found_frames,
    roster_rows,
    with_update,
)

from kiro_crew.acp.types import ACP_BACKEND_KIRO, EVENT_SUBAGENT_LIST, EVENT_TOOL_CALL

DISPATCH = live_dispatch()
CALL_ID = DISPATCH["call"]["params"]["update"]["toolCallId"]
RAW_INPUT = DISPATCH["call"]["params"]["update"]["rawInput"]
REPLY = DISPATCH["done"]["params"]["update"]["rawOutput"]


def _row(events, *, call=CALL_ID):
    rows = [r for r in roster_rows(events) if r.get("dispatch_call") == call]
    assert rows, "no roster row for the call"
    return rows[-1]


def test_the_parent_frame_carries_the_calls_input_on_its_roster_event():
    row = _row(feed(handle(), DISPATCH["call"]))
    assert row["input"] is DISPATCH["call"]["params"]["update"]["rawInput"]
    assert "finished" not in row and "output" not in row


def test_the_stored_row_holds_neither_the_input_nor_the_reply():
    h = handle()
    feed(h, DISPATCH["call"])
    feed(h, DISPATCH["done"])
    other = with_update(DISPATCH["call"], toolCallId="invoke_subagent_other")
    other["params"]["update"]["_meta"]["kiro"]["agentSubtaskId"] = "synthetic-id-9"
    rows = roster_rows(feed(h, other))
    first = [r for r in rows if r["dispatch_call"] == CALL_ID][0]
    assert "input" not in first and "output" not in first and "finished" not in first
    second = [r for r in rows if r["dispatch_call"] == "invoke_subagent_other"][0]
    assert second["input"] == RAW_INPUT


def test_the_permission_request_is_as_it_was():
    h = handle()
    feed(h, DISPATCH["call"])
    (event,) = feed(h, DISPATCH["request"])
    assert event.tool_input == ""
    assert event.raw_tool_params is None
    assert event.raw_params_trusted is False
    assert event.shell_classified is True
    assert event.is_shell is False
    assert event.tool_name == "use_subagent"
    assert event.spawn_target == "kirocrew-helper"
    assert not h._tool_call_is_shell and not h._tool_call_raw_params and not h._tool_call_inputs


def test_a_request_before_the_frame_still_classifies_and_the_frame_still_carries_the_input():
    h = handle()
    (event,) = feed(h, DISPATCH["request"])
    assert event.shell_classified is True and event.tool_name == "use_subagent"
    assert _row(feed(h, DISPATCH["call"]))["input"] == RAW_INPUT


@pytest.mark.parametrize("status", ["completed", "failed", "error", "cancelled", "refused"])
def test_a_closing_status_marks_the_row_finished_with_the_reply(status):
    frame = with_update(DISPATCH["done"], status=status)
    row = _row(feed(handle(), frame))
    assert row["finished"] is True
    assert row["output"] == REPLY


@pytest.mark.parametrize("status", ["pending", "in_progress", "working"])
def test_a_running_status_is_not_finished(status):
    row = _row(feed(handle(), with_update(DISPATCH["progress"], status=status)))
    assert "finished" not in row and "output" not in row


@pytest.mark.parametrize(
    ("raw_output", "expected"),
    [("", ""), (DROP, None), ({"a": 1}, None), (["x"], None), (7, None)],
)
def test_a_finished_call_without_a_text_reply_carries_no_reply(raw_output, expected):
    frame = with_update(DISPATCH["done"], rawOutput=raw_output)
    row = _row(feed(handle(), frame))
    assert row["finished"] is True
    if expected is None:
        assert "output" not in row
    else:
        assert row["output"] == expected


@pytest.mark.parametrize("raw_input", [DROP, None, "text", [], {}, ["a"]])
def test_an_input_that_is_not_a_non_empty_object_is_not_carried(raw_input):
    row = _row(feed(handle(), with_update(DISPATCH["call"], rawInput=raw_input)))
    assert "input" not in row


def test_a_frame_without_a_call_id_adds_nothing_and_does_not_raise():
    frame = with_update(DISPATCH["call"], toolCallId=DROP)
    rows = roster_rows(feed(handle(), frame))
    assert all("input" not in r and "finished" not in r for r in rows)


def test_the_failed_row_keeps_the_fields_the_card_reads():
    frames = not_found_frames()
    h = handle(session=frames[1]["params"]["sessionId"])
    row = _row(feed(h, frames[1]), call=frames[1]["params"]["update"]["toolCallId"])
    assert row["failure"] == "Agent 'kirocrew-helper' not found in registry"
    assert row["target"] == "kirocrew-helper"
    assert row["prompt"] and row["dispatch_call"]
    assert row["finished"] is True


def test_another_backend_reads_the_frame_as_a_tool_call_and_makes_no_roster():
    h = handle(ACP_BACKEND_KIRO)
    events = feed(h, DISPATCH["call"])
    assert [e.kind for e in events] == [EVENT_TOOL_CALL]
    assert events[0].tool_call_id == CALL_ID
    assert roster_rows(events) == []


def test_a_dispatch_the_roster_cap_refused_carries_nothing(monkeypatch):
    h = handle()
    monkeypatch.setattr(h, "_note_native_child", lambda sid: False)
    events = feed(h, DISPATCH["call"])
    assert [e.kind for e in events] == [EVENT_SUBAGENT_LIST]
    assert roster_rows(events) == []
