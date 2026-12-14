"""The watch handle a parked agent-ask call offers its dispatch loop (Runtime Fabric on).

``_AskStep`` (``ask_question``) and ``_CardWait`` (a browser card) each poll one
card on ``/api/agent-ask/{id}/wait``. With the switch on, their construction sites
build the watched subclass from here (:func:`ask_step_class`,
:func:`card_wait_class`); off they build main's class and this module never loads.
Mixed in, this lets the loop watch the card
with every other parked one in a single ``/api/agent-ask/watch`` request
(:mod:`kiro_crew.mcp_ask_watch`) and step the call only when its card ended,
or every :data:`KEEPALIVE_SECS` for the keepalive ping its own step sends.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any

from kiro_crew import mcp_core
from kiro_crew.validation import ASK_WAIT_SLICE_SECS

if TYPE_CHECKING:
    from kiro_crew.mcp_tools.browser import _CardWait
    from kiro_crew.mcp_tools.control import _AskStep

#: How long a watched call goes without its own step, whose keepalive ping keeps
#: the ACP tool-stall watchdog (720 s) and the session's silence timer reset.
KEEPALIVE_SECS = 60.0

_WATCH_PATH = "/api/agent-ask/watch"


def watch_many(tickets: list[dict[str, str]]) -> dict[str, Any] | None:
    """One watch request over *tickets*; ``{ready, missing}`` or None on failure.

    Sent as no session: each ticket carries its own caller's key and signed token,
    which the route checks against each card's owner.
    """
    reply = mcp_core._post(
        _WATCH_PATH, {"asks": tickets}, timeout=ASK_WAIT_SLICE_SECS + 15, session_key=""
    )
    if isinstance(reply, dict) and isinstance(reply.get("ready"), list):
        return reply
    return None


class WatchedAsk:
    """Mixin for a parked call that polls one card: ``ask_id`` and ``watch_key``."""

    ask_id: str
    #: Set by the loop: read the card at once instead of waiting a slice.
    peek = False
    _woken = False
    #: ``time.monotonic()`` of this call's last own step; 0 before its first.
    _stepped_at = 0.0
    #: Whether that step read its card without waiting.
    _peeked = False

    watch_many = staticmethod(watch_many)

    def watch_key(self) -> str:
        raise NotImplementedError

    def watch(self) -> "WatchedAsk":
        return self

    def watch_ticket(self) -> dict[str, str] | None:
        token = mcp_core._session_token_header().get("X-Session-Token", "")
        if not token:
            # Nothing to name it by in a watch: it long-polls on its own route.
            self.peek = False
            return None
        now = mcp_core.time.monotonic()
        if self._woken or not self._stepped_at or now - self._stepped_at >= KEEPALIVE_SECS:
            self.peek = True  # a quick read of its own card, then watched again
            return None
        return {"ask_id": self.ask_id, "session_key": self.watch_key(), "token": token}

    def wake(self) -> None:
        self._woken = True

    def wait_body(self) -> dict[str, Any]:
        """The ``/wait`` body for this step, and the step's bookkeeping."""
        body: dict[str, Any] = {"peek": True} if self.peek else {}
        self._peeked = self.peek
        self._woken = False
        self._stepped_at = mcp_core.time.monotonic()
        return body

    def next_poll_at(self) -> float:
        """When to poll again after a pending reply: at once after a slice-long
        wait, one slice later after a peek, so a call polling itself never spins."""
        now = mcp_core.time.monotonic()
        return now + ASK_WAIT_SLICE_SECS if self._peeked else now


@functools.cache
def ask_step_class() -> type[_AskStep]:
    """``control._AskStep`` watched with every other parked card (one class per process)."""
    from kiro_crew.mcp_tools.control import _AskStep  # noqa: F811

    class WatchedAskStep(WatchedAsk, _AskStep):
        def watch_key(self) -> str:
            return self.sk

    return WatchedAskStep


@functools.cache
def card_wait_class() -> type[_CardWait]:
    """``browser._CardWait`` watched with every other parked card (one class per process)."""
    from kiro_crew.mcp_tools.browser import _CardWait  # noqa: F811

    class WatchedCardWait(WatchedAsk, _CardWait):
        def watch_key(self) -> str:
            return self.session_header

    return WatchedCardWait
