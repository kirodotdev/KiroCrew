"""The live ``tool_result`` frame says whether the call has RETURNED.

A shell's streamed stdout reaches the runner as status-less, non-final
``EVENT_TOOL_RESULT`` frames while the command still runs. The crewmate chat's
one live status line (``useSlotActivity``) reads a returned call as "the model
is thinking again", so a frame that cannot be told apart from the final result
flipped a long build's line to "Thinking" at its first line of output, and the
crewmate looked stuck. ``final`` is what lets the client tell them apart.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_nothing_to_do_directive import _core_call, _drive_turn, _result, _stub_state

from kiro_crew import session_directive
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)


def _frames(state) -> list[dict]:
    return [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args and c.args[0] == "tool_result"
    ]


@pytest.mark.asyncio
async def test_streamed_output_is_not_final_and_the_completed_frame_is(tmp_path, monkeypatch):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("tool-frame-build")
    slot._titled = True
    events = [
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="tc-build", title="Running: make test", is_shell=True
        ),
        # Mid-stream stdout: no status, not final.
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-build", tool_output="collecting"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="tc-build",
            tool_output="12 passed",
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="tc-fail", title="Running: false", is_shell=True
        ),
        # A FAILED call has returned too, though `tool_final` is for success only.
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-fail", tool_status="failed"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    await _drive_turn(state, slot, events, monkeypatch, self_wake=False)
    by_id = [(f["tool_call_id"], f["final"]) for f in _frames(state)]
    assert by_id == [("tc-build", False), ("tc-build", True), ("tc-fail", True)], by_id


@pytest.mark.asyncio
async def test_only_a_terminal_frame_marks_the_row_done(tmp_path, monkeypatch):
    # A reload reads ``meta.done`` as "the call returned", so streamed stdout
    # must leave a still-running shell's row open.
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("tool-frame-done")
    slot._titled = True
    events = [
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="tc-long", title="Running: make", is_shell=True
        ),
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-long", tool_output="building"),
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-ok", title="Running: true", is_shell=True),
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-ok", tool_output="half"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="tc-ok", tool_final=True, tool_status="completed"
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    await _drive_turn(state, slot, events, monkeypatch, self_wake=False)
    done = {
        m["meta"]["tool_call_id"]: m["meta"].get("done") is True
        for m in slot.messages
        if m.get("role") == "tool"
    }
    assert done == {"tc-long": False, "tc-ok": True}, done


@pytest.mark.asyncio
async def test_the_text_after_tools_sweep_closes_calls_as_final(tmp_path, monkeypatch):
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("tool-frame-sweep")
    slot._titled = True
    events = [
        AcpEvent(
            kind=EVENT_TOOL_CALL, tool_call_id="tc-quiet", title="Running: true", is_shell=True
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    await _drive_turn(state, slot, events, monkeypatch, self_wake=False)
    swept = [f for f in _frames(state) if f["tool_call_id"] == "tc-quiet"]
    assert swept and all(f["final"] is True for f in swept), swept


def _failed_rows(state, slot) -> tuple[set[str], set[str]]:
    """The calls marked as failed on the stored rows, and those the open page was told of."""
    rows = [m for m in slot.messages if m.get("role") == "tool"]
    patched = {
        c.args[1]["ts"]
        for c in state.broadcast_ws.call_args_list
        if c.args and c.args[0] == "chat_message_update" and c.args[1]["meta"].get("tool_failed")
    }
    call = {str(m.get("ts")): m["meta"]["tool_call_id"] for m in rows}
    stored = {m["meta"]["tool_call_id"] for m in rows if m["meta"].get("tool_failed")}
    return stored, {call[ts] for ts in patched}


@pytest.mark.asyncio
async def test_a_call_that_failed_is_marked_on_its_row(tmp_path, monkeypatch):
    # Its text is no sign: a file that was read can say the same.
    said = "Error: no such file"
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("tool-frame-failed")
    slot._titled = True
    slot.append("tool", "Tool: earlier", "msg msg-tool", meta={"tool_call_id": "tc-late"})
    slot.messages[-1]["ts"] = "2026-01-01T00:00:00+00:00"
    calls = [
        AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tcid, title="Reading a.txt")
        for tcid in ("tc-read", "tc-fail", "tc-app", "tc-app-ok", "tc-late")
    ]
    events = [
        *calls,
        _result(said, "tc-read"),
        AcpEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="tc-fail", tool_output=said, tool_status="failed"
        ),
        # The engine calls it completed, and the server's own answer says that it failed.
        *(
            replace(_result(said, tcid), mcp_app={"result": {"isError": error}})
            for tcid, error in (("tc-app", True), ("tc-app-ok", False))
        ),
        # Text closes the calls before it; the failure of one comes after that.
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="It is not there."),
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-late", tool_status="failed"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    await _drive_turn(state, slot, events, monkeypatch, self_wake=False)
    assert _failed_rows(state, slot) == ({"tc-fail", "tc-app", "tc-late"},) * 2
    assert "tool_failed" not in slot.messages[0]["meta"], "an earlier call of the same id"


@pytest.mark.asyncio
@pytest.mark.parametrize("named_by_a_person", [True, False])
@pytest.mark.parametrize("closed_by", ["its result", "the text after it"])
async def test_a_chat_change_that_was_not_applied_is_marked(
    tmp_path, monkeypatch, named_by_a_person, closed_by
):
    # The tool completes with "requested"; whether the title changed is known only here.
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("tool-frame-rename")
    slot._titled = True
    slot.title = "Before"
    slot._title_origin = "user" if named_by_a_person else "auto"
    marker = session_directive.encode("chat_rename", {"title": "After"}, "Rename requested.")
    events = [
        _core_call("chat_rename", "tc-name"),
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-name", tool_output=marker),
        *([_result(marker, "tc-name")] if closed_by == "its result" else []),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    await _drive_turn(state, slot, events, monkeypatch, self_wake=False)
    assert slot.title == ("Before" if named_by_a_person else "After")
    assert _failed_rows(state, slot) == (({"tc-name"} if named_by_a_person else set()),) * 2
