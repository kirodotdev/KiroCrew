"""The restore of the installed build: the way back from a cutover.

A cutover leaves two pieces of state that keep the gateway booting a worktree: the
live-target pointer (``<config_dir>/live_target.json``) and the service definition --
the ``make-live.conf`` drop-in on a drivable systemd host, or the rewritten
``live-gateway`` launcher on launchd. Undo only returns one level, and only to a
provisioned checkout, so a wheel install is never its target. This module clears
both pieces and restarts the gateway through the same backend a cutover uses. With
no pointer and no drop-in, the base unit's ``ExecStart`` runs the installed
``kirocrew``; on launchd the launcher is written back from the record the first
cutover took (:mod:`installer_launcher`). ``live_target.maybe_reexec`` then returns
without setting ``KIROCREW_PROJECT_DIR``, and the install layout (and with it the
dashboard's channel switch) is the installer's again.

It is a cutover to "no live target", so it takes every guard the cutover takes, read
through :mod:`cutover`: the gateway-process boundary, ``_MAKE_LIVE_LOCK``, the
``_MAKE_LIVE_COMMITTED`` latch, the removal lease and the pod check. The route that
calls it (``POST /api/gateway/live-target/restore``) carries the cutover's
owner-only gate and SEL audit.
"""

from __future__ import annotations

import asyncio
import re

from kiro_crew import restart_pending
from kiro_crew.executors import subprocess_executor
from kiro_crew.gateway_cutover import cutover, host_tools, installer_launcher, leases
from kiro_crew.gateway_cutover import plan as _plan
from kiro_crew.gateway_cutover import service
from kiro_crew.security import redact
from kiro_crew.service import gateway_backends as backends
from kiro_crew.service import live_target

_RESTART_PENDING = {
    "ok": False,
    "code": "restart_pending",
    "error": "a cutover has been scheduled; the gateway is restarting — retry after it comes back",
}

_REMOVAL_BUSY = {
    "ok": False,
    "code": "busy",
    "error": "a worktree removal is in progress — retry once it has completed",
}

#: The way back on a from-source install (``install.sh`` builds ``.venv`` inside the
#: clone), where the installed build is itself a checkout and ``service install`` would
#: only write the same definition again.
_SOURCE_CLONE_WAY_BACK = (
    "If you installed Kiro Crew from that source clone, the clone is your installed "
    "build: go back to it with Make live on the clone in Dev Fleet (or with Undo, "
    "when the checkout Undo names is the clone)."
)

#: ``(pointer, definition, pinned, definition_is_installers, runs_a_checkout)``, read off
#: the event loop.
Snapshot = tuple["str | None", "str | None", bool, bool, bool]


def _missing_installed(program: str) -> dict:
    """The refusal for an installed program a restart would exec that is not there."""
    return {
        "ok": False,
        "code": "restore_installed_missing",
        "error": (
            f"refusing restore-installed: the installed build's {program} cannot be "
            "run (it, or the interpreter its first line names, is missing or not "
            "executable), so the gateway would not come back. Reinstall Kiro Crew, "
            "then run `kirocrew service install` from it (not a worktree)"
        ),
    }


def _unwound(refusal: dict, rolled_back: bool) -> dict:
    """*refusal* after its undo: it says that the old state is back only when it is."""
    ended = (
        "the live target was left as it was"
        if rolled_back
        else "the live target and the service definition could not all be put back"
    )
    return {**refusal, "rolled_back": rolled_back, "error": f"{refusal['error']}; {ended}"}


def _is_executable(program: str) -> bool:
    # A script whose interpreter is gone is executable and still cannot start.
    return installer_launcher.program_runs(program)


#: launchd statuses whose plist runs ``live_program()`` (see ``LaunchdBackend.status``).
_AGENT_EXECS_LAUNCHER = frozenset({"ok", "live_program_missing", "agent_restart_contract_outdated"})


def _boots_a_checkout(definition: str | None, installers: bool, *, is_launchd: bool) -> bool:
    """Whether the service *definition* a cutover staged still boots a checkout.

    On systemd any make-live drop-in does; on launchd a launcher that is not the
    installer's does (*installers* is :func:`installer_launcher.is_installers`).
    """
    if definition is None:
        return False
    return not installers if is_launchd else True


def leftover_definition() -> bool:
    """Whether this host's service definition still boots a checkout. Blocking.

    The pointer is not the only state a cutover leaves: a pointer cleared by hand, or a
    ``service uninstall`` that left the drop-in, keeps a definition Restore still
    clears. The live-target read reports it as ``restorable``. A definition that exists
    but cannot be read counts, because Restore then names the error.
    """
    svc = service._gateway_backend()
    launchd = isinstance(svc, backends.LaunchdBackend)
    if svc is None or not (launchd or getattr(svc, "kind", "") == "systemd"):
        return False
    try:
        definition = svc.snapshot()
        installers = (
            launchd and definition is not None and installer_launcher.is_installers(definition)
        )
    except (OSError, ValueError):
        return True
    if not _boots_a_checkout(definition, installers, is_launchd=launchd):
        return False
    if launchd and installer_launcher.installer_bin(definition or "") is not None:
        # The installer's shape for a binary inside a checkout: a checkout's own
        # `service install`, as on a source install. Restore can only write a launcher
        # back from a saved record, so without one there is nothing it would do. A
        # record that cannot be checked counts, so Restore can name the error.
        try:
            installer_launcher.record_path().lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return True


def _restart_notice(*, desktop_app: bool, another_gateway: bool = False) -> str:
    """What the owner finishes by hand when nothing managed can bounce the gateway.

    With *another_gateway* the service-aware restart command would restart a service
    that runs another gateway, so the notice names this gateway's own restart instead.
    """
    if another_gateway:
        return (
            "Restore stops using the worktree. To finish, stop this gateway and start "
            "the installed build's `kirocrew` (not the worktree's) with the same data home "
            "and port, from a terminal not inside a worktree folder. "
            f"Do not run `{_plan._manual_restart_command()}`: it would restart the "
            "service, which runs another gateway. The dashboard stays on the worktree "
            "until you do."
        )
    cmd = _plan._manual_restart_command()
    quit_app = "quit the Kiro Crew desktop app, then " if desktop_app else ""
    return (
        "Restore stops using the worktree. To finish, "
        f"{quit_app}open a terminal (not one inside a worktree folder) and run `{cmd}`. "
        "The dashboard stays on the worktree until you do."
    )


async def _restore_installed(dry_run: bool = False) -> dict:
    """Unpin the live target so the gateway boots the build the installer put here.

    The pointer is reset to :data:`live_target.NO_TARGET_DOCUMENT` (which keeps the
    name maskable) and the systemd drop-in is removed, or on launchd the installer's
    launcher is written back from its record; then the gateway restarts. A failure
    after the first write restores the prior pointer AND the prior definition, as a
    failed cutover does, and keeps the launchd record. The record is deleted only
    once the restore succeeded.

    launchd whose launcher is a worktree's but has no record (the first cutover
    predates recording, or the record was removed) is refused with ``restore_no_installer_record``, and a record that
    fails validation with ``restore_installer_record_invalid``: the installed
    build's launcher cannot be re-derived from inside a gateway that runs a worktree
    (``kirocrew_bin`` would find the worktree's venv through PATH), and deleting the
    launcher would leave the plist with nothing to execute.
    """
    if cutover.running_in_backend():
        return {
            "ok": False,
            "code": "wrong_process",
            "error": (
                "restore-installed must run in the gateway process (POST "
                "/api/gateway/live-target/restore), not in an app backend"
            ),
        }
    if cutover._MAKE_LIVE_COMMITTED:
        return dict(_RESTART_PENDING)
    # A restart of the gateway is claimed or pending (``kiro_crew.restart_pending``): it
    # could land between the writes below, or after they had to be unwound. Read again
    # under ``_MAKE_LIVE_LOCK``, as the cutover does.
    restarting = restart_pending.cutover_refusal()
    if restarting is not None:
        return restarting
    _off = asyncio.get_running_loop().run_in_executor

    pod = await _off(subprocess_executor(), service._in_pod)
    if pod is None or pod:
        return {
            "ok": False,
            "code": "pod_indeterminate" if pod is None else "pod",
            "error": (
                "refusing restore-installed: this request is not attributable to the "
                "real live gateway (run it from the live dashboard, not a pod)"
            ),
        }

    svc = service._gateway_backend()
    kind = getattr(svc, "kind", "") if svc is not None else ""
    systemd = kind == "systemd"
    launchd = svc if isinstance(svc, backends.LaunchdBackend) else None
    # The backend whose definition a cutover staged, and that this restore rewrites.
    definer = svc if systemd or launchd is not None else None
    unit_status = await service._live_user_unit_status()
    # The restart check a cutover runs: a manager this process can drive restarts the
    # gateway; a foreground gateway respawns the console script it was started from,
    # which a cutover made the checkout's, so it is never restarted here. Restore only
    # tells a desktop-supervised host apart and leaves the restart to the owner.
    check = await backends.restart_check(
        svc,
        unit_status,
        foreground_eligible=service._foreground_eligible,
        foreground_backend=service._foreground_backend,
    )
    can_restart = check.backend is not None
    desktop_app = check.desktop_app
    # The cutover's not_live_gateway guard: the manual restart would hit a service that
    # runs another gateway. As in the cutover, a gateway started by hand (a usable
    # foreground backend) may still go on: its own Make live can pin its pointer that
    # way, and only it can clear it. It clears the pointer alone, below: the service
    # definition (drop-in or launcher) is the other gateway's, and the notice must not
    # name that restart. Without a foreground backend there is nothing of this
    # gateway's to clear, so refuse.
    another_gateway = not can_restart and await service._manual_restart_hits_another_gateway(
        unit_status
    )
    if another_gateway and check.foreground is None:
        return {
            "ok": False,
            "code": backends.STATUS_NOT_LIVE_GATEWAY,
            "error": (
                "refusing restore-installed: this gateway is not shown to be the live "
                "service's main process (it is most likely a second gateway with its own "
                "data home, such as Dev Mode), so the service definition it would clear "
                "and the restart it would name belong to another gateway. Nothing was "
                "changed. If the live service has a cutover of its own, restore it from "
                "that service's dashboard"
            ),
        }
    if another_gateway:
        # Pointer only: no snapshot, write, reload or rollback of the definition.
        systemd, launchd, definer = False, None, None

    def _snapshot_sync() -> Snapshot:
        pointer = live_target.snapshot()
        definition = definer.snapshot() if definer is not None else None
        # Classified here, off the event loop: ``is_installers`` reads the pointer.
        installers = (
            launchd is not None
            and definition is not None
            and installer_launcher.is_installers(definition)
        )
        # Whether THIS process executes a checkout: a staged cutover that never
        # restarted left it on the installed build, so clearing the pointer is all.
        runs_checkout = service._running_checkout() is not None
        return pointer, definition, live_target.is_pinned(), installers, runs_checkout

    def _installers_program_missing(definition: str | None) -> str | None:
        """The installer launcher's program when it is not an executable file, else None."""
        program = installer_launcher.installer_bin(definition or "")
        return program if program is not None and not _is_executable(program) else None

    async def _unit_program_refusal() -> dict | None:
        """A refusal unless the reloaded unit's ExecStart names an executable file.

        Read after the drop-in is gone, so it is the base unit's, the one the restart
        runs. A probe that fails or answers no path refuses too: the restart would
        stop a working gateway with nothing known to start in its place.
        """
        # The unit's name comes from a stat of the unit files: read it off the loop.
        unit = await _off(subprocess_executor(), service._live_gateway_unit)
        rc, out, _err = await host_tools.run_tool(
            ["systemctl", "--user", "show", unit, "-p", "ExecStart"],
            timeout=5,
            keep_session_services=True,
        )
        # ``ExecStart={ path=<exe> ; argv[]=... }``: the path runs to the first `` ; ``.
        m = re.search(r"path=(.+?) ; ", out or "") if rc == 0 else None
        if m is None:
            return {
                "ok": False,
                "code": "restore_installed_unverified",
                "error": (
                    "refusing restore-installed: the service manager did not say which "
                    "program the installed unit runs, so the restart might not bring "
                    "the gateway back"
                ),
            }
        program = m.group(1)
        if not await _off(subprocess_executor(), _is_executable, program):
            return _missing_installed(program)
        # A base unit a checkout's own ``service install`` wrote runs that checkout.
        if await _off(subprocess_executor(), installer_launcher._inside_a_checkout, program):
            return {
                "ok": False,
                "code": "restore_installed_is_a_checkout",
                "error": (
                    f"refusing restore-installed: the service's own unit runs {program}, "
                    "which is inside a Kiro Crew checkout, not an installed build. "
                    f"{_SOURCE_CLONE_WAY_BACK} If a worktree's own `kirocrew service "
                    "install` wrote the unit, run `kirocrew service install` from the "
                    "installed build instead"
                ),
            }
        return None

    async def _snapshot() -> Snapshot | dict:
        try:
            return await _off(subprocess_executor(), _snapshot_sync)
        except (OSError, ValueError) as exc:
            # Unreadable is not absent: restore(None) / rollback(None) on the unwind
            # would DESTROY state that was never captured, so refuse before writing.
            return {
                "ok": False,
                "code": "write_failed",
                "error": (
                    "refusing restore-installed: the live target or service "
                    "definition exists but could not be read, so a failed restore "
                    f"could not be rolled back: {redact(str(exc))}"
                ),
            }

    def _nothing_to_restore(snap: Snapshot) -> dict | None:
        _pointer, definition, pinned, installers, _runs = snap
        if pinned or _boots_a_checkout(definition, installers, is_launchd=launchd is not None):
            return None
        if cutover._RESTORE_RESTART_PENDING:
            # An earlier restore cleared it and this process still runs the worktree:
            # a retry (a lost answer, a second tab) gets that restore's instructions.
            return _pending_answer()
        return {
            "ok": False,
            "code": "no_live_target",
            "error": "no live target is set; the gateway already runs the installed build",
        }

    def _pending_answer() -> dict:
        """The answer of a restore that cleared the pointer and waits on a restart."""
        return {
            "ok": True,
            "restored": True,
            "staged_only": True,
            "plan": {"action": "restore_installed", "restart": "manual"},
            # No command finishes it when the service-aware one hits another gateway.
            "manual_restart": None if another_gateway else _plan._manual_restart_command(),
            "notice": _restart_notice(desktop_app=desktop_app, another_gateway=another_gateway),
        }

    #: Set when a record exists but could not be used on the misread-probe path, so a
    #: successful restore does not delete it.
    unusable_record_kept = False

    async def _installer_record(snap: Snapshot) -> str | None | dict:
        """The recorded launcher to write back on launchd, or a refusal.

        ``None`` when nothing needs writing back: not launchd, or the launcher is
        already the installer's (a foreground or staged-only cutover pinned the
        pointer and never rewrote it, so no record exists and none is needed). A
        launcher that is missing needs the record: clearing the pointer alone would
        leave launchd with nothing to execute.
        """
        nonlocal unusable_record_kept
        definition, installers = snap[1], snap[3]
        if launchd is None:
            return None
        if definition is None:
            # No launcher at all. Only an agent whose plist execs the launcher needs
            # one written back, or launchd has nothing to execute; with no agent, or
            # an older agent that runs the binary directly, the pointer is all there is.
            if unit_status not in _AGENT_EXECS_LAUNCHER:
                # Those statuses also come from a failed `launchctl print` or an
                # unreadable plist, behind which the plist may still exec the
                # launcher. A record that is there is written back (a launcher the
                # plist does not use is harmless) rather than deleted with nothing
                # put in its place; with no usable record, the pointer is all, and a
                # record that is there but failed its checks is kept for the owner.
                try:
                    return await _off(
                        subprocess_executor(),
                        installer_launcher.load_record,
                        launchd.live_program(),
                    )
                except (installer_launcher.InvalidRecord, OSError):
                    unusable_record_kept = True
                    return None
        elif installers:
            # The launcher stays; only check the program it execs is still there.
            missing = await _off(subprocess_executor(), _installers_program_missing, definition)
            return _missing_installed(missing) if missing is not None else None
        try:
            record = await _off(
                subprocess_executor(), installer_launcher.load_record, launchd.live_program()
            )
        except installer_launcher.InvalidRecord as exc:
            return {
                "ok": False,
                "code": "restore_installer_record_invalid",
                "error": (
                    "refusing restore-installed: the record of the installed build's "
                    f"launchd launcher is not trustworthy ({redact(str(exc))}). "
                    "Remove it and run `kirocrew service install` from the installed "
                    "build (not a worktree) to rewrite the launcher"
                ),
            }
        except OSError as exc:
            return {
                "ok": False,
                "code": "write_failed",
                "error": (
                    "refusing restore-installed: the record of the installed build's "
                    f"launchd launcher could not be read: {redact(str(exc))}"
                ),
            }
        if record is None:
            return {
                "ok": False,
                "code": "restore_no_installer_record",
                "error": (
                    "Restore installed build has no record of the installed build's "
                    "launchd launcher (it was not captured, or was removed; a source "
                    "install keeps none, because its launcher runs a checkout). "
                    f"{_SOURCE_CLONE_WAY_BACK} Otherwise run `kirocrew service install` "
                    "from the installed build (not a worktree) to rewrite the launcher"
                ),
            }
        return record

    snap = await _snapshot()
    if isinstance(snap, dict):
        return snap
    refused = _nothing_to_restore(snap)
    if refused is not None:
        return refused
    record = await _installer_record(snap)
    if isinstance(record, dict):
        return record
    plan = {
        "action": "restore_installed",
        "pointer_path": str(await _off(subprocess_executor(), live_target.pointer_path)),
        "clears_dropin": systemd and snap[1] is not None,
        "rewrites_launcher": record is not None,
        # "none": a staged cutover never ran here, so clearing the pointer is all.
        "restart": ("service" if can_restart else "manual") if snap[4] else "none",
    }
    if dry_run:
        return {"ok": True, "dry_run": True, "plan": plan}
    if leases.removal_in_progress():
        return dict(_REMOVAL_BUSY)
    if cutover._MAKE_LIVE_LOCK.locked():
        return {"ok": False, "code": "busy", "error": "another make-live cutover is in progress"}
    async with cutover._MAKE_LIVE_LOCK:
        if cutover._MAKE_LIVE_COMMITTED:
            return dict(_RESTART_PENDING)
        restarting = restart_pending.cutover_refusal()
        if restarting is not None:
            return restarting
        if leases.removal_in_progress():
            return dict(_REMOVAL_BUSY)
        # Re-snapshot under the lock: the unwind restores the state on disk NOW,
        # not what the early probe saw.
        snap = await _snapshot()
        if isinstance(snap, dict):
            return snap
        refused = _nothing_to_restore(snap)
        if refused is not None:
            return refused
        record = await _installer_record(snap)
        if isinstance(record, dict):
            return record
        prior_pointer, prior_definition, _pinned, _installers, runs_checkout = snap

        def _unwind_sync() -> bool:
            ok = live_target.restore(prior_pointer)
            if definer is not None:
                ok = definer.rollback(prior_definition) and ok
            return ok

        async def _unwind() -> bool:
            """True only when the files AND the manager's loaded definition are back."""
            rolled_back = await _off(subprocess_executor(), _unwind_sync)
            if definer is not None:
                rolled_back = await definer.reload() and rolled_back
            return rolled_back

        def _clear_sync() -> str | None:
            if not live_target.restore(None):
                return "the live-target pointer could not be cleared"
            if systemd and svc is not None and not svc.rollback(None):
                return "the make-live drop-in could not be removed"
            if launchd is not None and record is not None and not launchd.rollback(record):
                return "the installed build's launchd launcher could not be written back"
            return None

        async def _forget_record() -> None:
            if launchd is None or unusable_record_kept:
                return
            if not await _off(subprocess_executor(), installer_launcher.forget_record):
                host_tools.logger.warning(
                    "restore-installed succeeded but its launchd launcher record could "
                    "not be deleted; the next Make Live keeps the existing record"
                )

        clear_err = await _off(subprocess_executor(), _clear_sync)
        if clear_err is not None:
            return {
                "ok": False,
                "code": "write_failed",
                "rolled_back": await _unwind(),
                "error": clear_err,
            }
        if definer is not None:
            # Drop the removed override from the loaded definition before restarting
            # (a no-op on launchd, whose plist is never rewritten). A refused reload
            # leaves the manager on the worktree definition, so restarting would boot
            # the worktree while reporting success. With no override removed and no
            # restart here, a refused reload changes nothing and is not fatal.
            reloaded = await definer.reload()
            if not reloaded and (can_restart or (systemd and prior_definition is not None)):
                refused = {
                    "ok": False,
                    "code": "write_failed",
                    "error": "the service manager did not reload",
                }
                return _unwound(refused, await _unwind())
        # A restart is needed only when this process runs the checkout; the manager
        # decides only whether it is the service's restart or the owner's.
        restart_here = can_restart and runs_checkout
        if restart_here and systemd:
            refusal = await _unit_program_refusal()
            if refusal is not None:
                return _unwound(refusal, await _unwind())
        cutover._LIVE_WORKTREE = None
        cutover._LIVE_CHECK_AT = 0.0

        if restart_here:
            assert svc is not None
            start_id = await service._gateway_start_id()
            restarted, err = await svc.restart_detached()
            if not restarted:
                return {
                    "ok": False,
                    "code": "restart_failed",
                    "rolled_back": await _unwind(),
                    "error": redact(err),
                }
            cutover._MAKE_LIVE_COMMITTED = True
            await _forget_record()
            return {"ok": True, "restored": True, "plan": plan, "start_id": start_id}
        # Fail safe, as for a staged cutover: the pointer is cleared and correct, and
        # the next start of the gateway, however it happens, boots the installed
        # build. Rolling back would turn "finish with one command" into "start over".
        await _forget_record()
        if not runs_checkout:
            # A cutover was staged and never applied: this process already runs the
            # installed build, so no restart is needed and none is waited on.
            return {
                "ok": True,
                "restored": True,
                "cleared_only": True,
                "plan": plan,
                "notice": (
                    "The live target is cleared. The dashboard already runs the "
                    "installed build, so nothing needs restarting."
                ),
            }
        cutover._RESTORE_RESTART_PENDING = True
        return {**_pending_answer(), "plan": {**plan, "restart": "manual"}}


__all__ = ("_restore_installed",)
