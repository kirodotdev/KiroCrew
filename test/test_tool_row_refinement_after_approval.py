"""A refinement that lands after a person approved the call patches the call's drawn row.

An approval appends a hidden ``Approved:`` sibling under the call's ``tool_call_id``
(``permission_prompt.py``). The drawn pill is the ``Tool:`` row, and on a reload the
pill reads its title from that row's content and its arguments and purpose from that
row's ``meta`` (``ToolCallLine.tsx`` ``readToolEntry``, the no-log-entry branch).
OpenCode 1.19.6 under ``permission: ask`` sends an MCP call's arguments only on the
``in_progress`` ``tool_call_update`` after the answer
(``test/fixtures/acp_frames/opencode/crew-oauth-bridge-args-live.jsonl``), so that
refinement must reach the ``Tool:`` row, stored and live.
"""

from __future__ import annotations

import json

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _complete,
    _drive,
    _permission,
    _runner_state,
    _set_stream,
    _slot,
)

from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
)
from kiro_crew.providers.base import LLMEvent
from kiro_crew.tool_row_prefix import tool_row, tool_row_kind

_TCID = "call_live_1"
_ARGS = json.dumps({"owner": "o", "issue_number": 7, "purpose": "Look up issue 7"}, indent=2)


def _frames(update_title: str = "probe_lookup") -> list[LLMEvent]:
    # The frames OpenCode sends for one MCP call under `permission: ask`, as the
    # ACP parser turns them into events: the call with empty arguments, the
    # permission request (also empty), then the refinement carrying the arguments.
    return [
        LLMEvent(
            kind=EVENT_TOOL_CALL,
            title="probe_lookup",
            tool_kind="other",
            tool_call_id=_TCID,
        ),
        _permission(
            title="probe_lookup",
            tool_kind="other",
            tool_call_id=_TCID,
            is_shell=False,
        ),
        LLMEvent(
            kind=EVENT_TOOL_CALL_UPDATE,
            title=update_title,
            tool_kind="other",
            tool_input=_ARGS,
            tool_purpose="Look up issue 7",
            tool_call_id=_TCID,
        ),
        _complete(),
    ]


async def _answered_turn(tmp_path, frames, outcome="approved", slot=None):
    state, client = _runner_state(tmp_path)
    slot = slot if slot is not None else _slot()
    _set_stream(client, frames)
    state.push_slots_update.side_effect = lambda: _answer_card(slot, outcome)
    await _drive(state, slot)
    return state, client, slot


async def _approved_turn(tmp_path, frames, slot=None):
    state, client, slot = await _answered_turn(tmp_path, frames, slot=slot)
    client.approve_tool.assert_awaited_once_with("req-cov-1")
    return state, slot


def _row_patches(state, row):
    return [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args[0] == "chat_message_update" and c.args[1].get("ts") == row["ts"]
    ]


def _rows(slot):
    return [
        m
        for m in slot.messages
        if m.get("role") == "tool" and m.get("meta", {}).get("tool_call_id") == _TCID
    ]


@pytest.mark.asyncio
async def test_arguments_after_approval_reach_the_drawn_row(tmp_path):
    _state, slot = await _approved_turn(tmp_path, _frames())
    rows = _rows(slot)
    assert [tool_row_kind(r["content"]) for r in rows] == ["call", "approved"]
    call_row = rows[0]
    # What a reload draws: the pill's details panel and its purpose label.
    assert '"issue_number": 7' in call_row["meta"].get(
        "input", ""
    ), "the arguments the live pill showed are not on the drawn row, so a reload shows none"
    assert call_row["meta"].get("purpose") == "Look up issue 7"


@pytest.mark.asyncio
async def test_a_refined_title_after_approval_reaches_the_drawn_row(tmp_path):
    _state, slot = await _approved_turn(tmp_path, _frames(update_title="Look up o#7"))
    call_row, approved_row = _rows(slot)
    assert call_row["content"] == tool_row("call", "Look up o#7")
    # The hidden sibling keeps its lead.
    assert tool_row_kind(approved_row["content"]) == "approved"


@pytest.mark.asyncio
async def test_the_live_patch_names_the_drawn_row(tmp_path):
    state, slot = await _approved_turn(tmp_path, _frames(update_title="Look up o#7"))
    call_row = _rows(slot)[0]
    frames = [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args[0] == "chat_message_update" and "issue_number" in json.dumps(c.args[1])
    ]
    # The open tab applies a tool_call_id patch to the NEWEST row holding the id
    # (sseChatMessageUpdate), which is the hidden sibling; the drawn row needs a
    # patch that names it by its ts.
    by_ts = [f for f in frames if f.get("ts") == call_row["ts"] and "tool_call_id" not in f]
    assert by_ts, f"no live patch names the drawn row: {frames}"
    assert by_ts[0]["content"] == tool_row("call", "Look up o#7")
    assert '"issue_number": 7' in by_ts[0]["meta"]["input"]


@pytest.mark.asyncio
async def test_without_an_approval_the_one_row_is_patched_as_before(tmp_path):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    frames = [f for f in _frames(update_title="Look up o#7") if f.kind != EVENT_PERMISSION_REQUEST]
    _set_stream(client, frames)
    await _drive(state, slot)
    (row,) = _rows(slot)
    assert row["content"] == tool_row("call", "Look up o#7")
    assert '"issue_number": 7' in row["meta"]["input"]
    patches = [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args[0] == "chat_message_update" and c.args[1].get("tool_call_id") == _TCID
    ]
    assert len(patches) == 1


@pytest.mark.asyncio
async def test_a_refused_call_keeps_its_rows_as_before(tmp_path):
    state, client, slot = await _answered_turn(
        tmp_path, _frames(update_title="Look up o#7"), outcome="rejected"
    )
    client.approve_tool.assert_not_awaited()
    # The refusal row does not hold the id, so the call row is the newest match
    # and the id-keyed patch refines it, as it did before.
    (row,) = _rows(slot)
    assert row["content"] == tool_row("call", "Look up o#7")
    assert any(
        tool_row_kind(m.get("content", "") or "") == "refused"
        for m in slot.messages
        if m.get("role") == "tool"
    )
    # Only an approval row sends the row-keyed copy.
    assert _row_patches(state, row) == []


@pytest.mark.asyncio
async def test_an_earlier_turns_row_holding_the_id_is_left_alone(tmp_path):
    # A backend can reuse a tool_call_id an earlier turn's row holds; that row
    # names another call, so this turn's refinement must not reach it.
    slot = _slot()
    earlier = {
        "role": "tool",
        "content": tool_row("call", "probe_lookup"),
        "ts": "2026-01-01T00:00:00",
        "meta": {"tool_call_id": _TCID, "mid": "m-earlier", "input": "{}"},
    }
    slot.messages.append(earlier)
    frames = [f for f in _frames(update_title="Look up o#7") if f.kind != EVENT_TOOL_CALL]
    state, slot = await _approved_turn(tmp_path, frames, slot=slot)
    assert tool_row_kind(_rows(slot)[-1]["content"]) == "approved"
    assert earlier["content"] == tool_row("call", "probe_lookup")
    assert earlier["meta"]["input"] == "{}"
    assert _row_patches(state, earlier) == []
