"""What a runtime that joins a running turn must have read to judge what it asks.

A permission ask names its tool call by id. Who runs the call (the chat's agent or one
of its sub-agents) and with which arguments is in the frames that opened it, and the
approval path reads it from there. A Kiro engine also marks where a turn starts, and
only that opens one for a runtime that did not prompt. :class:`LiveTurn` keeps those
frames of one conversation while they matter, in memory: the history file is in the
lease's folder, where the agent may write it, so nothing is decided on what it says.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from kiro_crew.acp import kas_wire
from kiro_crew.agent_sdk.drivers.acp_vocab import TERMINAL_TOOL_STATUSES

#: Calls open at once, and their frames' size, past which the turn is not kept whole.
MAX_CALLS = 256
MAX_BYTES = 16 << 20
_CALL_UPDATES = ("tool_call", "tool_call_update")


class LiveTurn:
    """The running turn's start and the frames of its open tool calls."""

    def __init__(self) -> None:
        #: Which turn this is, so that a reader is given its frames once.
        self.number = 0
        #: Whether every open call's frames are here.
        self.whole = True
        self.running = False
        self._start: Optional[dict[str, Any]] = None
        #: call id -> the fields an update named -> the last such frame and its size.
        self._calls: dict[str, dict[tuple[str, ...], tuple[dict[str, Any], int]]] = {}
        self._bytes = 0

    def begin(self, start: Optional[dict[str, Any]] = None) -> None:
        """A turn starts: on the engine's own word ``start``, or, for a harness that
        says none, as its prompt goes to it."""
        self.clear()
        self.number += 1
        self.running = True
        self._start = start

    def clear(self) -> None:
        self.running = False
        self._start = None
        self._calls.clear()
        self._bytes = 0
        self.whole = True

    def note(self, msg: dict[str, Any]) -> None:
        """Take in one frame of the agent's, in the order it sent them."""
        params = msg.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            return
        boundary = kas_wire.turn_boundary(update)
        if boundary is not None:
            if (kas_wire.kiro_meta(update) or {}).get(kas_wire.FIELD_AGENT_SUBTASK_ID):
                return
            if boundary[0] == kas_wire.KIND_TURN_START:
                self.begin(msg)
            else:
                self.clear()
            return
        call = update.get("toolCallId")
        if update.get("sessionUpdate") not in _CALL_UPDATES or not isinstance(call, str):
            return
        if update.get("status") in TERMINAL_TOOL_STATUSES:
            for _frame, size in self._calls.pop(call, {}).values():
                self._bytes -= size
            return
        size = len(json.dumps(msg))
        named = tuple(sorted(update))
        frames = self._calls.get(call, {})
        # Out first, so that the frames stay in the order they came.
        replaced = frames.pop(named, None)
        self._bytes += size - (replaced[1] if replaced is not None else 0)
        if self._bytes > MAX_BYTES or (call not in self._calls and len(self._calls) >= MAX_CALLS):
            self._calls.clear()
            self._bytes = 0
            self.whole = False
        if self.whole:
            frames[named] = (msg, size)
            self._calls[call] = frames

    def frames(self) -> list[dict[str, Any]]:
        """The turn so far, for a runtime that was not there."""
        start = [self._start] if self._start is not None else []
        return [*start, *(f for call in self._calls.values() for f, _size in call.values())]


__all__ = ["LiveTurn", "MAX_BYTES", "MAX_CALLS"]
