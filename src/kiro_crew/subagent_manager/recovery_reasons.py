"""What a sub-agent run records when its recovery respawn could not start.

``CancellationCoordinator._schedule_cancel_recovery_impl`` respawns a run for one
of several reasons; when the respawn itself fails, the run ends with the error
and tombstone cause named here, so each reason says what it was trying to do.
"""

from __future__ import annotations

from typing import Any

#: Appended to the error of a run whose recovery was refused by
#: :func:`refuse_beside_unended_kill`.
NOT_RERUN_BESIDE_IT = (
    "the first attempt's process was not confirmed stopped, "
    "so the run was not started again beside it"
)


async def refuse_beside_unended_kill(info: Any) -> None:
    """Raise when the first attempt's process may still run this conversation.

    The first attempt's teardown kill reported a failure, or stopped at its bound
    and runs on (``SubagentInfo._late_kill``). That kill is waited for once, up to
    the same bound; a process still not confirmed gone refuses the respawn, since
    a replacement beside it would put two processes on one conversation. The
    respawn's failure arm then records the run failed, with the leak on its
    tombstone and the first attempt's pid still on the record for the next start.
    A kill that did end the process is forgotten here, so the replacement's own
    teardown is judged by its own kill alone.
    """
    import asyncio

    # Imported here: kiro_crew.subagent imports this module's package at load.
    from kiro_crew.subagent import _TEARDOWN_KILL_TIMEOUT

    if not info._kill_unconfirmed:
        return
    late = info._late_kill
    if late is not None and not late.done():
        await asyncio.wait({late}, timeout=_TEARDOWN_KILL_TIMEOUT)
    if info.process_stop_unconfirmed:
        raise RuntimeError("the first attempt's process stop was not confirmed")
    info._kill_unconfirmed = False
    info._late_kill = None


def recovery_failed(reason: str, info: Any) -> tuple[str, str]:
    """``(info.error, tombstone cause)`` for a recovery respawn of *reason* that failed."""
    error, cause = _recovery_failed(reason, info)
    if getattr(info, "process_stop_unconfirmed", False) is True:
        from kiro_crew.process_identity import with_kill_failure

        error = with_kill_failure(error, NOT_RERUN_BESIDE_IT)
    return error, cause


def _recovery_failed(reason: str, info: Any) -> tuple[str, str]:
    if reason == "context_overflow":
        return (
            "agent context exceeded the model window and the dedicated-session "
            "recovery could not start",
            "error",
        )
    if reason == "session_not_found":
        return (
            "the backend lost this run's session and the fresh-runtime re-run could not start",
            "error",
        )
    if reason == "backend_failover":
        # The refused attempt's own error leads: it is why the run failed. The
        # tail says the failover chain was tried and could not take the run.
        detail = getattr(info, "_failover_detail", "") or "the backend refused the first request"
        return (
            f"{detail} (agent.acp_failover could not start the run on another backend)",
            "error",
        )
    return "cancelled (recovery failed)", "cancelled"
