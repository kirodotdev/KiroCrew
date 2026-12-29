"""How a sub-agent run ends the prompt it stops at its turn or child-escalation limit.

``run_turn._run_inner_impl`` answers the request that crossed the limit, records the
failure, and calls :func:`end_limited_prompt`, then writes the tombstone. The backend
bills a prompt in its terminal, so the prompt is cancelled and the run's own stream is
read on to its end, and the terminal's usage is recorded as a completed or stopped
prompt's is. The cancel grace of the provider's transport bounds the wait for the
backend: the session handle ends an unanswered cancel with a ``cancel_unacked``
terminal of its own, and the per-session client raises. Neither is the backend's
terminal, so neither writes a usage row (the "sub-agent stopped at a limit records its
prompt's credits" entry in ``docs/decisions/``).

:func:`keep_streamed_partial` keeps the text a run's other cut endings (its deadline,
a reap, a cancel, a give-up) streamed the way a limit's is kept.

The turn limit counts the run's own tool calls that need approval (:class:`OwnCalls`),
once per call however many permission requests the call raises. Before the limit,
:func:`warn_near_turn_limit` tells the model once, inside the running turn, how few tool
calls it has left, so a model that writes its answer last can write it before the limit
ends the run.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED, InFlightIdSet
from kiro_crew.context_management import apply_completion_keep
from kiro_crew.deny_notice import steer_notice_into_refused_turn
from kiro_crew.llm_helpers import usage_has_billing

if TYPE_CHECKING:
    from kiro_crew.tool_permission import BailReason

#: The run is told how many tool calls it has left once this many or fewer remain.
TURN_LIMIT_WARN_CALLS = 3

#: The most permission requests a run's child processes may raise, whatever its turn
#: limit: with one the bound is three times it, at least 60 and never above this, and
#: with none it is this. A run's own tool-call limit has no ceiling; this separate bound
#: keeps the one it had when that limit could not pass 1000.
CHILD_ESCALATION_CEILING = 3000


#: The transport deadline of a prompt that has no run deadline: a year, so no real run
#: reaches it and the provider still gets a finite number.
NO_DEADLINE_SECS = 365 * 24 * 3600


def mark_limit_ended(manager: Any, info: Any, result_text: str, error: str) -> bool:
    """Record a run ended at a limit: its partial result, its failure, the in-run
    terminal flip. The caller then ends the prompt with :func:`end_limited_prompt`.

    The one writer of a limit's ending (a turn limit, the credit budget, the
    child-escalation limit). ``False``, with nothing recorded, when another ending
    already owns the run (:func:`ending_owned`): a Stop that landed while the limit's
    request was being answered keeps its ending, and the caller leaves the run to it.
    """
    from kiro_crew import subagent as ns

    if ending_owned(info):
        return False
    info.result = result_text or "_Partial output._"
    info.error = error
    info.done = True
    manager.arm_report_in_flight(info)
    ns.Stats().inc_subagent_failed()
    ns.logger.warning("Subagent %s hit %s", info.id, error)
    return True


def ending_owned(info: Any) -> bool:
    """Whether another ending already owns *info*: it is done, an error is already
    stamped (a failed child under ``on_child_failure=fail_parent`` and an expired wait
    stamp it and only schedule their cancel), or a Stop, a parent end or a reap has
    begun (their teardown cancels the run task only later, so the run can still be
    reading its stream). A limit crossed then must not replace that ending with its
    own failure, nor name itself as the reason a request is refused."""
    # Imported here: ``run`` imports the modules that import this one.
    from kiro_crew.subagent_manager.run import _stop_in_progress

    return bool(info.done or info.error) or _stop_in_progress(info)


async def end_if_spent(
    manager: Any,
    info: Any,
    usage: Any,
    text: str,
    end_prompt: "Callable[[BailReason], Awaitable[None]]",
) -> bool:
    """End the prompt in flight when the run has crossed its credit budget.

    For the point where no request waits to be refused: a tool the engine runs itself
    surfaces as a tool-call frame, so the run loop asks this once every dispatched call
    has returned. *end_prompt* cancels the prompt and reads it to its terminal
    (:func:`end_limited_run`). ``True`` when the run ended.
    """
    cause, error = limit_reached(manager, 0, 0, usage, info)
    if cause is None or not mark_limit_ended(manager, info, text, error):
        return False
    await end_prompt(cause)
    return True


def child_escalation_limit(turn_limit: int) -> int:
    """The volume bound on a run's child-origin permission requests, which a turn limit
    does not count."""
    if turn_limit <= 0:
        return CHILD_ESCALATION_CEILING
    return min(max(turn_limit * 3, 60), CHILD_ESCALATION_CEILING)


def limit_reached(
    manager: Any, turns: int, turn_limit: int, usage: Any, info: Any = None
) -> "tuple[BailReason | None, str]":
    """The limit a run has crossed at its own tool call, as ``(bail reason, error)``.

    A turn limit and a credit budget (``manager._default_max_credits``) end a run; each
    is off at 0, and a run with neither is ended by its parent, its user or its own
    finish. ``(None, "")`` when no limit is crossed, and when *info* is given and its
    ending is already owned (:func:`ending_owned`), so a request that arrives during a
    Stop is answered as the stop's, not as a limit's. *usage* is the run's credit
    accounting, read only when a credit budget is set.
    """
    if info is not None and ending_owned(info):
        return None, ""
    if turn_limit > 0 and turns > turn_limit:
        return "turn_limit", f"turn_limit:{turn_limit}"
    credit_limit = float(manager._default_max_credits)
    if credit_limit > 0 and usage.live_credits() > credit_limit:
        return "credit_limit", f"credit_limit:{credit_limit:g}"
    return None, ""


def turn_limit_warning(turns: int, turn_limit: int) -> str:
    """The notice for the run's *turns*-th own tool call, or ``""`` when that call is
    not the one the run is warned at.

    The warning goes with the call after which at most :data:`TURN_LIMIT_WARN_CALLS`
    remain, or with the first call when the limit is that small, so it is sent once.
    """
    if turn_limit <= 0 or turns != max(turn_limit - TURN_LIMIT_WARN_CALLS, 1):
        return ""
    left = turn_limit - turns
    limit = f"{turn_limit} tool call{'' if turn_limit == 1 else 's'}"
    calls = (
        "no more tool calls" if left <= 0 else f"{left} more tool call{'' if left == 1 else 's'}"
    )
    return (
        f"[Kiro Crew host notice] This run is limited to {limit}. After the call you just "
        f"made, it can make {calls}. A call past the limit does not run, and the run then "
        "ends with only the text you have already written. Write your final result now, "
        "in your reply, before you run out."
    )


async def warn_near_turn_limit(
    client: Any, turns: int, turn_limit: int, *, log: logging.Logger, run_id: str
) -> bool:
    """Steer :func:`turn_limit_warning` into the running turn when this call carries it.

    Awaited while the call's permission request is still unanswered, as a deny notice
    is, so the turn is in flight and the model reads the notice at its next inference,
    inside the same prompt: no prompt is added and the limit is unchanged. Only a
    harness whose steer reaches the running turn (``supports_refusal_steer``) gets it;
    elsewhere nothing is sent. Best effort: False when nothing was sent.
    """
    notice = turn_limit_warning(turns, turn_limit)
    if not notice or not await steer_notice_into_refused_turn(client, notice):
        return False
    log.info("Subagent %s: told it has %d tool calls left", run_id, turn_limit - turns)
    return True


class OwnCalls:
    """The run's own calls that need approval, counted by its turn limit and not finished.

    An auto-approved call raises no request, so it is not counted here (it bumps
    ``info.tool_count``). One call that needs approval is one turn, however many
    requests it raises: KAS asks for an ``execute_bash`` call that passes ``cwd``
    twice on the call's one id, for the command and then for the directory ("List
    Directory"). Only that one repeat is free: each request past the second on one
    id counts again. An id is kept from its first counted request until the call's
    terminal result (:meth:`finished`) or the next prompt (:meth:`clear`), so a later
    call that reuses a finished call's id counts again. The ids are held in two
    :class:`InFlightIdSet` instances, the bounded set of one turn's open calls: an id
    the counted set evicted counts again at its next request, as a request with no id
    always does; an id the spent set evicted gets one more free repeat. The first
    eviction in a prompt logs one WARNING naming the run.
    """

    def __init__(self) -> None:
        self._ids = InFlightIdSet()  # counted calls
        self._repeated = InFlightIdSet()  # counted calls whose free repeat is spent

    async def count(self, client: Any, info: Any, turns: int, turn_limit: int, event: Any) -> int:
        """The run's tool-call count after its own permission request *event*.

        The second request for a kept id leaves *turns* as it is, and so does a call made
        again after its late approval (``LateApprovals.counted``); any other counts and
        may carry the near-limit notice (:func:`warn_near_turn_limit`).
        """
        from kiro_crew import subagent as ns

        call_id = event.tool_call_id or ""
        if call_id and call_id in self._ids and call_id not in self._repeated:
            self._keep(self._repeated, call_id, info.id)
            return turns
        if call_id and call_id not in self._ids:
            self._keep(self._ids, call_id, info.id)
        if info._late_approvals is not None and info._late_approvals.counted(event, client):
            return turns
        info.turns = turns = turns + 1
        await warn_near_turn_limit(client, turns, turn_limit, log=ns.logger, run_id=info.id)
        return turns

    def _keep(self, held: InFlightIdSet, call_id: str, run_id: str) -> None:
        from kiro_crew import subagent as ns

        first_eviction = not (self._ids.evicted_count or self._repeated.evicted_count)
        held.add(call_id)
        if first_eviction and held.evicted_count:
            # Once per prompt: :meth:`clear` resets the sets' eviction counts.
            ns.logger.warning(
                "Subagent %s: too many calls that need approval are open in this "
                "prompt to keep them all; a repeat approval for an older one may "
                "now cost another turn",
                run_id,
            )

    def finished(self, tool_call_id: str, late: Any = None) -> None:
        """Forget a call its terminal result ended, in the run's ``LateApprovals`` too."""
        if late is not None:
            late.finished(tool_call_id)
        self._ids.discard(tool_call_id)
        self._repeated.discard(tool_call_id)

    def clear(self) -> None:
        """Forget every call at a new prompt: an id names a call within one prompt."""
        self._ids.clear()
        self._repeated.clear()


def keep_limit_partial(info: Any, text: str, mode: str, max_chars: int) -> None:
    """Flag the text a limit stopped as the run's partial, held to the completion keep.

    The parent's completion quotes a failed run's output only when ``info.partial`` is
    set, so without the flag a run stopped at its limit reaches it as the error alone.
    As at the run's own ending, the text loses the steering acks, quoted directive
    markers and ``[OPTIONS:]`` tags and is redacted whole before the keep cuts it, so a
    cut never strands a secret away from the label its redactor reads. With no text
    left, or only whitespace, the result is ``_Partial output._``, not flagged.
    """
    # Imported when a limit is hit: messaging.driver and slack.format load the
    # messaging layer, which this module does not otherwise need.
    from kiro_crew.messaging.driver import strip_steering_markers
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls
    from kiro_crew.session_directive import strip_quoted_markers
    from kiro_crew.slack.format import extract_options

    cleaned = extract_options(strip_quoted_markers(strip_steering_markers(text)))[0]
    info.partial = bool(cleaned.strip())
    info.result = "_Partial output._"
    if info.partial:
        cleaned, _ = redact_exfiltration_urls(cleaned)
        cleaned, _ = redact_credentials(cleaned)
        info.result_truncated = max_chars > 0 and len(cleaned) > max_chars
        info.result = apply_completion_keep(cleaned, mode, max_chars)


async def end_limited_run(
    manager: Any,
    info: Any,
    client: Any,
    stream: Callable[[], Any],
    usage: Any,
    persist_row: Callable[[Any], None],
    refuse: Callable[[Any], Awaitable[object]],
    text: str,
    cause: "BailReason",
    *,
    log: logging.Logger,
) -> None:
    """End a run at a limit: keep its partial, end the prompt, write the tombstone."""
    keep_limit_partial(info, text, manager._completion_keep, manager._completion_keep_chars)
    try:
        await end_limited_prompt(
            client, stream, refuse, usage, persist_row, log=log, run_id=info.id
        )
    finally:
        await manager._write_tombstone_off_loop(info, cause)


async def over_budget(
    manager: Any,
    info: Any,
    usage: Any,
    text: str,
    bailed: list[bool],
    apart: Callable[[str], str] = str,
) -> bool:
    """End a run whose settled credits crossed its budget, before it opens a prompt.

    The run's stream settles a prompt's usage in four places, and each is followed by
    this check before the run waits or sends anything: the top of the prompt loop (after
    a refusal resume or a Stop hook continuation settled and looped), the withheld
    terminal's branch before its stop-recovery or infrastructure-retry wait, and the
    failed prompt's branch before its usage-limit park or retry backoff. Those prompts
    open with no tool call ahead of them, so the per-call checks never see the spend of
    the one just settled; a recovery that starts the same record again carries the
    credits its first attempt spent, so its first prompt is checked too. No prompt is in
    flight here, so there is nothing to cancel. The partial kept is this attempt's text,
    or what an earlier attempt of the record streamed. ``True`` when the run ended, with
    *bailed* set so the run loop writes no second ending. *apart* sets
    the parts of *text* apart (``turn_support.Parts``).
    """
    cause, error = limit_reached(manager, 0, 0, usage, info)
    if cause is None:
        return False
    text = apart(text) or getattr(info, "streaming_text", "") or ""
    if not mark_limit_ended(manager, info, text, error):
        return False
    bailed[0] = True
    keep_limit_partial(info, text, manager._completion_keep, manager._completion_keep_chars)
    await manager._write_tombstone_off_loop(info, cause)
    return True


def keep_streamed_partial(info: Any, manager: Any) -> None:
    """Keep what a run streamed as its partial when its failed ending left no result.

    A deadline, a reap, a cancel and the overflow and session-not-found give-ups cut a
    run mid-turn, so its output is the text it streamed. It is kept as
    :func:`keep_limit_partial` keeps a limit's, under the manager's completion keep.
    """
    if not info.result and info.streaming_text:
        mode, max_chars = manager._completion_keep, manager._completion_keep_chars
        keep_limit_partial(info, info.streaming_text, mode, max_chars)


async def end_limited_prompt(
    client: Any,
    stream: Callable[[], Any],
    refuse: Callable[[Any], Awaitable[object]],
    usage: Any,
    persist_row: Callable[[Any], None],
    *,
    log: logging.Logger,
    run_id: str,
) -> None:
    """Cancel the prompt a limit stopped, read its stream to the end and settle its usage.

    *stream* is a weak reference to the run's stream, so no frame here holds it. *refuse*
    answers each permission request that arrives, with the limit's bail. The first
    terminal is kept, also when a later read fails. When its usage carries billing and it
    is not ``cancel_unacked``, it is settled and written as the prompt's usage row. A
    cancel that is not ``acked``, a read that fails or ends before the first terminal,
    ``cancel_unacked`` and a terminal with no billing write no row, and the attempt
    settles from the provider's current prompt stats.
    """
    # circular import: kiro_crew.subagent imports subagent_manager while it initialises;
    # by the time a run reaches a limit it is loaded.
    from kiro_crew import subagent as ns

    ended: Any = None
    try:
        try:
            # No wait for the ack here: this run is the stream's one reader.
            acked = await client.cancel(wait_ack_timeout=0) == "acked"
        except Exception:
            log.warning("Subagent %s: the limit's cancel failed", run_id, exc_info=True)
            acked = False
        if acked:
            async for event in stream():
                if event.kind == ns.EVENT_PERMISSION_REQUEST:
                    try:
                        await refuse(event)
                    except Exception:
                        log.exception(
                            "Subagent %s: failed to reject a request after a limit", run_id
                        )
                elif event.kind == ns.EVENT_COMPLETE and ended is None:
                    ended = event
    except Exception:
        log.warning(
            "Subagent %s: finishing the limit's prompt failed (%s)",
            run_id,
            "no terminal" if ended is None else "after its terminal",
            exc_info=True,
        )
    finally:
        billed = getattr(ended, "usage", None)
        if (
            billed is not None
            and getattr(ended, "stop_reason", "") != STOP_REASON_CANCEL_UNACKED
            and usage_has_billing(billed)
        ):
            usage.settle(ended)
            persist_row(ended)
        else:
            usage.settle()
