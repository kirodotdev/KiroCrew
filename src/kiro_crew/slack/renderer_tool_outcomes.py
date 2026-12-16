"""Tool-call outcomes on ``SlackRenderer``'s plan: each card's outcome and the header count.

``on_tool_result``, ``_outcome`` and ``_flush_outcomes`` moved here from
:mod:`kiro_crew.slack.renderer`, which composes this into ``SlackRenderer`` and owns
the state read here.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)


class ToolOutcomes:
    """Writes each tool call's outcome where the reader sees it on the plan."""

    slack: Any
    channel: str
    _stream_ts: str | None
    _narration_pending: tuple[str, str, str | None] | None
    _narration_previewed: str
    _deferred_outcomes: dict[str, str]
    _task_state: dict[str, tuple[str, str]]
    _plan_calls: dict[str, bool]
    _tool_outcomes: dict[str, str]
    _active_tool_call_id: str
    _closed_task_ids: dict[str, tuple[str, str]]
    _append_task: Callable[..., Awaitable[bool]]

    async def on_tool_result(self, tool_call_id: str, tool_status: str) -> None:
        """Record a tool call's terminal outcome for its card.

        The card for the ACTIVE call is finalized later (at the next
        ``on_tool_call``, a ``wait`` boundary, or ``on_done``), where the
        elapsed time is known — so the outcome is remembered for that finalize.
        A result that arrives for a card ALREADY CLOSED (parallel / out-of-order
        tool use, where the next call opened before this call's result landed)
        is applied immediately: re-emitting that card's ``task_id`` with the
        outcome in its details updates it in place, so a late failure is not
        lost. A terminal status other than "completed" is a call that did not
        succeed.
        """
        if not tool_call_id:
            return
        self._tool_outcomes[tool_call_id] = tool_status
        # Active card: leave it for the deferred finalize, which reads the
        # outcome and adds elapsed time. An already-closed card: update it now.
        if tool_call_id == self._active_tool_call_id or tool_call_id not in self._closed_task_ids:
            return
        if tool_status and tool_status != "completed":
            task_id, title = self._closed_task_ids[tool_call_id]
            self._tool_outcomes.pop(tool_call_id, None)
            # Counted only when drawn: after a ``wait`` stopped its stream, nowhere.
            if await self._append_task(
                task_id, title, "complete", details=self._outcome(task_id, tool_status)
            ):
                self._plan_calls[task_id] = False

    def _outcome(self, task_id: str, outcome: str) -> str:
        """A failed step's outcome detail, held back while its narration is.

        A step waiting for the end of its narration gets its details written
        once, narration first; an outcome sent now would land above it. So it
        rides along with the narration (``on_text_continuation``), or goes out
        on its own where the wait ends without one (``_flush_outcomes``).
        """
        pending = self._narration_pending
        if pending is not None and pending[0] == task_id != self._narration_previewed:
            self._deferred_outcomes[task_id] = outcome
            return ""
        return outcome

    async def _flush_outcomes(self) -> None:
        """Send outcomes held for steps whose narration will not come."""
        deferred, self._deferred_outcomes = self._deferred_outcomes, {}
        for task_id, outcome in deferred.items():
            title, status = self._task_state.get(task_id, ("", "complete"))
            await self._append_task(task_id, title, status, details=outcome)

    async def _title_plan(self) -> None:
        """Before this message's stream stops, head its plan with the call count.

        Only when one of its calls did not succeed: a message whose calls all
        succeeded keeps Slack's own header. Sent last, before the stop, as the
        live probe of a ``plan_update`` title did. Best-effort: MUST NOT raise.
        """
        calls, self._plan_calls = self._plan_calls, {}
        if all(calls.values()):
            return
        total = len(calls)
        noun = "tool call" if total == 1 else "tool calls"
        title = f"{sum(calls.values())} of {total} {noun} succeeded"
        try:
            await self.slack.set_plan_title(self.channel, self._stream_ts or "", title)
        except Exception:
            logger.warning("Slack set_plan_title failed — keeping the plan header", exc_info=True)
