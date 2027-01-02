"""Agent-session status around a tool-approval prompt, for ``SlackRenderer``.

While a turn waits on a person's approval the agent session reads ``suspended``;
the decision, or failing that the next output, puts it back to ``processing``.
Every one of those calls is a no-op with agent sessions off. ``on_person_wait`` shows the
reply so far while a turn whose agent is done for now waits for an open card.
Composed into ``SlackRenderer`` (``kiro_crew.slack.renderer``), which owns ``_suspended``, ``_resume_tasks`` and the text.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Protocol

from kiro_crew.slack.agent_sessions.status import (
    SESSION_STATUS_PROCESSING,
    SESSION_STATUS_SUSPENDED,
    set_session_status,
)
from kiro_crew.slack.reply_pieces import _append_pieces
from kiro_crew.slack.retry import post_card

logger = logging.getLogger(__name__)

#: The thread status of a turn whose agent is done for now.
_STATUS_WAITING = "is waiting for your approval"


class _DecisionNotifier(Protocol):
    def on_decided(self, request_id: str | int, callback: Callable[[], None]) -> bool: ...
    def resolve(self, request_id: str | int, approved: bool) -> bool: ...


class ApprovalSessionStatus:
    """The ``suspended`` -> ``processing`` round trip of one renderer's turn."""

    slack: Any
    channel: str
    thread_ts: str | None
    decider: Any
    #: Whether a Stop ended this turn; the dispatcher sets it once it knows the count.
    turn_stopped: Callable[[], bool] | None = None
    _suspended: bool
    _accumulated: str
    _last_segment: str
    _narration_raw: str
    _status_on_tool: bool
    _delivered: str
    #: What a wait for an open approval card (:meth:`on_person_wait`) already sent on the
    #: message ``_wait_ts``, for the edit that puts a whole text in its place, and the
    #: ledger then.
    _sent_at_wait: str = ""
    _wait_ts: str | None = None
    _delivered_at_wait: str = ""
    _stream_debt: bool
    _stream_ts: str | None
    _use_slack_stream: bool
    _ensure_stream: Callable[[], Awaitable[str | None]]
    _shown: Callable[[str], Awaitable[str]]
    _render_fallback: Callable[[str], Awaitable[None]]
    _append_stream: Callable[[str], Awaitable[bool]]
    _resume_tasks: set[asyncio.Task[None]]
    _narration_pending: tuple[str, str, str | None] | None
    _narration_previewed: str
    _cancel_tool_timer: Callable[[], None]
    _finalize_active_task: Callable[[], Awaitable[None]]
    _finish_pending_step: Callable[[tuple[str, str, str | None], str], Awaitable[None]]

    async def on_person_wait(self) -> None:
        """Show what the turn has so far, with nothing left running, then the status.

        The status goes last: a message posted after it would clear it."""
        await self._settle_steps()
        await self._show_reply_at_wait()
        try:
            await self.slack.set_thread_status(self.channel, self.thread_ts or "", _STATUS_WAITING)
            # The next text puts the working status back.
            self._status_on_tool = True
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)

    async def _settle_steps(self) -> None:
        """Close the open step and stop its timer, which redraws it as running every 30 s
        and, once the message is old, posts another one for it."""
        self._cancel_tool_timer()
        if self._narration_pending is not None:
            await self._preview_narration()
            # As at the ``wait`` tool: the held end still ends that narration, on no step.
            self._narration_pending = ("", "", None)
        await self._finalize_active_task()

    async def _preview_narration(self) -> None:
        """Show on its step, once, a narration whose end is still held, marked as cut."""
        pending = self._narration_pending
        if pending is None or pending[0] == self._narration_previewed:
            return
        self._narration_previewed = pending[0]
        shown = self._last_segment.rstrip()
        await self._finish_pending_step(pending, f"{shown}…" if shown.strip() else "")

    async def _show_reply_at_wait(self) -> None:
        """Show the reply so far. It is held for the turn's end otherwise
        (``SlackRenderer.on_text_chunk``), which can be hours away now."""
        raw = self._accumulated
        if not raw.strip():
            return
        await self._ensure_stream()
        shown = await self._shown(raw.lstrip("\n"))
        if not self._stream_ts or not shown.strip():
            return
        if self._use_slack_stream:
            await self._append_at_wait(raw, _append_pieces(shown))
        else:
            # A message that is edited: it is complete now, and the next text opens another.
            await self._render_fallback(self._with_sent_at_wait(shown))
            self._stream_ts = None
            self._retire(raw, "")
        self._delivered_at_wait = self._delivered

    async def _append_at_wait(self, raw: str, pieces: list[str]) -> None:
        """Append *pieces* of the held reply *raw*, and hold on to what Slack refused."""
        debt, before, sent = self._stream_debt, (self._wait_ts, self._sent_at_wait), 0
        for piece in pieces:
            if not await self._append_stream(piece):
                self._stream_debt = debt  # Not lost: it goes out with the rest of the turn.
                break
            sent += 1
            self._sent_at_wait = self._with_sent_at_wait(piece)
            self._wait_ts = self._stream_ts
        if self._use_slack_stream:
            if sent:
                self._retire(raw, "".join(pieces[sent:]))
        else:
            self._wait_ts, self._sent_at_wait = before  # The end of the turn sends all of it.

    def _with_sent_at_wait(self, text: str) -> str:
        """*text* for an edit of the live message, after what waits already sent on it."""
        return (self._sent_at_wait if self._stream_ts == self._wait_ts else "") + text

    def _retire(self, raw: str, left: str) -> None:
        """Take *raw* out of the held reply but for *left*. Its choices and images are read
        from the narration at the end, as the steps' own are."""
        self._accumulated, self._last_segment = left, ""
        self._narration_raw += raw

    async def _post_approval_card(
        self, request_id: str | int, blocks: list[dict[str, Any]], text: str
    ) -> None:
        """Post the card of *request_id*, waiting out Slack's 429s; raises when it fails.

        A Stop during that wait refuses the call: no card goes up in a stopped turn.
        """
        sent = await post_card(
            lambda: self.slack.post_blocks(self.channel, blocks, text, self.thread_ts),
            unwanted=self.turn_stopped,
        )
        if sent is None and self.turn_stopped is not None and self.turn_stopped():
            decider: _DecisionNotifier | None = self.decider
            if decider is not None:
                decider.resolve(request_id, False)

    async def _suspend_for_approval(
        self, request_id: str | int, decider: _DecisionNotifier | None
    ) -> None:
        # The turn now waits on a person: with agent sessions live the session reads
        # ``suspended`` until the decision lands (the approved tool then runs with
        # its "Working..." loader and Stop button back), and ``active`` at turn end.
        # No call at all with the feature off. Best-effort: the prompt is posted.
        if self.thread_ts:
            # An earlier approval's resume may still be on its way to Slack: let it
            # land first, or its late ``processing`` overwrites this ``suspended``.
            await self._settle_resumes()
            self._suspended = await set_session_status(
                self.slack, self.channel, self.thread_ts, SESSION_STATUS_SUSPENDED
            )
            if self._suspended and decider is not None:
                decider.on_decided(request_id, self._schedule_resume)

    def _schedule_resume(self) -> None:
        # A future's done-callback runs in the context it was added from -- this
        # turn's -- so the write fence still applies to the resume it starts.
        task = asyncio.ensure_future(self._resume_from_suspended())
        self._resume_tasks.add(task)
        task.add_done_callback(self._resume_tasks.discard)

    async def _settle_resumes(self) -> None:
        """Let a resume started by an approval decision land before the turn's last
        status, so a late ``processing`` can never follow the closing ``active``."""
        pending = [task for task in self._resume_tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _cancel_resumes(self) -> None:
        """Stop every resume at teardown and wait for each to finish unwinding, so a
        ``processing`` already on its way cannot reach Slack after the closing
        clear. A resume's own failure is swallowed, as the write already is."""
        self._suspended = False
        pending = [task for task in self._resume_tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _resume_from_suspended(self) -> None:
        """Put a session paused on an approval back to ``processing``; never raises."""
        if not self._suspended:
            return
        self._suspended = False
        await set_session_status(
            self.slack, self.channel, self.thread_ts or None, SESSION_STATUS_PROCESSING
        )
