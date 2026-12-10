"""A stuck-turn notice posted while a reply streams keeps the reply where it streamed.

The stuck-turn hook (``session_events._on_stuck_turn``) appends its notice row to
the chat while the turn is still open: the notice itself says nothing was
cancelled, and a parked turn often resumes. A row appended below the segment's
chunk rows ends the backward walk in ``_flush_segment``, so unless the streamed
text is cut into a segment first, the chunks stay in the window above the notice
and the whole reply is saved again BELOW it. The leftover-memory notice is the
control: it cuts first. Driven through the real ``_run_chat``
(``turn_harness.run_turn``).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.state import stuck_turn_notice
from kiro_crew.testing.synthetic_credentials import github_classic

_BEFORE = "Running the full test suite now; it takes a while."
_AFTER = " All 412 tests passed."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _wire_hooks(state) -> MagicMock:
    """Wire the production callbacks against a stand-in session manager that only
    records what the dashboard hands it; the state keeps its own manager."""
    real = state.sessions
    hooks = MagicMock()
    state.sessions = hooks
    try:
        state.wire_session_recycle_callback()
    finally:
        state.sessions = real
    return hooks


def _notice(kind: str) -> Do:
    def _fire(ctx) -> None:
        hooks = _wire_hooks(ctx.state)
        if kind == "stuck":
            hooks.on_stuck_turn("dashboard:chat-1", 600.0)
        else:
            hooks.on_leftover_memory("dashboard:chat-1", "leftover notice")

    return Do(_fire)


async def _run(kind: str, *, streamed_first: bool = True):
    events: list = [_text(_BEFORE)] if streamed_first else []
    events += [
        _notice(kind),
        _text(_AFTER),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    contents = [str(row.get("content")) for row in record.window]
    stranded = [row for row in record.window if row.get("role") == "chunk"]
    return record, contents, stranded


@pytest.mark.asyncio
async def test_stuck_notice_lands_after_the_text_streamed_before_it():
    record, contents, stranded = await _run("stuck")
    at = contents.index(stuck_turn_notice(600.0))
    before = [c for c in contents[:at] if _BEFORE in c]
    after = [c for c in contents[at + 1 :] if _BEFORE in c]
    # The text streamed before the notice is saved once, above it, and nothing
    # of it is saved again below it or left as a streaming chunk row.
    assert stranded == [], stranded
    assert len(before) == 1, contents
    assert after == [], contents
    saved = [str(r.get("content")) for r in record.rows("assistant")]
    assert sum(_BEFORE in c for c in saved) == 1, saved
    assert any(_AFTER.strip() in c for c in saved), saved


@pytest.mark.asyncio
async def test_stuck_notice_while_parked_in_a_tool_call_inside_an_open_fence():
    # Where the hook really fires: the turn is parked in a tool call, and the
    # tool call landed inside an open code fence, so its own segment cut was
    # deferred and the text before it is still the open segment. This pins where
    # the text lands and that it is saved once, not how the fence renders: the
    # cut splits the open fence at the notice (see _cut_streamed_segment).
    script = TurnScript(
        events=[
            _text("Here is the script:\n```python\nprint(1)\n"),
            AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="run", tool_kind="execute"),
            _notice("stuck"),
            AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="1", tool_final=True),
            _text("```\nIt printed 1."),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    record = await run_turn(script, slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    contents = [str(row.get("content")) for row in record.window]
    at = contents.index(stuck_turn_notice(600.0))
    assert [row for row in record.window if row.get("role") == "chunk"] == []
    # The script streamed before the stall is saved once, above the notice.
    assert [c for c in contents[:at] if "print(1)" in c], contents
    assert not [c for c in contents[at + 1 :] if "print(1)" in c], contents
    saved = [str(r.get("content")) for r in record.rows("assistant")]
    assert sum("print(1)" in c for c in saved) == 1, saved
    assert any("It printed 1." in c for c in saved), saved


@pytest.mark.asyncio
async def test_stuck_notice_with_no_streamed_text_adds_no_empty_row():
    record, contents, stranded = await _run("stuck", streamed_first=False)
    at = contents.index(stuck_turn_notice(600.0))
    assert stranded == [], stranded
    # Only the reply streamed after the notice follows it, and the cut saved no
    # empty assistant row for the segment that held no text.
    assert [c for c in contents[at + 1 :] if _AFTER.strip() in c], contents
    saved = [str(r.get("content")) for r in record.rows("assistant")]
    assert all(c.strip() for c in saved), saved
    assert sum(c == stuck_turn_notice(600.0) for c in saved) == 1, saved


def test_stuck_notice_on_a_tab_with_no_dashboard_turn_only_appends_its_row(tmp_path):
    # A channel-driven turn shown in a linked tab has no dashboard turn, so the
    # slot carries no segment cut: the notice is appended and nothing else is sent.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "hello", "msg msg-u", broadcast=False)
    assert slot._notice_segment_cut is None
    frames: list[tuple[str, dict]] = []
    state.broadcast_ws = lambda kind, data: frames.append((kind, data))
    hooks = _wire_hooks(state)

    hooks.on_stuck_turn("dashboard:chat-1", 600.0)

    assert slot._messages[-1]["content"] == stuck_turn_notice(600.0)
    assert [k for k, _ in frames if k == "chat_segment"] == []


def test_a_failed_segment_cut_still_posts_the_stuck_notice(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "hello", "msg msg-u", broadcast=False)

    def _cut() -> None:
        raise RuntimeError("cut failed")

    slot._notice_segment_cut = _cut
    state.broadcast_ws = lambda kind, data: None
    hooks = _wire_hooks(state)

    hooks.on_stuck_turn("dashboard:chat-1", 600.0)

    assert slot._messages[-1]["content"] == stuck_turn_notice(600.0)


@pytest.mark.asyncio
async def test_a_credential_split_by_the_stuck_notice_is_saved_masked():
    # The reply goes on after the notice, so the run the wire redactor withholds
    # at the cut must wait for the text after it: a token whose first part
    # streamed before the notice and whose rest came after is still one value.
    key = github_classic(seed=58)
    head, tail = key[:18], key[18:]
    script = TurnScript(
        events=[
            _text("The token is " + head),
            _notice("stuck"),
            _text(tail + " and nothing else."),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    record = await run_turn(script, slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    contents = [str(row.get("content")) for row in record.window]
    assert stuck_turn_notice(600.0) in contents, contents
    assert not [c for c in contents if head in c or tail in c], contents
    saved = "\n".join(str(r.get("content")) for r in record.rows("assistant"))
    assert "[REDACTED: credential]" in saved, saved
    assert "and nothing else." in saved, saved
    # Nor does either piece reach an open tab or the crew log.
    sent = [repr(frame) for frame in record.ws_frames] + [repr(c) for c in record.crew_log]
    assert not [s for s in sent if head in s or tail in s]


@pytest.mark.asyncio
async def test_a_reply_that_ends_at_the_stuck_notice_is_not_an_empty_response():
    # The text streamed before the notice is the turn's answer: a turn that ends
    # right after it, with nothing more to say, must not be re-run as empty.
    script = TurnScript(
        events=[
            _text(_BEFORE),
            _notice("stuck"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    record = await run_turn(script, slot=_SLOT)
    assert record.successors == ()
    assert [r for r in record.window if r.get("role") == "inject"] == []
    saved = [str(r.get("content")) for r in record.rows("assistant")]
    assert sum(_BEFORE in c for c in saved) == 1, saved


@pytest.mark.asyncio
async def test_control_leftover_memory_notice_lands_after_the_text_streamed_before_it():
    record, contents, stranded = await _run("leftover")
    at = contents.index("leftover notice")
    assert stranded == [], stranded
    assert [c for c in contents[:at] if _BEFORE in c], contents
    assert not [c for c in contents[at + 1 :] if _BEFORE in c], contents
