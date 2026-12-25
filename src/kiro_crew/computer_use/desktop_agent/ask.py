"""The person's newest ask, handed from the panel's route to the one turn it starts.

``POST .../ask`` leaves it here once it set the run going, and the turn that the person's
own words then start takes it, once: the panel names the id of that message in the ask, so
another message of the chat neither takes it nor uses it up. A fast run needs it, so nothing
else can start one. It is kept in memory only.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from kiro_crew.computer_use.desktop_agent.hold import RunState
from kiro_crew.computer_use.desktop_agent.moves import AppName


@dataclass(frozen=True)
class Ask:
    #: The hold as it was when the ask was accepted: running, for this ask's desktop chat.
    held: RunState
    #: When, on the gateway loop's clock. The time a fast run may take counts from here.
    at: float
    #: The id the panel sends the words under (``meta.sendId``). Never empty.
    send_id: str
    #: The app the person had in front.
    front: "AppName | None" = None


_lock = threading.Lock()
_newest: "Ask | None" = None


def leave(ask: "Ask | None") -> None:
    """Keep *ask* as the newest one; ``None`` keeps none."""
    global _newest
    with _lock:
        _newest = ask


def take(send_id: str) -> "Ask | None":
    """The ask message *send_id* answers. Taken once; a message that is not its own leaves it."""
    global _newest
    with _lock:
        ask = _newest
        if ask is None or ask.send_id != send_id:
            return None
        _newest = None
        return ask


__all__ = ["Ask", "leave", "take"]
