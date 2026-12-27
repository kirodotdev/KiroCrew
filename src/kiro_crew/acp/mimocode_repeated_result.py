"""Drop a finished tool call that MiMo Code reports again.

MiMo Code 0.1.18 reports the end of a tool call more than once: whenever it stores the
finished call's message part again, its ACP server emits a fresh ``tool_call``
(``pending``) and, right after it, the same terminal ``tool_call_update``, twice for one
``echo``. Nothing runs a second time, and nothing asks a second time.

Handed on, each such pair would be one more tool call: another card, another run of the
tool hooks, another audit row, and a call that completed without asking Crew's gate,
which stops the harness (``client_permissions._tripwire_pi_gate``). So the prompt loop
passes every MiMo Code frame through :meth:`RepeatedResults.deliver` and handles only what
it returns.

A repeat is told from a second run by two facts, and both must hold:

* its two frames come one right after the other. A call that runs has an
  ``in_progress`` frame or a permission request between them;
* the terminal frame is the settled one again: same session, status, input, output and
  content.

Anything else is handed on in the order it came, so a second run under a reused id is
judged as the call it is.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key
from kiro_crew.acp.types import JsonRpcMessage

#: Settled calls remembered per session, oldest dropped first. A repeat follows its
#: call within the same model step, so this only has to outlast one step's calls.
_MAX_SETTLED = 256
_TERMINAL = ("completed", "failed")


def _update(msg: JsonRpcMessage | None) -> dict[str, Any]:
    params = msg.params if msg is not None else None
    update = params.get("update") if isinstance(params, dict) else None
    return update if isinstance(update, dict) else {}


def _digest(msg: JsonRpcMessage) -> str:
    """What a terminal frame reports, as a digest: a result can be megabytes long."""
    update = _update(msg)
    told = [(msg.params or {}).get("sessionId")]
    told += [
        update.get(key) for key in ("status", "kind", "title", "rawInput", "rawOutput", "content")
    ]
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass
class RepeatedResults:
    """One session's settled calls, and the ``pending`` frame that may open a repeat."""

    settled: dict[str, str] = field(default_factory=dict)
    held: JsonRpcMessage | None = None

    def deliver(
        self, msg: JsonRpcMessage | None, unread: deque[JsonRpcMessage]
    ) -> JsonRpcMessage | None:
        """The frame to handle now that *msg* was read, or ``None`` for none.

        A ``pending`` frame of a settled call waits here for the next frame to tell what
        it opens. The terminal frame that shows a repeat is dropped with it. Any other
        frame, or a silent read (*msg* is ``None``), shows a run: the waiting frame is
        handled first and *msg* goes back to the front of *unread*, so whatever *msg*
        asks for is judged with its call already announced.
        """
        update = _update(msg)
        key, status = liveness_key(update.get("toolCallId")), update.get("status")
        ended = update.get("sessionUpdate") == "tool_call_update" and status in _TERMINAL
        told = _digest(msg) if key and ended and msg is not None else ""
        held, self.held = self.held, None
        if held is not None:
            opened = liveness_key(_update(held).get("toolCallId"))
            if told and opened == key and self.settled.get(key) == told:
                return None
            self.settled.pop(opened, None)
            if msg is not None:
                unread.appendleft(msg)
            return held
        if told:
            self.settled.pop(key, None)
            self.settled[key] = told
            while len(self.settled) > _MAX_SETTLED:
                self.settled.pop(next(iter(self.settled)))
        elif key and status == "in_progress":
            self.settled.pop(key, None)
        elif (update.get("sessionUpdate"), status) == ("tool_call", "pending") and (
            key in self.settled
        ):
            self.held = msg
            return None
        return msg
