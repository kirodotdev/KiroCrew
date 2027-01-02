"""The runtime fabric's half of a chat turn's retry and throttle handling
(:mod:`kiro_crew.dashboard.chat_turn.recovery` and ``.acp_recovery``), loaded only
with the switch on. It lives outside ``chat_turn``: that package imports each of its
modules when the runner composes.

The agent budget and the learned throttle cap hear every throttle a chat turn
surfaces, and a dispatched worker waits out its backoff outside the turn; with the
switch off main's ``_shared_dependency_delay`` reports to the adaptive controller
only and the turn sleeps. A chat whose session another program runs says so while its
message waits.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger("kiro_crew.dashboard.chat_turn.recovery")


def turn_account(turn: Any) -> str:
    """The sign-in the turn's process loaded, for the learned throttle cap; ``""`` unknown."""
    from kiro_crew.learned_throttle_cap import account_of

    try:
        return account_of(turn.state.sessions.get_provider(turn.session_key))
    except Exception:  # noqa: BLE001 - an unreadable stamp is the gateway's own sign-in
        return ""


def shared_dependency_delay(
    exc: BaseException, local_delay: float, *, slot_key: str, account: str = ""
) -> float:
    """The delay a transient provider error should wait: the LOCAL backoff, floored
    by the dependency coordinator's shared schedule for the error's scope.

    The main chat holds no task row, so it never joins the coordinator's
    schedule (that would persist wait events for a row that does not exist);
    it reads the scope's ``retry_at`` so five sessions throttled by one
    provider wait out ONE cooldown instead of five. A typed throttle is also
    reported to the adaptive controller (``record_provider_throttle``): a
    provider 429 is a per-provider signal there, never a host signal.

    The agent budget hears every throttle (:meth:`AgentBudget.note_throttle`): a
    per-account rate throttle (``AcpError.user_rate_limit``, no retry-after) teaches
    its learned cap; any other throttle holds new agent turns, for the server's
    retry-after when one came. *account* names the sign-in the turn ran under.
    *slot_key* is the turn's session key (``effective_session_key``), the key the
    budget recorded its claim under, never the bare slot key.
    """
    from kiro_crew.taskq.dependency import (
        KIND_CONCURRENCY_EXCEEDED,
        KIND_RATE_LIMITED,
        classify_exception,
        shared_retry_at,
    )

    try:
        signal = classify_exception(exc)
    except Exception:
        return local_delay
    if signal is None or signal.terminal:
        return local_delay
    from kiro_crew.agent_budget import AGENT_BUDGET, PERSON_THROTTLE_DELAY_SECS

    throttled = signal.kind in (KIND_RATE_LIMITED, KIND_CONCURRENCY_EXCEEDED)
    if throttled:
        report_throttle(exc, signal, slot_key=slot_key, account=account)
    if throttled and AGENT_BUDGET.is_person(slot_key):
        # Not the cooldown agents share, but the provider's own word: sent earlier, each
        # retry of the person's ladder is refused again.
        own = 0.0 if signal.retry_at is None else float(signal.retry_at) - time.time()
        return max(0.0, min(float(local_delay), PERSON_THROTTLE_DELAY_SECS), own)
    delay = float(local_delay)
    if signal.retry_at is not None:
        delay = max(delay, float(signal.retry_at) - time.time())
    shared = shared_retry_at(signal.dependency_scope)
    if shared is not None:
        delay = max(delay, shared - time.time())
    return max(0.0, delay)


def report_throttle(exc: BaseException, signal: Any, *, slot_key: str, account: str) -> None:
    """Tell the agent budget and the adaptive controller that *slot_key*'s turn was
    throttled (*signal*: its ``taskq.dependency`` signal, a rate or concurrency kind).

    A per-account rate throttle teaches the budget's learned cap; any other holds new
    agent turns, for the server's retry-after when one came. The retry arm and the
    after-output continue arm both call it, so every throttle a chat turn surfaces
    reaches the budget, whichever way the turn resumes.
    """
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.learned_throttle_cap import teach_from_throttle

    # New agent turns wait while the account is throttled; a person goes first.
    if not teach_from_throttle(exc, key=slot_key, account=account, signal=signal):
        # The service's own limit holds every account; the account's own, that one.
        own = getattr(exc, "user_rate_limit", False) is True
        AGENT_BUDGET.note_throttle(
            key=slot_key,
            account=account if own else "",
            retry_after=(None if signal.retry_at is None else float(signal.retry_at) - time.time()),
        )
    try:
        from kiro_crew.adaptive.controller import current as _current_controller

        controller = _current_controller()
        if controller is not None:
            controller.record_provider_throttle(signal.dependency_scope)
    except Exception:
        logger.debug("provider throttle report failed for slot %s", slot_key, exc_info=True)


def report_throttle_after_output(exc: BaseException, *, slot_key: str, account: str) -> None:
    """:func:`report_throttle` for a turn that already streamed output: the continue
    arm waits its own short backoff, so only the report is wanted. Never raises."""
    from kiro_crew.taskq.dependency import (
        KIND_CONCURRENCY_EXCEEDED,
        KIND_RATE_LIMITED,
        classify_exception,
    )

    try:
        signal = classify_exception(exc)
        if signal is None or signal.terminal:
            return
        if signal.kind in (KIND_RATE_LIMITED, KIND_CONCURRENCY_EXCEEDED):
            report_throttle(exc, signal, slot_key=slot_key, account=account)
    except Exception:  # noqa: BLE001 - a report never fails the turn's recovery
        logger.debug("throttle report after output failed for slot %s", slot_key, exc_info=True)


def turn_dependency_delay(turn: Any, exc: BaseException, local_delay: float) -> float:
    """:func:`shared_dependency_delay` under *turn*'s budget key and sign-in."""
    return shared_dependency_delay(
        exc, local_delay, slot_key=turn.session_key, account=turn_account(turn)
    )


def turn_throttled_after_output(turn: Any, exc: BaseException) -> None:
    """:func:`report_throttle_after_output` for *turn*: most agent turns that meet a
    throttle have already streamed something, and it teaches the agent budget too."""
    report_throttle_after_output(exc, slot_key=turn.session_key, account=turn_account(turn))


def waits_for_holder(turn: Any, exc: Any, retry: bool) -> bool:
    """Whether the ladder sends *turn*'s message again; *retry* is its own answer. Another
    program runs the session (``acp.held_elsewhere_fabric``), so the engine took nothing of it.

    Past the wait the error card is the turn's last word: no other model ends that program's
    hold, and it says nothing against the conversation. A nested prompt queues no retry.
    """
    if turn._agent_spawn_context_sent:
        # Only a session's first prompt carries the start hooks' output.
        turn.state.sessions.mark_agent_spawn_context_owed(turn.session_key)
    if retry and turn._prompt_depth == 0:
        return True
    exc.transient = False
    return False


def note_holder(slot: Any, exc: Any) -> None:
    """One row names the program that runs the session, for as long as the message waits.

    None while an engine of this gateway closes it there, because a later send is taken
    then. The re-sends are the only rows of a wait, so any other row after it ended that.
    """
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.state import _TURN_CONTINUING_INJECT_KINDS
    from kiro_crew.security import redact

    if exc.closing:
        return
    holder = redact(exc.holder)
    for row in reversed(slot.messages):
        meta = row.get("meta") or {}
        if meta.get(gn.GATEWAY_NOTICE_ARGS_KEY) == {"holder": holder}:
            return
        if meta.get("injectKind") not in _TURN_CONTINUING_INJECT_KINDS:
            break
    slot.append(
        "notice",
        f"This chat is open in another program{holder}. "
        "Your message waits up to 5 minutes for it to close there.",
        "msg msg-info",
        meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_HELD_ELSEWHERE, holder=holder),
    )


async def hold_retry(turn: Any, delay: float, exc: BaseException) -> bool:
    """Hold the retry *exc* queues after this turn for *delay*, outside the turn: the turn
    ends now, handing back its session lease and agent-budget place
    (``dashboard/worker_recovery.py``). False when this turn is not one to hold; the
    caller then sleeps in the turn, as main."""
    from kiro_crew.dashboard import chat_runner, worker_recovery

    slot = turn.slot

    def _stopped_while_held(stopped: bool) -> bool:
        if not (
            stopped or chat_runner._should_suppress_requeue(slot) or chat_runner._stop_pressed(turn)
        ):
            return False
        end_dropped_transient_replay(slot, exc)
        return True

    return await worker_recovery.hold_instead_of_sleep(turn, delay, on_stop=_stopped_while_held)


def end_dropped_transient_replay(slot: Any, exc: BaseException) -> None:
    """A Stop dropped a held retry's re-send: the ladder's last row and the per-turn
    budget refresh, as the in-turn Stop arm of ``_on_acp_transient_retry`` writes them."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.llm_helpers import acp_error_is_throttle

    if getattr(exc, "held_elsewhere", False) is not True:
        # The runner binds every owner name at compose time; mypy sees only its imports.
        getattr(chat_runner, "_append_transient_give_up")(slot, acp_error_is_throttle(exc))
    slot._transient_5xx_retries = 0
    slot._turn_retries = {}
    slot._infra_retries = 0
    slot._fallback_candidate_idx = 0
    slot._fallback_walked = []
