"""A ``/compact`` on a backend that keeps its session when the compaction does not help.

Every other backend Crew compacts that is not harness-managed answers a failed
``/compact`` with a restart, and every other one answers a still-critical reading
with a reset; either ends the harness process. A member
of ``ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION`` (the set's comment says why)
keeps its session, its process and its history, and that has one cost of its own: a
worker that runs one prompt at a time answers the user's next prompt with an error
for as long as a summary call Crew stopped waiting for is still running. So the
turn is ended before the session is kept.

Two callers share this module, which is why it is neither's: the compaction
coordinator (``session_compaction``), through :class:`OwnCompactTurn`, and the
channels' ``messaging.commands.start_compaction``, through
:func:`run_then_end_own_turn`. It imports neither.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from kiro_crew.agent_sdk import TURN_STOP_REASON_END_TURN
from kiro_crew.agent_sdk.capabilities import capabilities_of

#: Seconds Crew waits for a ``/compact`` turn to end after it cancelled it. The idle
#: path's bound for the same cancel (``session_idle_compaction.IDLE_COMPACT_CANCEL_ACK_SECS``).
COMPACT_CANCEL_ACK_SECS = 5.0

#: Why a failed automatic ``/compact`` kept its session, by "is the backend
#: harness-managed", for the coordinator's one log line.
KEPT_BECAUSE = {True: "compacts on its own", False: "keeps its session on a failed compaction"}


def keeps_session_on_unhelpful_compaction(provider: Any) -> bool:
    """Whether a ``/compact`` that does not help leaves *provider*'s session alone.

    The cases are a ``/compact`` that fails, one that outlives its caller's wait,
    and an automatic one that completes but frees too little at a critical reading.
    Read from the backend's ``keeps_session_on_unhelpful_compaction`` capability. A
    provider that carries no real capability record answers False, so a double or
    an unknown backend takes the restart, the reset or the discard every other
    backend takes.
    """
    return capabilities_of(provider).keeps_session_on_unhelpful_compaction is True


#: What a harness says when it refuses a ``/compact`` because it has nothing to
#: summarize. Pi answers the prompt with an error carrying one of these: every entry
#: is recent enough to keep, or nothing was added since the last compaction.
_NOTHING_TO_COMPACT = ("nothing to compact", "already compacted")


def nothing_to_compact(exc: BaseException) -> bool:
    """Whether *exc* is the harness refusing a ``/compact`` it has no work for.

    Only the harness's own error answer counts. A subclass is another fault, such as a
    dead process, whose text can quote an earlier refusal from stderr.
    """
    # circular import: the ACP package eagerly recreates the providers/session cycle.
    from kiro_crew.agent_sdk.drivers.acp_vocab import AcpError

    if type(exc) is not AcpError:
        return False
    text = str(exc).lower()
    return any(phrase in text for phrase in _NOTHING_TO_COMPACT)


async def settle_refused(coordinator: Any, key: str, session: Any, stop_gen: int) -> str:
    """Settle an automatic ``/compact`` the harness refused: nothing failed.

    The session is healthy, so it is kept, and no failure is announced. The cooldown
    stops a ``/compact`` at every turn end. A critical reading resets nothing either,
    since a reset would lose the conversation.
    shortcut: a chat whose recent tool output fills a small window stays full and its
    next turn can end on an error; restart it on a confirmed overflow if that is common.
    A message queued behind the ``/compact`` has
    no turn end coming to run it, so its channel is woken. A Stop during the
    ``/compact`` (*stop_gen* is its count at the start) settles as any cancelled one.
    """
    if coordinator._stop_generation(key) > stop_gen:
        return await coordinator._settle_cancelled(key, session.provider.context_usage_pct())
    coordinator.state.cooldown_until[key] = (
        time.monotonic() + coordinator._deps.compact_failure_cooldown_secs
    )
    coordinator._deps.logger.info("Session %s has nothing to compact; kept, cooldown", key)
    coordinator._wake_drains(key)
    return "nothing_to_compact"


def task_compaction_outcome(provider: Any, result: dict[str, Any], threshold: float) -> str:
    """What the Task Runner's overflow arm takes a ``/compact`` to have ended as.

    The result's own type, with one exception. The arm tears a step down at
    *threshold* percent and compacts. A member of the set was reset there before
    Crew could compact it, and the task went on. A compaction of a member that
    completes and leaves the reading at or over *threshold* (one that reports no
    size leaves it where it was) would be torn down again at the step's next tool
    call, and the task would fail after the arm's last try. Such a compaction is
    ``completed, context still over``, which is not ``completed``, so the arm
    resets as it did before. Every other backend's result reads as it is.
    """
    kind: str = result.get("type", "unknown")
    still_over = kind == "completed" and keeps_session_on_unhelpful_compaction(provider)
    if still_over and provider.context_usage_pct() >= threshold:
        return "completed, context still over"
    return kind


class CompactTurnStillRunning(Exception):
    """Crew's ``/compact`` turn did not end within the bound after its cancel."""


async def run_then_end_own_turn(
    run: Callable[[], Awaitable[None]],
    provider: Any,
    budget: float,
    gave_up: Callable[[], None] | None = None,
) -> str | None:
    """Run Crew's own ``/compact`` for at most *budget*; past it, end that turn first.

    The cancel is sent while the stream is still being read. A stream closed first
    marks the turn done on the client, and ``provider.cancel`` then answers
    ``no_turn`` and writes nothing. *gave_up* is called before the cancel, so *run*
    can tell a turn Crew cancelled from one that ended on its own.

    Returns ``None`` when *run* ended inside *budget*, else the cancel's answer:
    ``acked``, or ``no_turn`` when the turn ended on its own between the budget and
    the cancel. Raises what *run* raised; :class:`CompactTurnStillRunning` when the
    turn did not end within :data:`COMPACT_CANCEL_ACK_SECS`, so the caller does not
    keep a session whose process answers nothing.
    """
    turn = asyncio.ensure_future(run())
    outcome: str | None = None
    try:
        done, _ = await asyncio.wait({turn}, timeout=budget)
        if not done:
            if gave_up is not None:
                gave_up()
            try:
                outcome = await provider.cancel(wait_ack_timeout=COMPACT_CANCEL_ACK_SECS)
            except Exception:
                outcome = "error"
            if outcome not in ("acked", "no_turn"):
                raise CompactTurnStillRunning(f"cancel answered {outcome}")
            try:
                await asyncio.wait_for(asyncio.shield(turn), COMPACT_CANCEL_ACK_SECS)
            except asyncio.TimeoutError:
                raise CompactTurnStillRunning("the stream did not end") from None
        turn.result()
        return outcome
    finally:
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)


class OwnCompactTurn:
    """The coordinator's automatic ``/compact`` on one session, and what became of it.

    ``cancelled``: Crew cancelled the turn at its budget. ``still_running``: that
    cancel did not end it within the bound. ``refused``: the harness had nothing to
    compact (:func:`nothing_to_compact`).
    """

    def __init__(self, provider: Any, logger: logging.Logger, key: str) -> None:
        self._provider = provider
        self._logger = logger
        self._key = key
        self.keeps_session = keeps_session_on_unhelpful_compaction(provider)
        self.cancelled = False
        self.still_running = False
        self.refused = False

    async def stream(self) -> AsyncIterator[Any]:
        """The ``/compact`` turn's events; a refusal ends them and sets ``refused``."""
        try:
            async for event in self._provider.stream_command("/compact"):
                yield event
        except Exception as exc:
            if not nothing_to_compact(exc):
                raise
            self.refused = True

    async def run(self, run: Callable[[], Awaitable[None]], budget: float) -> None:
        """:func:`run_then_end_own_turn`, recording what it did. For a member only."""

        def gave_up() -> None:
            self.cancelled = True

        try:
            await run_then_end_own_turn(run, self._provider, budget, gave_up)
        except CompactTurnStillRunning:
            self.still_running = True
            raise

    def status_after_cancel(self, stop_reason: str) -> str:
        """``completed`` for a cancelled turn that still ended ``end_turn``, else raises.

        The turn's own stop reason says which came first: ``end_turn`` is a
        compaction that finished before the cancel landed, and it is counted as it
        ended. The inline answer (``wait_for_compaction``) cannot say so, because it
        refuses any cancelled turn.
        """
        if stop_reason != TURN_STOP_REASON_END_TURN:
            raise RuntimeError("compaction cancelled at Crew's budget")
        return "completed"

    def keeps_after_failure(self) -> bool:
        """Whether the failed ``/compact`` leaves the session as it is.

        Not when the turn is still running: that process would answer nothing, so
        it takes the restart every other backend takes, and the log says so.
        """
        if not self.keeps_session:
            return False
        if self.still_running:
            self._logger.warning(
                "Session %s in-place /compact did not end within %.0fs of its "
                "cancel — recycling instead of keeping the session",
                self._key,
                COMPACT_CANCEL_ACK_SECS,
            )
            return False
        return True

    def keeps_still_critical(self, pct_before: float) -> bool:
        """Whether a compaction that freed too little at a critical reading keeps the session.

        ``_judge_compact_effect`` armed the cooldown, and the next threshold reading
        after it tries again. A reset would end a conversation nothing had to end.
        """
        if not self.keeps_session:
            return False
        self._logger.warning(
            "Session %s still at %.0f%% after compaction (was %.0f%%) — "
            "kept on a backend that keeps its session, cooldown, no reset",
            self._key,
            self._provider.context_usage_pct(),
            pct_before,
        )
        return True
