"""A segment flush parses a row's ``cls`` as JSON only when it can be a stop event.

``_flush_segment`` ends every streamed text segment. Its walk over the segment's
rows asks each chunk and tool row whether it is a stop event. Such a row's
``cls`` ("chunk", "msg msg-tool") cannot parse as JSON, so parsing it would
cost a reply of N chunks N failed ``json.loads`` calls on the event loop.
"""

from __future__ import annotations

import json
import sys

import pytest
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.dashboard import chat_runner


def _counting_json(monkeypatch) -> list[str]:
    """Record each ``cls`` the flush's stop-event check hands to ``json.loads``."""
    parsed: list[str] = []
    real_loads = json.loads

    def _loads(text, *args, **kwargs):
        if sys._getframe(1).f_code.co_name == "_is_stop_event_row":
            parsed.append(text)
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", _loads)
    return parsed


def _stop_row(slot) -> None:
    stop = json.dumps({"kind": "stop_event", "id": "stop-1", "state": "stopping"})
    slot.append("system", stop, stop)


def _streamed(slot, chunks: int, tools: int) -> None:
    slot.append("user", "the question", "msg msg-u")
    for i in range(tools):
        slot.append("tool", f"Tool: read_{i}", "msg msg-tool")
    for i in range(chunks):
        slot.append("chunk", f"part {i} ", "chunk")


@pytest.mark.parametrize("chunks", [20, 400])
def test_flush_parses_no_row_that_cannot_be_a_stop_event(tmp_path, monkeypatch, chunks):
    state, slot = _state(tmp_path), _slot()
    _streamed(slot, chunks, tools=3)
    parsed = _counting_json(monkeypatch)

    chat_runner._flush_segment(state, slot, "the answer")

    assert parsed == [], (
        f"one segment flush ran json.loads on {len(parsed)} row cls values for "
        f"{chunks} chunk rows and 3 tool rows; none of them names a stop event"
    )
    assert [m["role"] for m in slot.messages] == ["user", "tool", "tool", "tool", "assistant"]


def test_flush_still_moves_a_stop_event_below_the_reply(tmp_path, monkeypatch):
    state, slot = _state(tmp_path), _slot()
    _streamed(slot, 5, tools=1)
    _stop_row(slot)
    slot.append("chunk", "after the stop ", "chunk")
    parsed = _counting_json(monkeypatch)

    chat_runner._flush_segment(state, slot, "the answer")

    roles = [m["role"] for m in slot.messages]
    assert roles == ["user", "tool", "assistant", "system"]
    assert json.loads(slot.messages[-1]["cls"])["kind"] == "stop_event"
    assert any("stop_event" in text for text in parsed)
