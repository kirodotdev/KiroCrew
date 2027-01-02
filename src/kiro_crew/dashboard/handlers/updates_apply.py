"""Arming an update and restarting the gateway.

``POST /api/update`` (it ARMS the update for the next start and installs nothing),
its cancel and simulate routes, the restart ``POST /api/restart`` ends in, and
``GET /api/restart``'s read of what a restart would cut. The apply itself runs at the
next start (:mod:`kiro_crew.update_boot_apply`).

Served through :mod:`kiro_crew.dashboard.handlers.updates`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew import (
    platform_compat,
    restart_pending,
    shutdown_event,
    update_boot_apply,
    update_next_start,
    update_ownership,
    work_holders,
)
from kiro_crew.cron import stop_cron_before_restart
from kiro_crew.dashboard import (
    background_stop_notices,
    interrupted_job_turns,
    kept_session_yeses,
    kept_wake_marks,
    pending_restart,
    restart_resume,
    tab_restore,
)
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.updates_check import _do_update_check
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.gateway_restart import resolve_restart_launcher
from kiro_crew.platform_compat import (
    exit_after_failed_restart_exec,
    reexec_launcher,
    reexec_python_module,
)
from kiro_crew.pre_exec_stops import (
    drain_queued_writes,
    restart_called_off,
    run_pre_exec_stops,
)
from kiro_crew.restart_admission import REASON_PAUSE_HELD, with_cron_claims
from kiro_crew.restart_session_close import close_sessions_for_restart, stop_subagents_for_restart
from kiro_crew.safety_override import flush_breadcrumb_writes
from kiro_crew.security import (  # noqa: F401 - pinned by test_updates_handlers_facade.py
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.sel import flush_audit_queue_before_hard_exit

logger = logging.getLogger("kiro_crew.dashboard.handlers.updates")


#: ``POST /api/update`` bodies: arm the update for the next start, or disarm it.
WHEN_NEXT_START = "next-start"
WHEN_CANCEL = "cancel"

#: How long ``_resolve_restart_target`` waits, in all, for its worker-thread
#: checks (the launcher, the respawn resolver and the exec-target stat) before
#: it refuses the restart. Each is a few path lookups; past this the path sits on
#: a stalled mount and the restart would otherwise wait on it with no end.
_RESTART_TARGET_TIMEOUT_SECS = 10.0


def _restore_pending_refusal() -> tuple[str, str] | None:
    """``(code, sentence)`` while a restore waits on a manual restart, else ``None``.

    A restore cleared the live-target pointer while this process still runs a
    worktree's interpreter, and every in-place restart execs this process's own image,
    so it would start the worktree again. Read off the loaded module only: a gateway
    that never restored has not imported it.
    """
    cutover = sys.modules.get("kiro_crew.gateway_cutover.cutover")
    if cutover is None or not getattr(cutover, "_RESTORE_RESTART_PENDING", False):
        return None
    return (
        "restore_pending",
        "Cannot restart in place: this gateway still runs the worktree a restore "
        "released. Stop it and start the installed build from a terminal outside "
        "any worktree folder",
    )


def _home_policy_refusal() -> tuple[str, str] | None:
    """``(code, sentence)`` while the policy in the data home cannot be read.

    The new image loads that file before it serves and exits when it cannot, with every
    session here closed already. What a readable policy says is for that image to judge: it
    can be newer. Asked only while that file, or no policy, governs this gateway. Blocking.
    """
    from kiro_crew.platform import governance

    # A policy from elsewhere in force: this file is not judged, even where it alone names
    # the server that policy came from. Unreadable, it cannot say so, and refusing would
    # also stop the hosts whose policy does not need it. The new image then decides.
    refusal = governance.home_policy_refusal()
    return ("restart_policy_unusable", refusal) if refusal else None


async def _resolve_restart_target(
    resolver: Callable[[], str] | None = None,
    *,
    probe: bool = False,
    policy_only: bool = False,
) -> tuple[str | None, str | None, tuple[str, str] | None]:
    """Return ``(launcher, exe, refusal)``: what a restart would exec, or why it cannot.

    ``refusal`` is ``(code, sentence)``: a machine-readable code and the
    sentence the progress push and the 409 body carry.

    The refusals a restart makes BEFORE its drain, in one place, so
    ``POST /api/restart`` can answer them before its 200 (every restart
    control then shows them as a failure) and ``_restart_gateway`` still
    re-checks at the moment it commits. A check that outlasts
    ``_RESTART_TARGET_TIMEOUT_SECS`` is one of those refusals. ``probe`` asks
    the same question without acting on the answer (:func:`restart_can_run`):
    a missing interpreter then leaves a deferred restart in place. ``policy_only``
    is for a restart the service manager or the desktop app makes by starting a new
    process: this one execs nothing then, and only the policy file can refuse it.
    """
    restoring = None if policy_only else _restore_pending_refusal()
    if restoring is not None:
        return None, None, restoring
    try:
        async with asyncio.timeout(_RESTART_TARGET_TIMEOUT_SECS):
            # A probe leaves the restart button, whose press then shows this sentence.
            unusable = None if probe else await asyncio.to_thread(_home_policy_refusal)
            if unusable is not None or policy_only:
                return None, None, unusable
            # Resolve off-loop. An explicit broken launcher must not fall back to the
            # running bundle's interpreter and import path.
            try:
                launcher = await asyncio.to_thread(resolve_restart_launcher)
            except (ValueError, OSError) as exc:
                # A probe runs on every refused chat start: the restart itself logs it.
                (logger.debug if probe else logger.warning)("Gateway launcher unavailable: %s", exc)
                return (
                    None,
                    None,
                    ("restart_launcher_invalid", "Cannot restart: invalid gateway launcher path"),
                )
            if launcher is not None:
                return launcher, None, None
            # Applying callers load this resolver before the install can replace
            # their import tree. A plain restart has no apply, so load it here.
            if resolver is None:
                from kiro_crew.platform.wheel_engine import respawn_executable

                resolver = respawn_executable
            exe = await asyncio.to_thread(resolver)
            # ONE hop for both syscalls, the contract this helper's docstring
            # states: the pathname can be a stalled mount, and this function is
            # on the event loop -- the await above proves it -- so a bare stat
            # here would hold every session while the restart decides.
            if not await asyncio.to_thread(platform_compat.execv_target_available, exe):
                # The interpreter this process ran under is gone, which is what an
                # apply that prunes the previous versioned tree leaves behind.
                # REFUSE HERE, while this process is still serving: the drain is the
                # point of no return, and main reached its exec only after
                # ``close_all()``, where the failure left the gateway alive with
                # admission shut and nothing able to reopen it. Refusing before the
                # drain keeps every session answerable and leaves the operator a
                # repair-then-relaunch they can actually perform. The pruned tree
                # took the bundle too, so a deferred restart into an applied update
                # does not hold back the watchdog's restart notice.
                if not probe:
                    update_ownership.clear_restart_deferral()
                return (
                    None,
                    exe,
                    (
                        "restart_interpreter_missing",
                        "Cannot restart: invalid Python executable path",
                    ),
                )
            return None, exe, None
    except TimeoutError:
        # shortcut: the worker thread is abandoned, not stopped, and holds an
        # executor slot until its syscall returns; give these checks their own
        # executor if repeated restarts on a stalled mount ever exhaust the pool.
        logger.warning(
            "Restart target not resolved within %gs; refusing the restart",
            _RESTART_TARGET_TIMEOUT_SECS,
        )
        return (
            None,
            None,
            (
                "restart_target_timeout",
                "Cannot restart: finding the gateway launcher or Python executable took "
                f"longer than {_RESTART_TARGET_TIMEOUT_SECS:g} seconds; a disk or network "
                "mount may be stalled",
            ),
        )


async def restart_can_run() -> bool:
    """Whether ``POST /api/restart`` would find something to exec right now.

    The same resolution the restart makes before its drain, asked without
    restarting: an edition launcher, or an interpreter still on disk. The chat
    card for a removed install offers its restart button only when this holds
    (:mod:`kiro_crew.acp.install_removed`).
    """
    _launcher, _exe, refusal = await _resolve_restart_target(probe=True)
    return refusal is None


@update_ownership.owning(update_ownership.Step.RESTART)
async def _restart_gateway(
    state: DashboardState,
    *,
    resolver: Callable[[], str] | None = None,
    force: bool = False,
    admission_held: bool = False,
    overnight: bool = False,
) -> bool:
    """Save state, close sessions, and exec the selected gateway entry point once.

    Takes the same pause, drain and fence the gateway's own scheduler takes
    (``restart_admission.admit_restart``) before it touches a session, and
    refuses while work is in flight: a refused restart returns ``False`` with
    admission reopened and the reason on the update progress stream and in
    ``state._gateway_restart_refusal``, which only a restart writes. ``force``
    skips only that judgement, for a restart the person confirmed explicitly.
    ``admission_held`` says the caller already took that admission (a committed
    ``restart --when-idle`` answer): it is not asked for again, and it is
    reopened like a taken one when the restart stops before it commits.
    ``overnight`` is the overnight update's restart, which keeps the session yeses
    (``kept_session_yeses.keeps_yeses``), as a restart card's press does.

    Restart is a process-wide transition.  Two callers must never both drain
    sessions and race separate successors for the same listener/lock, so the
    claim is made synchronously before the first await.  A successful exec does
    not return; a refused or test-double exec releases the claim.  An exec the
    kernel refuses does not: by then the sessions are closed, so it exits the
    process rather than release a claim nothing can use.

    Owns a missing bundle while it runs (``update_ownership``): after an apply,
    or after an installer run from a terminal, the stale-asset watchdog must not
    post its restart notice for a gap this restart is about to close.
    """
    if state._gateway_restart_in_progress:
        logger.info("Gateway restart already in progress; coalescing duplicate request")
        if admission_held:
            # The restart under way did not take this admission, and nothing
            # else will reopen it.
            await _release_admission(state)
        return False
    state._gateway_restart_in_progress = True
    claim = object()
    restart_pending.hold(claim)
    admitted = admission_held
    committed = False
    held_app_updates: Any = None
    state._gateway_restart_refusal = None

    def refuse(detail: str) -> bool:
        state._gateway_restart_refusal = detail
        state.push_update_progress("error", detail)
        return False

    try:
        # Read with no await since the claim and hold above, which the lease grant and
        # the cutover read: the callers that skip the route's own check meet it here.
        overlap = restart_pending.refusal()
        if overlap is not None:
            logger.info("Gateway restart refused: %s", overlap[0])
            return refuse(overlap[1])
        state.push_update_progress("restarting", "Restarting server…")
        launcher, exe, refusal = await _resolve_restart_target(resolver)
        if refusal is not None:
            return refuse(refusal[1])
        # Unwired only where no orchestrator runs (a bare dashboard state), which
        # has no channel work to cut.
        admit = getattr(state, "_restart_admission", None)
        if callable(admit) and not admission_held:
            admission = admit(force=force)
            if inspect.isawaitable(admission):
                admission = await admission
            # Only a wired gate answering ``admitted is False`` refuses: a state
            # stand-in's auto-attribute is not an answer.
            if getattr(admission, "admitted", None) is False:
                logger.info("Gateway restart refused: %s", admission.reason)
                return refuse(admission.detail())
            admitted = getattr(admission, "admitted", None) is True
        # The exec below skips the gateway shutdown's app-update drain. An
        # unattended app update between stopping its app and putting it back
        # gets the same wait shutdown gives it, and the loop starts no other.
        # One still applying at the deadline refuses the restart: the exec would
        # end its copy with the old ``installed.json`` already moved aside.
        # Only a loaded loop can be applying, hence ``sys.modules``.
        app_updates = sys.modules.get("kiro_crew.apps.auto_update")
        if app_updates is not None:
            from kiro_crew.gateway_shutdown_budget import UPDATE_INSTALLER_STOP_SECS

            # Held from here until the exec, or the release below if it returns.
            held_app_updates = app_updates
            if not await app_updates.settle_for_restart(UPDATE_INSTALLER_STOP_SECS):
                logger.info("Gateway restart refused: an app update is still applying")
                return refuse(app_updates.RESTART_REFUSED_DETAIL)
        # circular import: kiro_crew.dashboard.chat imports from
        # kiro_crew.dashboard.handlers (which re-exports the updates facade), so this
        # must stay inline to avoid an import cycle at module load.
        from kiro_crew.dashboard.chat import save_all_slots_to_history
        from kiro_crew.dashboard.chat_persistence import wait_for_unwinding_turns
        from kiro_crew.executors import subprocess_executor

        loop = asyncio.get_running_loop()
        started = loop.time()

        def step(name: str) -> None:
            # Logged as each step starts, so a restart that stalls names its step.
            logger.info("Gateway restart: %s (+%.1fs)", name, loop.time() - started)

        from kiro_crew.dashboard import crash_dump_store, crash_marks

        await crash_marks.mark_planned_exit()  # before any record (``_shutdown``)
        # A chat built after the records and the save below would miss them.
        await tab_restore.stop(state)
        # The exec skips the gateway's _shutdown, which records these: done here, before
        # the save, which keeps the notice rows it writes.
        step("recording background jobs")
        await interrupted_job_turns.record_stop(state, restart=True)
        step("saving chat history")
        try:
            # Offload the synchronous per-slot save (per-session lock + disk I/O)
            # to the bounded subprocess_executor with a deadline: on the event loop
            # a contended session raises HistoryLockTimeout and a wedged disk would
            # block the restart, so a slot's final save must run off-loop and be
            # time-bounded rather than stall (or silently drop) here.
            await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(), save_all_slots_to_history, state
                ),
                timeout=5.0,
            )
        except asyncio.TimeoutError:
            # An abandoned save must not read like a finished one.
            logger.warning(
                "History save before restart did not finish within 5.0s; restarting without it"
            )
        except Exception:
            logger.debug("History save before restart failed", exc_info=True)
        # Past the last refusal: the restart commits here, so a deferred restart
        # into an applied update is over. Not at entry: a restart that coalesces
        # or finds a broken launcher above leaves the deferral it found in place.
        update_ownership.restart_committed()
        # The exec skips the gateway's _shutdown, where the cron service stops:
        # stop it here, before close_all() as _shutdown orders it, so a run in
        # flight is filed cancelled, its marker cleared and its owner told.
        await stop_cron_before_restart(getattr(state, "crons", None))
        committed = True
        update_ownership.restart_closing_sessions()
        # A planned restart: record the chats with a running turn that close_all()
        # is about to cut, so the next start tries to resume them, and wait for
        # Owner approval records still being written.
        # Imported at module load, before an apply can remove this tree; that
        # also preloads it for the gateway's update restart.
        step("recording running chats")
        await restart_resume.record_running_slots(state)
        await background_stop_notices.threads_told(state)
        # Bounded, and the bound holds against a task that outlives its cancel:
        # close_all shuts turn admission first, and only the exec below ends
        # this image.
        # Copied while the sessions are still open; written as one of the last steps.
        # Kept only by the overnight update and a restart card's press.
        yeses = kept_session_yeses.capture(state, overnight=overnight)
        step("closing sessions")
        await close_sessions_for_restart(state.sessions.close_all())
        # close_all() cut every turn that was mid-reply, and each one saves the text
        # its user watched stream as it unwinds, after the save above. The exec
        # below would beat that save.
        step("waiting for cut turns")
        await wait_for_unwinding_turns(state)
        # This exec path bypasses the ordinary shutdown tail. Drain worker-report
        # persistence after cut turns have finished recording their final reports.
        from kiro_crew.dashboard.mate_thread_wakes import drain_pending_writes

        step("draining pending worker reports")
        await drain_pending_writes(state)
        # close_all() leaves a sub-agent run on its parent's shared runtime running:
        # its tenancy refuses the kill. Stopped the way the gateway's shutdown stops
        # it, so it calls no tool past this point unless the stop does not finish;
        # one under an open chat is left for the next start to resume.
        subagents = getattr(state, "subagents", None)
        if subagents is not None:
            step("stopping sub-agent runs")
            await stop_subagents_for_restart(subagents.cancel_all())
        # The broker this gateway spawned dies with it, the same as on a clean
        # shutdown; an adopted daemon belongs to its own owner and is left alone,
        # as ``GatewayManager.shutdown`` already does. The exec below does not run
        # that shutdown, and the successor can only replace a survivor whose owner
        # pid is its own (an exec that kept the pid) or gone. Through a launcher
        # that runs the new gateway as a child, this pid lives on as its
        # supervisor: the daemon's owner-liveness check keeps passing, and the
        # successor refuses a broker "owned by another live gateway" for its whole
        # lifetime. Sessions are closed and sub-agent runs stopped, so nothing is
        # mid-call unless one of those two did not finish. The stop is
        # bounded: the daemon's own drain budget on SIGTERM, then a SIGKILL and a
        # reap of its pooled backends if the drain does not finish.
        # Wired by the orchestrator after dashboard init; absent means no broker.
        stop_broker = getattr(state, "_mcp_gateway_stop", None)
        if stop_broker is not None:
            step("stopping the MCP broker")
            try:
                await stop_broker()
            except Exception:
                # Past the point of no return: a broker that will not stop must
                # not strand a gateway whose sessions are already closed.
                logger.debug("MCP broker stop before restart failed", exc_info=True)
        # The exec skips the cleanup hooks that stop supervised children too, and
        # a child whose parent pid survives the exec is never reclaimed. Each
        # such owner registers its stop with the pre-exec seam.
        step("running pre-exec stops")
        await run_pre_exec_stops()
        # The exec runs no atexit handler either, so the writes still queued in
        # memory (the session's log, trace spans, the member event log) would die
        # with this image: drained here, after the stops, which can still write,
        # by the helper the exit path drains them with before its os._exit.
        step("draining queued writes")
        await drain_queued_writes()
        sys.stdout.flush()
        sys.stderr.flush()
        # The safety-override record publishes on a worker thread (its callers sit
        # on the event loop), and os.execv replaces this process image without
        # draining that worker -- so a grant activated moments before a restart
        # would lose the very notice this restart is what makes necessary (found
        # in review). Offloaded so a stalled write cannot block the loop, and
        # bounded, so a restart is never held up by it.
        step("flushing safety-override records")
        try:
            await asyncio.to_thread(flush_breadcrumb_writes, 2.0)
        except Exception:
            logger.debug("Breadcrumb flush before restart failed", exc_info=True)
        await asyncio.sleep(0.5)
        # The audit events still queued die with the image too. Last but for the
        # gateway.log tail, which carries the line a failed audit write logs.
        step("draining the audit queue")
        await flush_audit_queue_before_hard_exit()
        step("exec")
        # Same point of no return as the orchestrator path: the refusal above
        # removed the reachable failures, but only the kernel can refuse the
        # image itself, and the sessions closed above do not come back. Exit on
        # that rather than fall through to ``return True``, which reports a
        # restart that did not happen from a process that cannot serve.
        # The gateway.log lines still queued, this restart's own steps among them,
        # would die with the image too. Written without stopping the log listener,
        # which a failed exec's exit below still logs through. Looked up, not
        # imported: the update may have removed the install tree this image
        # imports from, and only the CLI starts that listener.
        cli_logging = sys.modules.get("kiro_crew.cli_logging")
        if cli_logging is not None:
            await cli_logging.flush_log_queue_before_exec()
        # The exec skips the orderly exit that marks the crash dump clean, so it
        # is marked here, with only one bounded write left before the exec.
        await crash_dump_store.mark_clean_exit()
        # The loop's last turn: a crash anywhere earlier writes neither, and drops the yeses.
        await kept_session_yeses.save_with_wake_marks(state, yeses)
        # A stop that came during this restart wins: the shutdown it started runs on this
        # loop and ends the process. A new image would know nothing of the stop, and the
        # desktop app that asked for it has quit.
        if shutdown_event.is_set() or getattr(state, "_shutdown_accepted", False) is True:
            logger.info("Gateway restart: a stop was asked for meanwhile; not starting again")
            return False
        try:
            if launcher is not None:
                reexec_launcher(launcher, sys.argv[1:])
            else:
                reexec_python_module("kiro_crew", sys.argv[1:], executable=exe)
        except OSError:
            # The loop runs again until this process exits, so the marks may change,
            # and no next boot is this restart's to hand the yeses and notes to.
            await kept_wake_marks.withdraw()
            await kept_session_yeses.withdraw()
            await crash_dump_store.unmark_clean_exit()
            await exit_after_failed_restart_exec(launcher or exe)
        return True
    except Exception:
        state._gateway_restart_refusal = "Restart failed — check logs"
        raise
    finally:
        if admitted and not committed:
            # Refused or cancelled before the point of no return: the gateway
            # keeps serving, so the pause the admission took must not outlive it.
            await _release_admission(state)
        if committed:
            # Still here past the drain above: no exec ended this image.
            restart_called_off()
        state._gateway_restart_in_progress = False
        restart_pending.release(claim)
        pending_restart.restart_ended(state)
        if held_app_updates is not None:
            held_app_updates.release_restart_hold()


async def _release_admission(state: DashboardState) -> None:
    """Reopen the turn admission a restart held, for a restart that stopped short; never raises."""
    release = getattr(state, "_restart_release", None)
    if callable(release):
        try:
            await release()
        except Exception:
            logger.warning("Could not reopen turn admission after a stopped restart", exc_info=True)


#: How often a client that was told "deferred" asks again.
_DEFERRED_RETRY_SECS = 30


async def _read_force_flag(request: web.Request, *, default: bool) -> bool | web.Response:
    """The request's ``{"force": <bool>}`` confirmation, or a 400 for any other body.

    Absent body and ``{}`` mean *default*. Only a JSON boolean counts: a string or
    a number is a malformed confirmation, not consent to interrupt running work.
    """
    if getattr(request, "can_read_body", False) is not True:
        return default
    try:
        body = await request.json()
    except ValueError:
        body = None
    if (
        not isinstance(body, dict)
        or set(body) - {"force"}
        or not isinstance(body.get("force", default), bool)
    ):
        return web.json_response(
            {"error": "invalid request body", "code": "invalid_body"}, status=400
        )
    return body.get("force", default) is True


def _quiescence_of(state: DashboardState, *, quiet_window_secs: float) -> Any:
    """The shared quiescence census, or ``None`` where no orchestrator answers."""
    probe = getattr(state, "_quiescence_probe", None)
    if not callable(probe):
        return None
    try:
        return probe(quiet_window_secs=quiet_window_secs)
    except Exception:
        # A census that cannot be read must not look like an idle gateway.
        logger.warning("Quiescence probe failed", exc_info=True)
        return None


def _cron_claims_now(state: DashboardState) -> tuple[Any, ...]:
    """Claimed cron runs and background jobs the census cannot see, one holder each
    (``restart_admission.gate_uncounted_work``).

    None where no orchestrator is wired; a read that fails is one unreadable holder.
    """
    read = getattr(state, "_restart_cron_claims", None)
    if not callable(read):
        return ()
    try:
        return tuple(read())
    except Exception:
        logger.warning("Cron claim count failed", exc_info=True)
        return (work_holders.Holder(work_holders.UNREADABLE, "cron"),)


def _restart_census(state: DashboardState, *, quiet_window_secs: float) -> Any:
    """:func:`_quiescence_of` for a restart gate, with the work the census leaves out.

    A claimed run that is not a running script (one waiting out its jitter
    included) is in no census count, and the restart's cron stop cancels it
    with nothing to rerun it. A chat's background job is in none either, and ends
    with its engine.
    """
    census = _quiescence_of(state, quiet_window_secs=quiet_window_secs)
    if census is None:
        return None
    return with_cron_claims(census, _cron_claims_now(state))


async def _read_update_request(
    request: web.Request,
) -> tuple[str, str, float | None] | web.Response:
    """The request's ``(when, version, armed_at)``, or a 400 for any other body.

    ``when`` is ``"next-start"`` or ``"cancel"``: no body, ``{}`` and a body without
    ``when`` all mean ``next-start``. ``version`` is the release a desktop app
    names when it arms an update this gateway cannot see (``""`` when absent). A
    legacy ``force`` key is accepted and ignored: nothing the update does depends
    on it. ``armed_at`` is the stamp a cancel names so it disarms only that record
    (``None`` when absent: an unconditional cancel).
    """
    if getattr(request, "can_read_body", False) is not True:
        return WHEN_NEXT_START, "", None
    try:
        body = await request.json()
    except ValueError:
        body = None
    invalid = web.json_response(
        {"error": "invalid request body", "code": "invalid_body"}, status=400
    )
    if not isinstance(body, dict):
        return invalid
    when = body.get("when", WHEN_NEXT_START)
    if when not in (WHEN_NEXT_START, WHEN_CANCEL):
        return invalid
    version = body.get("version", "")
    if not isinstance(version, str) or len(version) > 64:
        return invalid
    armed_at = body.get("armed_at")
    if armed_at is not None and (
        isinstance(armed_at, bool) or not isinstance(armed_at, (int, float))
    ):
        return invalid
    return str(when), version.strip(), None if armed_at is None else float(armed_at)


def _update_record_busy() -> web.Response:
    """A cancel found the armed-update record unreadable past the read retry; the client retries.

    Call this inside the ``except`` block, where ``exc_info`` still sees it.
    """
    logger.warning("update: the armed-update record stayed unreadable", exc_info=True)
    return web.json_response(
        {
            "error": "The update record is busy. Try again.",
            "code": "update_record_busy",
        },
        status=503,
    )


async def api_update_apply(request: web.Request) -> web.Response:
    """POST /api/update: ARM the update for the next start; install nothing now.

    ``{"when": "next-start"}`` (also the default) records the update the person
    asked for and answers ``202 {"armed": true, "version": ...}``. The apply runs
    at the next start, before the gateway serves or restores a session
    (:mod:`kiro_crew.update_boot_apply`); this never runs ``apply_command``, an
    installer or a git update, and never restarts the gateway, whatever is
    running. ``{"when": "cancel"}`` disarms it. A legacy ``force`` is ignored.
    """
    owner_denied = await require_owner_dashboard_request(request, "update.apply")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]

    if shutdown_event.is_set():
        return web.json_response(
            {"error": "The gateway is shutting down", "code": "shutting_down"}, status=503
        )
    parsed = await _read_update_request(request)
    if isinstance(parsed, web.Response):
        return parsed
    when, named_version, named_armed_at = parsed
    if when == WHEN_CANCEL:
        try:
            removed = await asyncio.to_thread(update_next_start.disarm, named_armed_at)
        except OSError:
            return _update_record_busy()
        if removed is None:
            # The record was re-armed since the caller read it: not the one it named.
            return web.json_response(
                {
                    "error": "The armed update changed, so nothing was disarmed",
                    "code": "arm_changed",
                },
                status=409,
            )
        state.push_refresh("update_available")
        return web.json_response({"ok": True, "armed": False, "disarmed": removed})

    from kiro_crew.dashboard.handlers.updates_verdict import _update_info
    from kiro_crew.platform import update_provider
    from kiro_crew.platform.update_capability import (
        CHECK_FAILED,
        CHECK_SUCCEEDED,
        MANAGED_BY_ELECTRON,
        MANAGED_BY_GIT,
        derive_capability,
    )

    # A managed venv, wheel or pipx install is approved through the host-local
    # step-up (nonce, loopback, audit), and an arm here would let the boot apply
    # install without any of it. Only a git checkout, a policy-defined provider and
    # the desktop app (whose own updater owns the apply) arm from this route.
    if update_provider.resolve_provider() is None:
        capability = await asyncio.to_thread(derive_capability)
        if capability.managed_by not in (MANAGED_BY_GIT, MANAGED_BY_ELECTRON):
            return web.json_response(
                {
                    "error": "Not a git checkout: update this install with "
                    "`kirocrew update`, then restart the gateway",
                    "code": "not_git_checkout",
                },
                status=409,
            )
        if (
            capability.managed_by == MANAGED_BY_ELECTRON
            and not capability.defers
            and not capability.can_apply
        ):
            # A headless Windows desktop install whose update source is overridden:
            # the host's own `kirocrew update` approves that one, not a dashboard click.
            return web.json_response(
                {
                    "error": "This install's update source is overridden: run "
                    "`kirocrew update` on the host",
                    "code": "host_approval_required",
                },
                status=409,
            )

    # The desktop app owns its own update feed and apply (this gateway often cannot
    # see the release at all), so a gateway it hosts records the version it names.
    if named_version and update_boot_apply.hosted_by_desktop():
        armed = await asyncio.to_thread(update_next_start.arm, named_version, by="desktop")
        state.push_refresh("update_available")
        return web.json_response(
            {"ok": True, "armed": True, "version": armed.armed_version}, status=202
        )

    # An arm names the version the person was offered, so it needs a verdict. Right
    # after the gateway starts there is none yet: run the shared check and wait for
    # it, bounded, rather than record an arm the next start would consume empty.
    if _update_info.get("check_status") != CHECK_SUCCEEDED:
        # The check is the shared shielded task, so a wait that gives up leaves it running.
        arm_check_timeout_secs = 30.0
        try:
            await asyncio.wait_for(_do_update_check(), timeout=arm_check_timeout_secs)
        except asyncio.TimeoutError:
            logger.info(
                "Update check still running after %.0fs; nothing armed", arm_check_timeout_secs
            )
        if _update_info.get("check_status") == CHECK_FAILED:
            return web.json_response(
                {
                    "error": "The update check failed. Try again.",
                    "code": "arm_check_failed",
                },
                status=409,
            )
        if _update_info.get("check_status") != CHECK_SUCCEEDED:
            return web.json_response(
                {
                    "error": "The update check has not finished. Try again in a moment.",
                    "code": "update_check_pending",
                },
                status=409,
            )
    if not _update_info.get("update_available"):
        return web.json_response(
            {"error": "There is no newer version to install", "code": "no_update"}, status=409
        )
    version = str(_update_info.get("latest_version") or "")
    if not version:
        return web.json_response(
            {
                "error": "The update check named no version. Check for updates again.",
                "code": "update_check_pending",
            },
            status=409,
        )
    behind = _update_info.get("commits_behind")
    armed = await asyncio.to_thread(
        lambda: update_next_start.arm(
            version, behind=behind if isinstance(behind, int) else 0, by="dashboard"
        )
    )
    state.push_refresh("update_available")
    return web.json_response(
        {"ok": True, "armed": True, "version": armed.armed_version}, status=202
    )


async def api_update_cancel(request: web.Request) -> web.Response:
    """POST /api/update/cancel — dismiss a stuck/failed update overlay."""
    owner_denied = await require_owner_dashboard_request(request, "update.cancel")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    state.clear_update_progress()
    state.push_update_progress("failed", "Update cancelled by user")
    # Give clients a moment to receive the failed event, then clear
    await asyncio.sleep(0.2)
    state.clear_update_progress()
    return web.json_response({"ok": True})


async def api_update_simulate(request: web.Request) -> web.Response:
    """POST /api/update/simulate — walk through update steps with delays.

    For local testing only. Cycles through each progress step with a
    configurable delay (default 2s per step).
    """
    owner_denied = await require_owner_dashboard_request(request, "update.simulate")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        body = {}
    from kiro_crew.dashboard.handlers._shared import body_not_object_error

    if (not_object := body_not_object_error(body)) is not None:
        return not_object

    # Simulate a pre-flight rejection (e.g. dirty working tree)
    if body.get("reject"):
        msg = body.get(
            "reject_message", "Working tree has uncommitted changes — commit or stash first"
        )
        return web.json_response({"error": msg}, status=409)

    delay = body.get("delay", 2)
    fail_at = body.get("fail_at", "")  # optional: step name to fail at

    async def _sim() -> None:
        steps = [
            ("pulling", "Pulling latest changes…"),
            ("building", "Installing package (pip)…"),
            ("building", "Building frontend (npm)…"),
            ("restarting", "Restarting server…"),
        ]
        for step, detail in steps:
            if fail_at and step == fail_at:
                state.push_update_progress("failed", f"Simulated failure at {step}")
                return
            state.push_update_progress(step, detail)
            await asyncio.sleep(delay)
        # Simulate completion — broadcast "done" so frontend clears the overlay
        state.push_update_progress("done", "Update complete")
        state.clear_update_progress()

    task = asyncio.create_task(_sim())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return web.json_response({"ok": True, "status": "simulating"})


def _busy_census(state: DashboardState) -> Any:
    """The census when a restart now would cut running work, else ``None``."""
    census = _restart_census(state, quiet_window_secs=0.0)
    if census is not None and isinstance(census.busy, int) and census.busy > 0:
        return census
    return None


def _work_in_flight_response(census: Any, *, status: int) -> web.Response:
    """The ``work_in_flight`` answer for a busy census, as a response with *status*."""
    counts = census.payload()
    # Named for this answer only: the owner gate on both routes that send it admits
    # the owner and a Shared Crew teammate, who both list every slot and cron job.
    holders, holders_more = census.named_holders()
    return web.json_response(
        {
            "ok": False,
            "error": (
                "Running work would be interrupted by a restart. "
                "Restart again once it has finished, or confirm to restart anyway."
            ),
            "code": "work_in_flight",
            "turns": counts["turns"],
            "background": counts["background"],
            "queued_messages": counts["queued_messages"],
            "pending_approvals": counts["pending_approvals"],
            "busy": counts["busy"],
            "quiet_remaining_secs": counts["quiet_remaining_secs"],
            "settle_remaining_secs": counts["settle_remaining_secs"],
            "holders": holders,
            "holders_more": holders_more,
            "force_available": True,
        },
        status=status,
    )


async def api_gateway_restart_census(request: web.Request) -> web.Response:
    """GET /api/restart — what a restart now would cut. Restarts nothing.

    For the desktop app's Restart, which stops and respawns the gateway it runs
    instead of calling ``POST /api/restart``, and so cannot ask with
    ``{"force": false}``: an idle answer to that restarts in place. Answers the
    same ``work_in_flight`` body that POST refuses with, as a 200, or
    ``{"ok": true, "busy": 0}``. A policy file the new process could not read is
    answered first, as the 409 that POST gives, so the app stops nothing.
    """
    owner_denied = await require_owner_dashboard_request(request, "update.restart_census.read")
    if owner_denied is not None:
        return owner_denied
    refusal = (await _resolve_restart_target(policy_only=True))[2]
    if refusal is not None:
        code, sentence = refusal
        return web.json_response({"ok": False, "error": sentence, "code": code}, status=409)
    census = _busy_census(request.app["state"])
    if census is None:
        return web.json_response({"ok": True, "busy": 0})
    return _work_in_flight_response(census, status=200)


async def api_gateway_restart(request: web.Request) -> web.Response:
    """POST /api/restart — restart the gateway process without updating anything.

    The missing half of the non-desktop update flow. A wheel install cannot
    replace its own code, so the panel hands the user an installer command to
    run in a terminal; once they have, the gateway is still executing the OLD
    code with no in-app way to pick up the new one. Short of this endpoint the
    only route was killing the process by hand.

    Deliberately NOT part of ``POST /api/update``: that endpoint pulls, rebuilds
    and reinstalls before restarting, and it refuses every layout that is not a
    git checkout. Restart has no such precondition — it is valid on every
    layout, including a desktop bundle's embedded gateway.
    """
    owner_denied = await require_owner_dashboard_request(request, "update.restart")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]

    # The click is a person's own act, so by default it restarts under running
    # work, after the pause, drain and fence. `{"force": false}` asks instead for
    # a refusal while work is in flight, before the 200: after it, a refusal
    # reaches the user only as a progress step.
    force = await _read_force_flag(request, default=True)
    if isinstance(force, web.Response):
        return force
    if not force:
        census = _busy_census(state)
        if census is not None:
            logger.info("Restart refused while work is in flight: %s", census.payload())
            return _work_in_flight_response(census, status=409)

    caller = str(request.get("user") or "unknown")
    return await _start_gateway_restart(state, force=force, refusal_caller=caller)


async def _start_gateway_restart(
    state: DashboardState,
    *,
    force: bool,
    holds_admission: Callable[[], bool] | None = None,
    hand_over_admission: Callable[[], None] | None = None,
    join_running: bool = False,
    refusal_caller: str | None = None,
) -> web.Response:
    """Answer a restart request: refuse it before the 200, or start the one restart task.

    Shared by ``POST /api/restart`` and the restart mode of
    ``POST /api/restart/when-idle``. Answers ``409 {"ok": false, "error", "code"}``
    for a refusal that needs no side effect, ``200 {"ok": true, "status":
    "restarting", "already_in_progress": true}`` while a restart task runs, and
    ``200 {"ok": true, "status": "restarting"}`` once it starts the task, which
    calls :func:`_restart_gateway` after the response has flushed.

    *holds_admission* is read after the last await: ``True`` means the caller
    already holds turn admission closed for this restart (a committed idle
    answer), so the restart takes it over instead of asking again. It is then not
    forced, and the preflight's ``pause_held_elsewhere``, which is that very
    pause, does not refuse it. *hand_over_admission* runs once the task exists,
    and only then: a request this refuses leaves what the caller holds as it was.

    *join_running* answers ``already_in_progress`` BEFORE the preflight while a
    restart runs: its task is live, or another route holds the process-wide
    claim (``_gateway_restart_in_progress``). That restart took the pause the
    preflight would read as held elsewhere, and a caller told 409 there would
    start a second gateway beside one that is about to exec. ``POST /api/restart``
    leaves it off and keeps its own answer order.

    While a worktree removal holds a lease or a cutover is in flight
    (:func:`kiro_crew.restart_pending.refusal`) it answers ``409`` with that code and
    writes a denied security event log row for *refusal_caller*; a caller that records
    its own answers passes ``None``. The task it starts holds
    :mod:`kiro_crew.restart_pending` until it ends.
    """
    # Refuse a restart that cannot run BEFORE the 200, while the client still
    # holds the request: after it, a refusal reaches the user only as a
    # progress step, which a restart control waiting for the reload never
    # reads. ``_restart_gateway`` re-checks when it commits. Before the latch
    # below, so no await separates its check from the task it records.
    _launcher, _exe, refusal = await _resolve_restart_target()
    if refusal is not None:
        code, sentence = refusal
        return web.json_response({"ok": False, "error": sentence, "code": code}, status=409)

    joining = _restart_running(state) if join_running else False
    if joining:
        # After the last await, so no restart can start between this read and the answer.
        return web.json_response({"ok": True, "status": "restarting", "already_in_progress": True})

    # After the last await, with no await from here to the task's hold below: the lease
    # grant and the cutover run on this same loop, so either they see the hold or this
    # check sees their lease or lock.
    overlap = restart_pending.refusal()
    if overlap is None:
        # Read again here, after the target probe's await: a restore that finished
        # meanwhile set it with the cutover lock already released.
        overlap = _restore_pending_refusal()
    if overlap is not None:
        code, sentence = overlap
        if refusal_caller is not None:
            _audit_restart_denied(refusal_caller, code)
        return web.json_response({"ok": False, "error": sentence, "code": code}, status=409)

    held = holds_admission is not None and holds_admission()
    # The admission refusals that need no side effect (the gateway is shutting
    # down, another update step holds turn admission) also answer before the 200.
    # A refusal after the pause, drain or fence still reaches the user only as a
    # progress step. A held admission is the very pause the preflight reads as
    # held elsewhere, so only its other refusals apply then.
    preflight = getattr(state, "_restart_preflight", None)
    if callable(preflight):
        early = preflight()
        refused = getattr(early, "admitted", None) is False
        if refused and not (held and early.reason == REASON_PAUSE_HELD):
            return web.json_response(
                {"ok": False, "error": early.detail(), "code": early.reason}, status=409
            )

    # Coalesce repeat clicks/requests BEFORE the response-flush sleep below.
    # Without this latch, every POST creates a restart task and they all reach
    # session drain together.  _restart_gateway has its own process-wide claim
    # for callers from other routes; this task-level latch also avoids needless
    # duplicate work on this public endpoint.
    existing = state._gateway_restart_task
    if existing is not None and not existing.done():
        return web.json_response({"ok": True, "status": "restarting", "already_in_progress": True})

    # Reply BEFORE restarting. os.execv replaces the process image, so a restart
    # kicked off inline would tear down the connection mid-response and the
    # client could not distinguish "restarting" from "the request failed".
    async def _restart() -> None:
        # Let the response flush before the process image is replaced.
        await asyncio.sleep(0.25)
        try:
            if held:
                await _restart_gateway(state, admission_held=True)
            else:
                await _restart_gateway(state, force=force)
        except Exception:
            logger.exception("Gateway restart failed")
            state.push_update_progress("failed", "Restart failed — check logs")

    task = asyncio.create_task(_restart())
    state._gateway_restart_task = task
    state._background_tasks.add(task)
    restart_pending.hold(task)

    def _restart_done(done: asyncio.Task[None]) -> None:
        restart_pending.release(done)
        state._background_tasks.discard(done)
        if state._gateway_restart_task is done:
            state._gateway_restart_task = None

    task.add_done_callback(_restart_done)
    if held and hand_over_admission is not None:
        hand_over_admission()
    return web.json_response({"ok": True, "status": "restarting"})


def _audit_restart_denied(caller: str, code: str) -> None:
    """One denied ``update.restart`` row; a failed write never changes the answer."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation="update.restart",
            outcome="denied",
            source="dashboard",
            resources=code,
        )
    except Exception:  # noqa: BLE001 - audit must not undo the decision
        logger.debug("SEL audit for update.restart failed", exc_info=True)


def _restart_running(state: DashboardState) -> bool:
    """Whether a restart runs now: this route's task, or any route's process-wide claim."""
    existing = getattr(state, "_gateway_restart_task", None)
    if existing is not None and not existing.done():
        return True
    return getattr(state, "_gateway_restart_in_progress", False) is True
