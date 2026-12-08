"""A segment that opens with the alternation placeholder twice drops both.

The model repeats the backend's alternation placeholder at the start of a reply
(``messaging/alternation_echo.py``). One stream can hold two such openings back
to back in one held segment: after a quiet end with a person's steer pending,
the filler is held for the steer (``_held_after_terminal``), the consumption
echo releases it into the placeholder hold, and the model's reply to the steer
opens with the placeholder again. The hold (``stream_chunks._on_text_chunk``)
cuts one placeholder and sends the rest through the hold again, so the second
one is dropped too and the words after it are kept.
"""

from __future__ import annotations

import sys

import pytest
from test_alternation_echo import PLACEHOLDER
from test_nothing_to_do_directive import _core_call, _drive_turn, _result, _stub_state

from kiro_crew import session_directive
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    AcpEvent,
)

pytestmark = pytest.mark.xdist_group("alternation_echo")

STEER = "are you still there?"
REPLY = "Yes, still here."
_ADMIT = object()
_CONSUMED = AcpEvent(kind=EVENT_STEER_CONSUMED, text=STEER)
_END = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _placeholder() -> list[AcpEvent]:
    # Token by token, as the model streams it.
    return [_text(PLACEHOLDER[:30]), _text(PLACEHOLDER[30:90]), _text(PLACEHOLDER[90:])]


def _quiet_end() -> list[AcpEvent]:
    return [
        _core_call("nothing_to_do", "tc-quiet"),
        _result(session_directive.encode("nothing_to_do", {}, "Quiet end requested."), "tc-quiet"),
    ]


def _read(tcid: str) -> list[AcpEvent]:
    return [_core_call("read", tcid), _result("file body", tcid)]


#: name -> (events, the assistant rows the turn must save)
CASES = {
    # kiro-cli / KAS: the steer is taken at the end of the filler's text block,
    # then the reply to it opens with the placeholder too.
    "steer_after_filler": (
        [
            *_quiet_end(),
            _ADMIT,
            *_placeholder(),
            _CONSUMED,
            *_placeholder(),
            _text("\n\n" + REPLY),
            _END,
        ],
        [REPLY],
    ),
    # codex and claude echo consumption only at the terminal: every chunk is held,
    # and the filler released before the read rides into the next segment.
    "steer_echo_at_terminal": (
        [
            *_quiet_end(),
            _ADMIT,
            *_placeholder(),
            *_read("tc-r1"),
            *_placeholder(),
            _text("\n\n" + REPLY),
            _CONSUMED,
            _END,
        ],
        [REPLY],
    ),
    # The steer taken at the read's boundary.
    "steer_at_tool": (
        [
            *_quiet_end(),
            _ADMIT,
            *_placeholder(),
            *_read("tc-r1"),
            _CONSUMED,
            *_placeholder(),
            _text("\n\n" + REPLY),
            _END,
        ],
        [REPLY],
    ),
    # A plain turn that opens with the placeholder twice.
    "opens_twice": ([*_placeholder(), *_placeholder(), _text(" " + REPLY), _END], [REPLY]),
    # Twice and nothing else before a tool: no row at all.
    "twice_then_tool": (
        [*_placeholder(), *_placeholder(), *_read("tc-r1"), _text(REPLY), _END],
        [REPLY],
    ),
    # More openings in one chunk than the interpreter's frame limit.
    "many_in_one_chunk": (
        [_text(PLACEHOLDER * sys.getrecursionlimit() + " " + REPLY), _END],
        [REPLY],
    ),
    # Controls, the same before and after the fix.
    "once_then_words": ([*_placeholder(), _text("\n\n" + REPLY), _END], [REPLY]),
    "once_then_parenthesis": (
        [*_placeholder(), _text(" (N"), _text("ote) the build passed."), _END],
        ["(Note) the build passed."],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CASES))
async def test_no_placeholder_reaches_the_reply(tmp_path, monkeypatch, name):
    events, want = CASES[name]
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("echo-twice-" + name)
    slot._titled = True

    def _stream():
        for ev in events:
            if ev is _ADMIT:
                # Where the person pressed send: the admission records the steer.
                slot._pending_steers.append(STEER)
                continue
            yield ev

    await _drive_turn(state, slot, _stream(), monkeypatch)

    assistant = [m["content"] for m in slot.messages if m.get("role") == "assistant"]
    saved = [c for c in assistant if "No assistant response was recorded" in c]
    assert saved == [], f"placeholder saved as the reply: {assistant!r}"
    assert assistant == want, slot.messages
    wire = "".join(
        c.args[1]["content"]
        for c in state.broadcast_ws.call_args_list
        if c.args and c.args[0] == "chat_chunk"
    )
    assert "No assistant response was recorded" not in wire, wire
    assert wire.strip() == "".join(want)
