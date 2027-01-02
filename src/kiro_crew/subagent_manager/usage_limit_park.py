"""A Crew sub-agent that meets a spent usage limit waits for its reset instead of failing.

The rule is :mod:`kiro_crew.usage_limit_pause`; this is its sub-agent half, called
from the turn loop (``run_turn``) for an error the retry ladder does not retry.
The dependency adapter turns a spent limit that names its reset into a retryable
``quota_exhausted`` signal on one scope (``taskq/adapters/acp_provider``); every
other error, and a limit whose reset is not known, is raised again here exactly
as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import Iterator
from typing import Any

from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS
from kiro_crew.platform_compat import awake_now

#: How far the reaper's deadline moves out while a run waits: past any reset a limit
#: can name (``MAX_RESET_AHEAD_SECS``) plus a day for the staged wake and the lane.
#: The wait itself is bounded by the dependency wait's own timeout.
_REAPER_HOLD_SECS = MAX_RESET_AHEAD_SECS + 86_400


@contextlib.contextmanager
def _execution_budget_paused(info: Any) -> Iterator[None]:
    """Stop the run's execution budget for the whole wait, lane re-admission included.

    Time parked is not run time. The ``asyncio.timeout`` around the run
    (``info._exec_timeout``) is suspended and given back its remaining time after
    the wait; the reaper's ``info.timeout_secs`` is moved out during the wait and
    then set to its old value plus the time the wait took.
    """
    loop = asyncio.get_running_loop()
    started = awake_now()
    deadline: Any = getattr(info, "_exec_timeout", None)
    when = deadline.when() if deadline is not None else None
    remaining = None if when is None else max(0.0, when - loop.time())
    if remaining is not None:
        deadline.reschedule(None)
    budget = getattr(info, "timeout_secs", 0)
    owns_budget = isinstance(budget, int) and not isinstance(budget, bool) and budget > 0
    if owns_budget:
        info.timeout_secs = budget + _REAPER_HOLD_SECS
    info._exec_pause_started_mono = started
    try:
        yield
    finally:
        waited = awake_now() - started
        info._exec_paused_secs += waited
        info._exec_pause_started_mono = None
        if owns_budget:
            info.timeout_secs = budget + math.ceil(waited)
        if remaining is not None:
            deadline.reschedule(loop.time() + remaining)


async def resend_after_usage_limit(
    run: Any,
    info: Any,
    exc: Exception,
    client: Any,
    output: object,
    full_message: str,
) -> str:
    """Park *info* on the usage-limit scope until the reset; the message to send once woken.

    *run* is the turn loop's coordinator (``run._manager`` is the manager); *output*
    is truthy when the turn already streamed text or ran a turn. Raises *exc* when
    the run does not wait: no dependency coordinator, the error is no spent
    limit with a known reset, the operator's ``agent.acp_failover``
    chain moves this run to another backend (failover wins over the wait), or the
    coordinator could not hold the run. After any output the woken run sends the
    continuation the turn loop sends after a transient error; with none it drops the refused prompt and sends *full_message*
    again, as the dependency wait in the turn loop does.
    """
    from kiro_crew.acp_failover_chain import runtime_hop_verdict
    from kiro_crew.llm_helpers import _discard_failed_prompt
    from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG
    from kiro_crew.taskq.dependency import KIND_QUOTA_EXHAUSTED, classify_exception
    from kiro_crew.usage_limit_pause import note_hold, reset_from_usage, resolve_reset

    manager = run._manager
    coordinator = await manager.dependency_coordinator_async()
    if coordinator is None:
        raise exc
    # Before the usage read: a run that moves to another backend needs no reset.
    if runtime_hop_verdict(info, exc, shutting_down=manager._shutting_down) is not None:
        raise exc
    if getattr(exc, "kiro_usage_limit", False) is True:
        # A Kiro 402 names no reset: read usage first. Outside the run's execution
        # budget, so the read cannot end the run as a timeout in place of its limit.
        with _execution_budget_paused(info):
            await resolve_reset(exc)
    signal = classify_exception(exc)
    if signal is None or signal.kind != KIND_QUOTA_EXHAUSTED or signal.terminal:
        raise exc
    if signal.retry_at is not None:
        note_hold(signal.retry_at, from_usage=reset_from_usage(exc))
    info._usage_limit_wait = True
    try:
        with _execution_budget_paused(info):
            parked = await manager._yield_for_dependency(info, signal)
    finally:
        info._usage_limit_wait = False
    if parked is not True:
        raise exc
    # The wait was no silence of the run's own: idle time starts again at the wake, and a
    # stall flagged before the wait ends with it, so a later silence is read afresh.
    await manager._touch_activity(info)
    if output or info.tool_count > 0:
        return _TRANSIENT_CONTINUE_MSG
    await _discard_failed_prompt(client, f"Subagent {info.id}")
    return full_message


__all__ = ["resend_after_usage_limit"]
