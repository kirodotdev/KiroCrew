"""The dispatch loop's Runtime Fabric steps (rows 4.91-4.94).

``session_handle_dispatch._dispatch_events`` reads the switch once per turn and builds
a :class:`DispatchFabric` only when it is on; with it off the loop runs main's lines
and this module is never loaded.

- A steady reading (rows 4.91, 4.92): a WORKING that rests on the tool existing, not on
  movement since the last sample, is asked again once per ``check_after_secs`` after two
  in a row, and a consult that may act reads fresh, never a shared scan.
- A turn a request opened on a ``requests_only`` queue ends on a quiet poll (row 4.93).
- The model writing a call's input makes the turn not parkable (row 4.94).
- A prompt refused because another engine process holds the session is an error of its
  own (``held_elsewhere_fabric``).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import held_elsewhere_fabric
from kiro_crew.acp.liveness import (
    EVIDENCE_SHELL_CHILD_UNMATCHED,
    VERDICT_WORKING,
    read_pid_stat,
)
from kiro_crew.acp.session_handle_agent_turns import (
    AGENT_STARTED_REQUEST_ID,
    agent_turn_ends_on_quiet,
)
from kiro_crew.acp.turn_park import MODEL_WRITING_UPDATE, note_park_state
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    AcpEvent,
)

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


class DispatchFabric:
    """One turn's fabric state in the dispatch loop."""

    def __init__(self, handle: AcpSessionHandle) -> None:
        self._handle = handle
        # Steady readings of the in-flight tool in a row, and the time before
        # which it is not asked again. An own frame or keepalive restarts the
        # idle gate, which lasts at least as long and clears the run.
        self._steady_run = 0
        self._steady_kind = ""
        self._working_recheck_at = float("-inf")

    def skip_consult(self, now: float, tool_idle: float, wd: Any) -> bool:
        """At a wake with a tool dispatched: whether a steady run defers its consult.

        A tool idle inside ``check_after_secs`` moved, so the steady run is over (the
        loop skips that wake's consult itself). A consult that is not deferred and may
        act reads fresh, never a shared reading.
        """
        if tool_idle <= wd.check_after_secs:
            self._steady_run = 0
            return False
        if now < self._working_recheck_at and not self._tracked_child_gone():
            # The reading this wake stands on still vouches for the turn: session health
            # reads one older than ``_WORKING_VOUCHES_SECS`` as nobody asking any more.
            if self._steady_kind == VERDICT_WORKING:
                self._handle._working_seen_ts = time.monotonic()
            return True
        if tool_idle > min(wd.tool_stall_suspect_secs, wd.tool_stall_hard_cap_secs):
            self._handle._oracle._scan_done_at = float("inf")  # type: ignore[attr-defined]
        return False

    def _tracked_child_gone(self) -> bool:
        """Whether the /proc shell child the oracle tracks has exited: one small read, so
        its end is seen on the next wake while the costlier samples stay paced."""
        oracle: Any = self._handle._oracle
        if oracle._tracked_child is None or oracle._darwin is not None:
            return False
        stat = read_pid_stat(oracle._proc, oracle._tracked_child)
        return stat is None or stat[0] == "Z"

    def after_consult(self, verdict: str, evidence: str, wd: Any, now: float) -> None:
        """Count a steady reading; after two in a row, ask again once a window.

        A trusted wait inside its duration, or a /proc shell child the oracle tracks
        whose subtree this consult found with no tty or stdin reader (a reader's
        WORKING rests on movement). The second reading lands on the next wake, so a
        child blocked on input from its start reads STUCK_INPUT as before. An
        unmatched shell command (an existence scan, no movement sample) is steady the
        same way, as its own run. *now*: the loop's clock after the consult.
        """
        handle = self._handle
        oracle: Any = handle._oracle
        steady = verdict == VERDICT_WORKING and (
            (handle._inflight_tool is not None and handle._inflight_tool.is_trusted_wait())
            or (
                oracle._tracked_child is not None
                and oracle._input_reader_free
                and oracle._darwin is None
            )
        )
        kind = verdict if steady or evidence == EVIDENCE_SHELL_CHILD_UNMATCHED else ""
        run = self._steady_run
        self._steady_run = run + 1 if kind and kind == self._steady_kind else int(bool(kind))
        self._steady_kind = kind
        if self._steady_run >= 2:
            self._working_recheck_at = now + wd.check_after_secs

    def quiet_end(self, req_id: int, observe_idle: float | None) -> AcpEvent | None:
        """End a turn a request opened on a ``requests_only`` queue at an empty poll.

        Its backend marks no cycle end (``ACP_BACKENDS_REQUEST_STARTED_TURNS``): one
        empty poll after its answers ends it, and the next request opens another. A frame
        queued as the poll timed out keeps it open. An observed turn ends as on main.
        """
        handle = self._handle
        if req_id != AGENT_STARTED_REQUEST_ID or observe_idle is not None:
            return None
        if not agent_turn_ends_on_quiet(handle._queue) or not handle._queue.empty():
            return None
        handle._tool_dispatched = False
        handle._last_stop_reason = (
            STOP_REASON_CANCELLED if handle._cancelled else STOP_REASON_END_TURN
        )
        handle._turn_done.set()
        return AcpEvent(
            kind=EVENT_COMPLETE,
            stop_reason=handle._last_stop_reason,
            usage=handle.last_prompt_stats.to_turn_usage(),
        )

    def model_writing(self, update_kind: str) -> None:
        """kiro-cli's preview of this session's own call: the model is running."""
        if getattr(self._handle, "_park_state", False) and update_kind == MODEL_WRITING_UPDATE:
            note_park_state(self._handle, parkable=False)

    async def held_elsewhere(self, error: Any) -> None:
        """The prompt's answer, read for a session that another engine process holds."""
        await held_elsewhere_fabric.raise_if_held(self._handle, error)
