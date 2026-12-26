"""The bounded session close every in-process restart runs before it ends the process.

The dashboard's ``_restart_gateway`` and the Slack
``/kirocrew restart`` (``_handle_restart``) each close every session with
``SessionManager.close_all()`` and then exec or exit, which is the only thing that
ends the old image. ``close_all`` bounds its turn drain and its provider shutdown,
but it cancels the cleanup task and every owned background task and then awaits
them with no deadline of its own: the hard cap is its caller's. A task that keeps
running after its cancel (a cancel handler blocked on a stalled mount) holds that
await with no end, with admission already shut and the old image still serving.
``asyncio.wait_for`` is no cap against it: at its deadline it cancels the close and
then waits for the close to unwind, which is the same wait.

The sub-agent runs are stopped after the close, with the same bound and cut: see
:func:`stop_subagents_for_restart`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable

from kiro_crew import gateway_shutdown_budget

logger = logging.getLogger(__name__)


async def close_sessions_for_restart(
    closing: Awaitable[object], timeout: float | None = None
) -> None:
    """Await *closing* (a ``close_all()`` call) for at most *timeout* s; never raise an error.

    *timeout* defaults to ``gateway_shutdown_budget.RESTART_SESSION_CLOSE_SECS``,
    read at call time. The close runs in its own task and only that task is
    waited on, so a step inside it that swallows cancellation cannot extend the
    wait. At the deadline the task is cancelled and left, a warning names the
    step, and the caller goes on to the exec or exit that ends what is left; the
    next start's orphan sweep reaps the children a cut close did not stop. A
    failed close is logged the same way. A cancellation of the caller cancels the
    close too and propagates.
    """
    if timeout is None:
        timeout = gateway_shutdown_budget.RESTART_SESSION_CLOSE_SECS
    await _await_for_restart(closing, timeout, "closing sessions", "sessions closed")


async def stop_subagents_for_restart(stopping: Awaitable[object]) -> None:
    """Await *stopping* (a ``SubagentManager.cancel_all()`` call) as the close is awaited.

    ``close_all()`` does not end a sub-agent run on its parent's shared runtime: the
    run holds a tenancy on that process, so the kill is refused, and the run would
    keep calling tools until the exec or exit. A restart ends such runs with
    ``cancel_all()``, as the gateway's shutdown does: each cancelled run's last
    tenancy release ends the runtime, and a run under an open chat is left for the
    next start, which resumes it. Bounded by
    ``gateway_shutdown_budget.GRACEFUL_SHUTDOWN_SECS``, read at call time, with the
    cut, the warnings and the info line of :func:`close_sessions_for_restart`.
    """
    await _await_for_restart(
        stopping,
        gateway_shutdown_budget.GRACEFUL_SHUTDOWN_SECS,
        "stopping sub-agent runs",
        "sub-agent runs stopped",
    )


async def _await_for_restart(work: Awaitable[object], timeout: float, step: str, done: str) -> None:
    loop = asyncio.get_running_loop()
    started = loop.time()
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({task}, timeout=timeout)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not task.done():
        task.cancel()
        logger.warning("Restart: %s did not finish in %.1fs; restarting anyway", step, timeout)
    elif task.cancelled():
        logger.warning("Restart: %s was cancelled; restarting anyway", step)
    elif task.exception() is not None:
        logger.warning("Restart: %s failed; restarting anyway", step, exc_info=task.exception())
    else:
        logger.info("Restart: %s in %.1fs", done, loop.time() - started)
