"""A request left queued when a turn ends is handed off again (Runtime Fabric).

On a ``requests_only`` queue (``session_handle_agent_turns.new_session_queue``) a
permission request queued while a turn runs opens nothing: the running turn is trusted
to read it. A turn that ends without reading it (a terminal in the same step, a start
that failed, a quiet end) left it with nothing pending. Every turn end sets the handle's
``_turn_done``, so that one event is the single seam: each ``set()`` shows the request
still queued to the existing hand-off (``show_queued_request``), which opens the next
turn. What a cancelled turn left (``note_left``) is skipped by ``oldest()`` as before.
``_run_turn`` installs it as each turn starts, only with the switch on.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle_agent_turns import show_queued_request
from kiro_crew.acp.turn_park import note_park_state

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


def turn_opens_on(handle: AcpSessionHandle) -> None:
    """What the switch adds as *handle*'s turn starts: it is not parked, no child call of the
    last turn is known, and the re-show."""
    handle._native_child_call_subtask.clear()
    note_park_state(handle, parkable=False)
    install_reshow(handle)


def install_reshow(handle: AcpSessionHandle) -> None:
    """Make *handle*'s ``_turn_done.set()`` re-show a queued request; once per event.

    A set while the turn is still unwinding shows nothing: that turn's last
    ``_rearm_agent_turn`` does.
    """
    event = handle._turn_done
    if "set" in vars(event) or not getattr(handle._queue, "requests_only", False):
        return
    plain_set = event.set

    def set_and_show() -> None:
        plain_set()
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_soon(show_queued_request, handle)

    event.set = set_and_show  # type: ignore[method-assign]
