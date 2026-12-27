"""Stops that must run when this process ends without its cleanup hooks.

The in-app restart (the dashboard's ``_restart_gateway``) ends in
``os.execv``. The exec skips every aiohttp cleanup hook but keeps the pid, so a
child process one of those hooks would have stopped still names this process as
its live parent after the exec, and the new image cannot tell it from its own.
A graceful shutdown that runs out of time skips or cuts those hooks too, and its
``os._exit`` leaves such a child running under PID 1.

An owner that supervises such a child registers its teardown here, next to the
cleanup hook that stops it on a normal shutdown, and unregisters it from that
hook once the hook's own stop has returned. Both restart paths call
:func:`run_pre_exec_stops` once, after the sessions close and the MCP broker
stops, and before the exec; the gateway's exit path calls it once before its
``os._exit``. They name no owner, so a new owner needs no edit to any of them.
A stop still registered when the hook did run is called again, so each stop must
be safe to repeat.

Cleanup hooks whose resources do not outlive the exec (in-memory state, files,
sockets the exec closes) do not register: the exec already ends them. The one
exception is in-memory state that must reach disk first, such as the skill-usage
ledger's debounced hits and the app token refusal counts: its owner registers the
write, and the restart drains the SEL queue after the stops.

Registration and the run happen on the gateway's event loop; nothing here is
thread-safe, and nothing needs to be.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

#: Ceiling on the whole pre-exec step. One instance forwarder's stop is a
#: SIGTERM with a 5 s wait and then a SIGKILL, so this covers one wedged child
#: plus the rest. The stops run concurrently, so this is also each stop's limit;
#: a stop that runs past it is abandoned and the exec goes on.
PRE_EXEC_STOP_TIMEOUT_SECS = 10.0

#: Ceiling on each log drain, the wait for a worker included: the session log's runs
#: up to about 7 s (its 5 s bound plus two 1 s floors), so this adds a margin.
QUEUED_WRITE_DRAIN_DEADLINE_SECS = 8.0

PreExecStop = Callable[[], Awaitable[object]]

_stops: dict[str, PreExecStop] = {}


def register_pre_exec_stop(name: str, stop: PreExecStop) -> Callable[[], None]:
    """Run *stop* before every in-place restart exec, until unregistered.

    *name* identifies the owner in logs; registering a name again replaces its
    stop. Returns the unregister callable. It removes this exact stop only, so
    an older owner's cleanup cannot drop a newer owner's registration under the
    same name.
    """
    _stops[name] = stop

    def _unregister() -> None:
        if _stops.get(name) is stop:
            del _stops[name]

    return _unregister


#: Blocking stops for the second signal's force exit, which runs no stop above.
_force_exit_stops: dict[str, Callable[[], object]] = {}


def register_force_exit_stop(name: str, stop: Callable[[], object]) -> Callable[[], None]:
    """Run blocking *stop* in the second signal's force exit, until unregistered.

    That exit runs on a thread of its own while the loop may be stuck, so *stop* must be
    bounded, safe to run off the loop and safe to repeat. *name* and the returned
    unregister callable work as in :func:`register_pre_exec_stop`.
    """
    _force_exit_stops[name] = stop

    def _unregister() -> None:
        if _force_exit_stops.get(name) is stop:
            del _force_exit_stops[name]

    return _unregister


def run_force_exit_stops() -> None:
    """Run every force-exit stop in turn; never raises."""
    for name, stop in list(_force_exit_stops.items()):
        try:
            stop()
        except Exception:  # noqa: BLE001 - the exit must still run
            logger.debug("%s stop before the force exit failed", name, exc_info=True)


#: What a run's log lines call the step it comes before, and what then goes on
#: anyway: the in-place restart, or the gateway's hard exit.
_OCCASIONS = {"restart": "restarting", "exit": "exiting"}


async def _run_one(name: str, stop: PreExecStop, timeout: float, occasion: str) -> None:
    """Await one stop under *timeout*; never raise.

    *stop* is called inside the guard, so a synchronous raise is contained too.
    """
    started = time.monotonic()
    try:
        await asyncio.wait_for(stop(), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning(
            "%s stop before %s did not finish in %.0fs; %s anyway",
            name,
            occasion,
            timeout,
            _OCCASIONS[occasion],
        )
    except Exception:
        logger.warning("%s stop before %s failed", name, occasion, exc_info=True)
    else:
        logger.debug(
            "%s stop before %s finished in %.1fs", name, occasion, time.monotonic() - started
        )


async def run_pre_exec_stops(timeout: float | None = None, *, occasion: str = "restart") -> None:
    """Run every registered stop concurrently under one *timeout*; never raise.

    *timeout* defaults to :data:`PRE_EXEC_STOP_TIMEOUT_SECS`, read at call time.
    Called past the point of no return, with the sessions closed: a stop that
    fails or overruns is logged and the exec or exit still runs. *occasion*
    (``"restart"`` or ``"exit"``) names that step in the log. Each run logs
    the owners it runs, sorted, even when there are none, so an owner that never
    registered shows by its absence. With nothing registered it returns at once.
    """
    if timeout is None:
        timeout = PRE_EXEC_STOP_TIMEOUT_SECS
    stops = list(_stops.items())
    logger.info(
        "pre-exec stops before %s: running %d: %s",
        occasion,
        len(stops),
        ", ".join(sorted(name for name, _ in stops)),
    )
    if stops:
        await asyncio.gather(*(_run_one(name, stop, timeout, occasion) for name, stop in stops))


async def _bounded_drain(drain: Callable[[], object]) -> object:
    """Run *drain* on the teardown pool under :data:`QUEUED_WRITE_DRAIN_DEADLINE_SECS`.

    Not ``asyncio.to_thread``: the default pool is shared by every ``to_thread`` in
    the process, and saturated it never resumes the await. Answers False at the
    deadline, since the drain did not fully finish.
    """
    # Imported here to keep this module's own import light; the gateway has it loaded.
    from kiro_crew.executors import subprocess_executor

    try:
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(subprocess_executor(), drain),
            timeout=QUEUED_WRITE_DRAIN_DEADLINE_SECS,
        )
    except asyncio.TimeoutError:
        return False


async def drain_queued_writes(*, occasion: str = "restart") -> None:
    """Drain the writes still queued in memory before an exec or a hard exit; never raise.

    Neither an exec nor ``os._exit`` runs ``atexit``, where these queues otherwise
    drain: the session's log, whose buffer holds the last thing each session did;
    queued trace spans; the member event log, whose tail is the newest
    transitions; and the record of the app's own Slack posts. The log drains run
    on the teardown pool, the Slack post record's on the loop, and every drain has its
    own deadline, so neither a wedged disk nor a saturated default pool can hold the
    exec or exit, and repeating it is a no-op. Called after any pre-exec stops its
    caller runs, since a stop can still write, and before the SEL and ``gateway.log``
    tails, which each caller drains itself, the ``gateway.log`` tail last.
    *occasion* is as in :func:`run_pre_exec_stops`. Before a restart it first lets a
    Connection's sign-in renewal reach its vault write and admits no other until
    :func:`restart_called_off`; the exit path waits for that itself, inside its shutdown
    budget.
    """
    # Imported here, not at module scope: the gateway's boot imports this module,
    # and AUTOSDE's no-new-work-on-gateway-boot-path rule asks for an optional
    # subsystem's import to be gated.
    if occasion == "restart":
        try:
            from kiro_crew.connections.renewal_tasks import drain_renewals

            await drain_renewals(by="restart")
        except Exception:  # noqa: BLE001 - the exec or exit must still run
            logger.debug("the sign-in renewal drain failed before restart", exc_info=True)
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        if not await _bounded_drain(crew_log_emit.drain_for_shutdown):
            logger.warning("the session's log did not fully drain before %s", occasion)
    except Exception:  # noqa: BLE001 - the exec or exit must still run
        logger.debug("the session's log drain failed during shutdown", exc_info=True)
    # A no-op when tracing was never on.
    from kiro_crew.tracing import provider as tracing_provider

    await tracing_provider.flush_for_exit()
    try:
        from kiro_crew import eventlog_hooks

        if not await _bounded_drain(eventlog_hooks.drain_for_shutdown):
            logger.warning("the member event log did not fully drain before %s", occasion)
    except Exception:  # noqa: BLE001 - the exec or exit must still run
        logger.debug("the member event log drain failed during shutdown", exc_info=True)
    try:
        from kiro_crew.slack import sent_log

        # On the loop, not the teardown pool: a pool its stops filled would queue
        # this wait behind them, past the post record's own bound.
        await sent_log.drain_for_shutdown_async()
    except Exception:  # noqa: BLE001 - the exec or exit must still run
        logger.debug("the Slack post record drain failed during shutdown", exc_info=True)


def restart_called_off() -> None:
    """Undo what :func:`drain_queued_writes` closed for a restart that did not happen.

    Looked up, not imported: with the module never loaded there is nothing to reopen.
    """
    renewals = sys.modules.get("kiro_crew.connections.renewal_tasks")
    if renewals is not None:
        renewals.reopen_renewals()


def drain_queued_writes_blocking() -> None:
    """:func:`drain_queued_writes` for a thread that cannot await; never raises.

    The second-signal force exit drains on a thread of its own, where the loop may be
    stuck: the same queues in the same order, each bounded inside its own
    module, so a wedged disk delays the exit and never holds it. It reads none of the
    registered stops, so running off the loop is safe.
    """
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        if not crew_log_emit.drain_for_shutdown():
            logger.warning("the session's log did not fully drain before exiting")
    except Exception:  # noqa: BLE001 - the exit must still run
        logger.debug("the session's log drain failed during shutdown", exc_info=True)
    try:
        from kiro_crew.tracing import provider as tracing_provider

        tracing_provider.flush_for_exit_blocking()
    except Exception:  # noqa: BLE001 - the exit must still run
        logger.debug("the trace span flush failed during shutdown", exc_info=True)
    try:
        from kiro_crew import eventlog_hooks

        if not eventlog_hooks.drain_for_shutdown():
            logger.warning("the member event log did not fully drain before exiting")
    except Exception:  # noqa: BLE001 - the exit must still run
        logger.debug("the member event log drain failed during shutdown", exc_info=True)
    try:
        from kiro_crew.slack import sent_log

        sent_log.drain_for_shutdown()
    except Exception:  # noqa: BLE001 - the exit must still run
        logger.debug("the Slack post record drain failed during shutdown", exc_info=True)
