"""The dispatch loop's Runtime Fabric steps (rows 4.91-4.94).

``session_handle_dispatch._dispatch_events`` reads the switch once per turn and builds
a :class:`DispatchFabric` only when it is on; with it off the loop runs main's lines
and this module is never loaded.

- A steady reading (rows 4.91, 4.92): a WORKING that rests on the tool existing, not on
  movement since the last sample, is asked again once per ``check_after_secs`` after two
  in a row, and a consult that may act reads fresh, never a shared scan.
- A turn a request opened on a ``requests_only`` queue ends on a quiet poll (row 4.93).
- The model writing a call's input makes the turn not parkable (row 4.94).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp.liveness import EVIDENCE_SHELL_CHILD_UNMATCHED, VERDICT_WORKING
from kiro_crew.acp.session_handle_agent_turns import agent_turn_ends_on_quiet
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

    def tool_moved(self) -> None:
        """The tool's idle is inside ``check_after_secs``: the steady run is over."""
        self._steady_run = 0

    def skip_consult(self, now: float) -> bool:
        """Whether a steady run defers this wake's consult."""
        return now < self._working_recheck_at

    def before_consult(self, tool_idle: float, wd: Any) -> None:
        """A consult that may act reads fresh, never a shared reading."""
        if tool_idle > min(wd.tool_stall_suspect_secs, wd.tool_stall_hard_cap_secs):
            self._handle._oracle._scan_done_at = float("inf")  # type: ignore[attr-defined]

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

    def quiet_end(self) -> AcpEvent | None:
        """End a turn a request opened on a ``requests_only`` queue at an empty poll.

        Its backend marks no cycle end (``ACP_BACKENDS_REQUEST_STARTED_TURNS``): one
        empty poll after its answers ends it, and the next request opens another.
        """
        handle = self._handle
        if not agent_turn_ends_on_quiet(handle._queue):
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
        if self._handle._park_state and update_kind == MODEL_WRITING_UPDATE:
            note_park_state(self._handle, parkable=False)
