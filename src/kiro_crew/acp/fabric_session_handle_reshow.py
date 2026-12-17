"""A request left queued when a turn ends is handed off again (Runtime Fabric).

On a ``requests_only`` queue (``session_handle_agent_turns.new_session_queue``) a
permission request queued while a turn runs opens nothing: the running turn is trusted
to read it. A turn that ends without reading it (a terminal in the same step, a start
that failed, a quiet end) left it with nothing pending. Every turn end sets the handle's
``_turn_done``, so that one event is the single seam: each ``set()`` shows the request
still queued to the existing hand-off (``_note_requested_turn``), which opens the next
turn. What a cancelled turn left (``note_left``) is skipped by ``oldest()`` as before.
``_run_turn`` installs it as each turn starts, only with the switch on.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle_agent_turns import _is_permission_request, _note_requested_turn

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


def install_reshow(handle: AcpSessionHandle) -> None:
    """Make *handle*'s ``_turn_done.set()`` re-show a queued request; once per event."""
    event, queue = handle._turn_done, handle._queue
    if "set" in vars(event) or not getattr(queue, "requests_only", False):
        return
    plain_set = event.set

    def set_and_reshow() -> None:
        plain_set()
        start = queue.oldest()  # type: ignore[attr-defined]
        if start is None or handle._on_agent_turn is None:
            return
        frames = list(queue._queue)  # type: ignore[attr-defined]
        request = next(
            (
                f
                for f in frames[next(i for i, f in enumerate(frames) if f is start) :]
                if f and _is_permission_request(f)
            ),
            None,
        )
        if request:
            with contextlib.suppress(RuntimeError):  # no running loop: nothing could read it
                _note_requested_turn(handle, queue, request)  # type: ignore[arg-type]

    event.set = set_and_reshow  # type: ignore[method-assign]
