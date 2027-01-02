"""ACP stop reasons and their classes, split out of ``kiro_crew.acp.types`` by size.

Every name here stays importable from ``kiro_crew.acp.types``, where callers read it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kiro_crew.recovery.ladder import SESSION_RECOVERY_MAX_ATTEMPTS

# ── Stop Reasons ──

STOP_REASON_CANCELLED = "cancelled"
STOP_REASON_END_TURN = "end_turn"
# Model-side content refusal ("response declined by the model"). Non-retryable:
# retrying the same prompt hits the same refusal, so chat_runner surfaces an
# actionable message instead of churning the retry ladder.
STOP_REASON_REFUSAL = "refusal"
# The Kiro service's own spelling of a content-filter refusal, as it appears in
# the ``stopReason`` field of a ``_kiro.dev/metadata`` notification. It is
# NORMALISED to ``STOP_REASON_REFUSAL`` on the ``EVENT_COMPLETE`` that follows
# (see ``RefusalInfo``), so no consumer outside ``acp/`` ever compares against
# it; named here so the parser and its tests share one literal.
STOP_REASON_CONTENT_FILTERED_WIRE = "CONTENT_FILTERED"
# ACP's limit stops: the turn made the most model requests one turn may make
# (kiro-cli's per-turn request cap), or the model's reply reached its output
# token limit. Either way the turn was cut before it finished, after its steps
# ran, so it is a known ``failed`` that is never re-sent.
STOP_REASON_MAX_TURN_REQUESTS = "max_turn_requests"
STOP_REASON_MAX_TOKENS = "max_tokens"
# Both, for every reader that asks whether a turn was cut at a limit.
LIMIT_STOP_REASONS = frozenset({STOP_REASON_MAX_TURN_REQUESTS, STOP_REASON_MAX_TOKENS})
# Signalled by the ACP layer when a genuinely-wedged (stale) turn was probed via
# session/cancel and got no ack within the grace window — a confirmed wedge, not
# a done-but-missing-frame turn (which acks and completes normally). The
# dashboard routes this to reset+resume+continue-nudge auto-recovery.
STOP_REASON_STALE_RECOVER = "stale_recover"
# Signalled by the session handle when the backend never finished the turn within
# the turn ceiling: no complete frame arrived, so the turn's text is cut off.
STOP_REASON_TIMEOUT = "timeout"
# Signalled by the per-session watchdog when an in-flight tool was judged dead
# / stuck / UNKNOWN-past-budget and the session was cancelled. Kept in the
# "error:" family so callers without a dedicated branch fall back to the
# generic error handling; chat_runner routes it to a dedicated recovery
# (continue-nudge, NOT a verbatim re-run of the original message).
STOP_REASON_TOOL_STALL = "error: tool stall"
# Signalled by the ACP layer when automatic compaction reported `failed`
# and the backend then abandoned the turn (no prompt response, no
# end_turn) past the post-failure budget. Kept in the "error:" family so
# callers without a dedicated branch fall back to generic error handling;
# it triggers NO generic retry. The dashboard replays a turn only on a
# transient verdict, and otherwise closes it with a row saying it ended.
STOP_REASON_COMPACTION_FAILED = "error: compaction failed"
# Signalled by the session handle when a session/cancel got no ack within the
# cancel grace window and the runtime is still up: the caller is unblocked with
# this completion and the runtime is kept for its other sessions. Kept in the
# "error:" family, so it classifies as ``failed``; to the caller that sent the
# cancel it is that cancel, left unanswered.
STOP_REASON_CANCEL_UNACKED = "error: cancel unacked"


def engine_stop_reason(stated: object, *, refused: bool) -> str:
    """The engine's own word for ``AcpEvent.engine_stop_reason``: what its prompt answer
    *stated*, or ``refusal`` when it reported a content filter (*refused*)."""
    if refused:
        return STOP_REASON_REFUSAL
    return stated if isinstance(stated, str) else ""


def engine_cancelled(reader: Any, stated: object) -> bool | None:
    """Whether the engine ended *reader*'s turn as ``cancelled`` with nobody asking it to.

    *reader* is the session handle or client that read *stated*, the engine's own stop
    reason. False: Kiro Crew asked, with a ``session/cancel`` for this turn or by ending
    the process. None: the turn was not cancelled, or something else Kiro Crew sent can
    have cancelled it: a refused permission or a declined form of this turn
    (``_cancel_doubt``), or a cancel aimed at an earlier turn (``_stray_cancel``).
    """
    doubt = getattr(reader, "_cancel_doubt", False) or getattr(reader, "_stray_cancel", False)
    reader._stray_cancel = False
    if stated != STOP_REASON_CANCELLED:
        return None
    runtime = getattr(reader, "_runtime", None)
    killed = getattr(runtime, "_killed", False) is True
    if reader._cancelled or killed or getattr(reader, "_kill_sent", None):
        return False
    return None if doubt else True


def open_cancel_doubt(reader: Any) -> None:
    """Start a turn's doubt: none of the last turn's, only a stray cancel sent since."""
    reader._cancel_doubt = getattr(reader, "_stray_cancel", False)
    reader._stray_cancel = False


# ── Stop-reason classes ──
#
# ``EVENT_COMPLETE`` only says a stream/turn ENDED; it is not proof the work
# succeeded. Every entry that consumes a completion (main chat, sub-agent run,
# nested child, task runner) maps the raw ``stop_reason`` onto ONE of these
# classes through :func:`classify_stop_reason`, so the terminal/wait state a
# task lands in cannot drift between entries. The classes are the task-level
# vocabulary of ``docs/system-specs/modules/subagent.md`` ("Stop reason →
# state"): ``succeeded`` is a normal end of turn; ``stalled`` and
# ``recovering`` are RECOVERABLE (bounded continue-nudge budget, then
# ``failed``); ``cancelled`` and ``failed`` are terminal.
STOP_CLASS_SUCCEEDED = "succeeded"
STOP_CLASS_STALLED = "stalled"
STOP_CLASS_RECOVERING = "recovering"
STOP_CLASS_CANCELLED = "cancelled"
STOP_CLASS_FAILED = "failed"

#: Bounded continue-nudge budget shared by every entry that recovers a
#: ``stalled`` / ``recovering`` completion. The main chat's
#: ``slot._tool_stall_retries`` and the sub-agent run's ``_stop_recovery_used``
#: both count against this same number, so a wedged turn is retried the same
#: number of times whichever surface it runs on. The number itself is the
#: recovery ladder's L3 in-place budget (``recovery.ladder``), the one place
#: every session-level retry count is defined; this name is its re-export for
#: the stop-reason consumers.
STOP_RECOVERY_MAX_RETRIES = SESSION_RECOVERY_MAX_ATTEMPTS

#: Prefix of the "error:" family (transport / process failures the ACP layer
#: synthesises a completion for). Kept as one literal so no consumer spells
#: ``startswith("error:")`` on its own.
_STOP_REASON_ERROR_PREFIX = "error:"


@dataclass(frozen=True)
class StopClass:
    """Classification of one ``EVENT_COMPLETE.stop_reason``.

    ``name`` is one of the ``STOP_CLASS_*`` constants. ``recoverable`` is True
    exactly for ``stalled`` and ``recovering``: the turn may be continued IN
    PLACE (a continue-nudge on the same session, never a verbatim re-run of
    the original task) within :data:`STOP_RECOVERY_MAX_RETRIES`, after which
    the run is ``failed``. ``retryable`` is True for the generic ``error:``
    family — an infrastructure failure the caller may re-queue the ORIGINAL
    message for (pipe death, process exit) — and False for a refusal, a
    non-transient compaction failure and an unknown reason, which repeat
    identically. ``known`` is False for a reason this table does not
    recognise; such a reason is still classified ``failed`` so it can never be
    mistaken for success, and callers may log it as unexpected.
    """

    name: str
    stop_reason: str
    recoverable: bool = False
    retryable: bool = False
    known: bool = True

    @property
    def is_success(self) -> bool:
        return self.name == STOP_CLASS_SUCCEEDED

    @property
    def is_terminal_failure(self) -> bool:
        return self.name == STOP_CLASS_FAILED

    @property
    def kept(self) -> bool:
        """The backend kept this turn in its transcript: a success, or a turn cut at
        its token or step cap, whose steps already ran."""
        return self.is_success or self.stop_reason in LIMIT_STOP_REASONS


def classify_stop_reason(
    stop_reason: str | None,
    *,
    compaction_transient: bool = False,
) -> StopClass:
    """Map a raw ACP ``stop_reason`` onto its :class:`StopClass`.

    The single mapping every completion consumer uses (see the table in
    ``docs/system-specs/modules/subagent.md``):

    - ``end_turn`` / absent → ``succeeded``
    - ``error: tool stall`` → ``stalled`` (recoverable)
    - ``stale_recover`` → ``recovering`` (recoverable)
    - ``cancelled`` → ``cancelled``
    - ``error: compaction failed`` → ``failed``, or ``recovering`` when the
      ACP layer recorded the compaction failure as transient
      (*compaction_transient*)
    - ``refusal`` → ``failed`` (never retried: the same prompt refuses again)
    - ``max_turn_requests`` / ``max_tokens`` → ``failed`` (never retried: the
      turn's steps already ran)
    - any other ``error:*`` → ``failed`` (retryable: transport / process death)
    - anything else → ``failed``, ``known=False``

    An absent reason (``""``/``None``) is a normal end of turn: providers that
    never populate the field would otherwise fail every run.
    """
    reason = stop_reason or ""
    if reason in ("", STOP_REASON_END_TURN):
        return StopClass(STOP_CLASS_SUCCEEDED, reason)
    if reason == STOP_REASON_TOOL_STALL:
        return StopClass(STOP_CLASS_STALLED, reason, recoverable=True)
    if reason == STOP_REASON_STALE_RECOVER:
        return StopClass(STOP_CLASS_RECOVERING, reason, recoverable=True)
    if reason == STOP_REASON_CANCELLED:
        return StopClass(STOP_CLASS_CANCELLED, reason)
    if reason == STOP_REASON_COMPACTION_FAILED:
        if compaction_transient:
            return StopClass(STOP_CLASS_RECOVERING, reason, recoverable=True)
        return StopClass(STOP_CLASS_FAILED, reason)
    if reason in (STOP_REASON_REFUSAL, STOP_REASON_MAX_TURN_REQUESTS, STOP_REASON_MAX_TOKENS):
        return StopClass(STOP_CLASS_FAILED, reason)
    if reason.startswith(_STOP_REASON_ERROR_PREFIX):
        return StopClass(STOP_CLASS_FAILED, reason, retryable=True)
    return StopClass(STOP_CLASS_FAILED, reason, known=False)
