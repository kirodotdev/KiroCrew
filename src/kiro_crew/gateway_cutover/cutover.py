"""The live gateway's cutover, and the pointer state it reads.

Runs in the gateway, the process that owns the live-target pointer
(``service/live_target.py``, its only writer) and reads it at boot. :func:`make_live`
is the cutover: it checks its target, writes the pointer, restages the service
definition when the gateway runs under a manager this process can drive, and
restarts the gateway into the new checkout, under one single-flight lock and a
committed latch. It refuses while a removal lease (``leases``) is live. The restart
on its own is the dashboard's ``POST /api/restart``, not this module's.

A process that is not the gateway but imports this module (an app backend run from
the same install) installs a pointer provider (:func:`install_pointer_provider`): its
pointer reads go to the gateway, because the pointer file is hidden from it, and
:func:`make_live` refuses there with ``wrong_process``.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from kiro_crew.executors import subprocess_executor
from kiro_crew.gateway_cutover import host_tools, installer_launcher, leases
from kiro_crew.gateway_cutover import plan as _plan
from kiro_crew.gateway_cutover import service, target
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.platform.context import redact_log_via_context
from kiro_crew.security import redact
from kiro_crew.service import gateway_backends as backends
from kiro_crew.service import live_target


@dataclass(frozen=True)
class PointerState:
    """What the live-target pointer says, resolved against the running gateway.

    ``live`` is the checkout the gateway is RUNNING from (or ``None``), ``staged`` the
    pointer target when a cutover is written but not yet in effect,
    ``staged_cancel_available`` whether the pointer-only cancel of that stage would be
    accepted on this host, and ``previous`` the pointer's validated one-level undo
    target (``live_target.read_previous_target``) or ``None``. One value object rather
    than four calls so a process fetching it from the gateway pays one round trip and
    cannot see a torn view.

    ``live_verified`` is False when ``live`` came from the pointer alone: the gateway
    runs from a packaged / site-packages install, so ``_running_checkout()`` cannot
    confirm the pointer's checkout is the code being executed. A view of it shows
    that checkout as "live?" rather than "live".
    """

    live: str | None
    staged: str | None
    staged_cancel_available: bool
    previous: str | None = None
    live_verified: bool = True
    #: The pointer names a checkout (usable or not): the gateway's next start is
    #: decided by the cutover, not the installer. ``restorable`` below is what gates
    #: "Restore installed build" (level 123; before it, this field did).
    pinned: bool = False
    #: A staged-only restore cleared the pointer in this gateway process, which still
    #: runs the checkout until it restarts. Keeps the restart command on the page.
    restore_restart_pending: bool = False
    #: Restore installed build has something to clear: the pointer is pinned, or the
    #: service definition a cutover staged still boots a checkout (a pointer cleared
    #: by hand, a drop-in an uninstall left). Gates "Restore installed build".
    restorable: bool = False


class PointerUnavailable(RuntimeError):
    """The pointer state could not be established (the gateway did not answer).

    Raised — never swallowed into ``None`` — because ``None`` means "nothing is live /
    nothing is staged", and a prune that read that from a broker outage would delete
    the very worktree a cutover is staged on. Callers decide how to degrade: a
    view reports the outage, destructive paths refuse.
    """


PointerProvider = Callable[[bool], Awaitable[PointerState]]

#: ``None`` in the gateway (answer locally). A process that is not the gateway but
#: imports this module (an app backend run from the same install) installs a client
#: that asks the gateway, because the pointer is hidden from it.
_POINTER_PROVIDER: PointerProvider | None = None


def install_pointer_provider(provider: PointerProvider | None) -> None:
    """Route every pointer-derived read through *provider* (``None`` restores local).

    Called once, at startup, by a process that knows it is not the gateway. With a
    provider installed, :func:`make_live` refuses ``wrong_process``.
    """
    global _POINTER_PROVIDER
    _POINTER_PROVIDER = provider


def running_in_backend() -> bool:
    """True in a process that installed a pointer provider, False in the gateway.

    The provider's presence is this process's identity — the same test
    :func:`make_live` refuses on. Callers use it to keep host-namespace work out of a
    sandboxed process.
    """
    return _POINTER_PROVIDER is not None


async def pointer_state(*, fresh: bool = False) -> PointerState:
    """The pointer state this process is entitled to: local in the gateway, asked of
    the gateway elsewhere. ``fresh`` bypasses display caches on both sides.

    The gateway-local ``_staged_target`` reads and validates the pointer file and
    resolves paths — synchronous filesystem work — so it runs on the executor; the
    gateway's other requests must not wait behind a slow data home.
    """
    if _POINTER_PROVIDER is not None:
        return await _POINTER_PROVIDER(fresh)
    loop = asyncio.get_running_loop()
    live_path = await _live_worktree_path(fresh=fresh)
    # Set in the same synchronous step as ``_LIVE_WORKTREE`` and read before the next
    # await, so it describes the path just returned.
    live_verified = _LIVE_VERIFIED

    def _pointer_fields() -> tuple[str | None, str | None, bool, bool]:
        # Staged target and undo history come from the same pointer read: one hop,
        # one document, so the two fields cannot describe different pointers.
        from kiro_crew.gateway_cutover import restore_installed

        previous = live_target.read_previous_target()
        pinned = live_target.is_pinned()
        return (
            service._staged_target(),
            (str(previous) if previous is not None else None),
            pinned,
            pinned or restore_installed.leftover_definition(),
        )

    staged, previous, pinned, restorable = await loop.run_in_executor(
        subprocess_executor(), _pointer_fields
    )
    # The cancel-availability probe reaches the service manager (a subprocess). A
    # view that consumes this polls it, so it is only paid while a stage exists —
    # with none, the control it gates cannot render and the answer is False.
    cancel = await _staged_cancel_available() if staged is not None else False
    return PointerState(
        live=live_path,
        staged=staged,
        staged_cancel_available=cancel,
        previous=previous,
        live_verified=live_verified,
        pinned=pinned,
        # A later cutover pins again, and its own controls take over.
        restore_restart_pending=_RESTORE_RESTART_PENDING and not pinned,
        restorable=restorable,
    )


def acquire_removal_lease(path: str, *, check_cutover: bool = True) -> str | None:
    """Gateway-local: lease *path* for a removal; returns the capability, or ``None``.

    Refused while ``_MAKE_LIVE_LOCK`` is held or a cutover has committed: a removal
    that started under a staging write could delete the target being staged.
    ``check_cutover=False`` is for a caller that HOLDS ``_MAKE_LIVE_LOCK`` itself (an
    in-process removal): the lock is what excludes cutovers there, so re-checking it
    would refuse the very holder.

    Also refused while a start from *path* is running in this process
    (``leases._POD_STARTS``): it would run from the checkout the removal deletes, and,
    whoever asks, while a restart of the gateway is claimed or pending
    (:mod:`kiro_crew.restart_pending`): its successor reaps the app backend mid-removal.
    The removal refuses itself and is retried later, as for a cutover.
    """
    if check_cutover and (_MAKE_LIVE_LOCK.locked() or _MAKE_LIVE_COMMITTED):
        return None
    from kiro_crew import restart_pending

    if restart_pending.held():
        return None
    if leases._POD_STARTS.get(leases._worktree_key(path)):
        return None
    now = leases._sweep_removal_leases()
    if len(leases._REMOVAL_LEASES) >= leases._REMOVAL_LEASE_MAX_OUTSTANDING:
        # Refused, not errored: the holder retries later exactly as for a cutover.
        return None
    token = secrets.token_urlsafe(24)
    leases._REMOVAL_LEASES[token] = leases._RemovalLease(
        path=path, token=token, expires_at=now + leases._REMOVAL_LEASE_TTL_SECS
    )
    return token


# ``_live_worktree_path``'s cached answer: the checkout the live gateway runs from,
# reused for ``_LIVE_TTL`` seconds after ``_LIVE_CHECK_AT``.
_LIVE_WORKTREE: str | None = None
# False only when ``_LIVE_WORKTREE`` is the pointer's target taken on trust because
# the running checkout could not be resolved (see ``_live_worktree_path``).
_LIVE_VERIFIED: bool = True
_LIVE_CHECK_AT: float = 0.0
_LIVE_TTL = 30.0


async def _staged_target_resolved() -> str | None:
    """:func:`_staged_target`, answered by whichever side owns the pointer."""
    if _POINTER_PROVIDER is not None:
        return (await _POINTER_PROVIDER(False)).staged
    return service._staged_target()


async def _live_worktree_path(*, fresh: bool = False) -> str | None:
    """Resolve the checkout the live gateway is RUNNING from (or None).

    ``fresh=True`` bypasses the 30s display cache -- destructive callers
    (worktree removal) must never authorize against a stale answer: the
    gateway can switch checkouts within the TTL window.

    Provider-aware: a process that is not the gateway asks the gateway; the body
    below is the gateway's own resolution.
    """
    if _POINTER_PROVIDER is not None:
        return (await _POINTER_PROVIDER(fresh)).live
    global _LIVE_WORKTREE, _LIVE_CHECK_AT, _LIVE_VERIFIED
    now = time.monotonic()
    if not fresh and _LIVE_CHECK_AT and (now - _LIVE_CHECK_AT) < _LIVE_TTL:
        return _LIVE_WORKTREE
    _LIVE_CHECK_AT = now

    # The live-target pointer outranks every service-definition probe below —
    # but ONLY once the gateway is actually running it. A cutover always writes
    # the pointer, and on a host whose service cannot be driven it writes ONLY
    # the pointer, so the unit's WorkingDirectory still names the checkout the
    # gateway was installed from: reading the definition first would report that
    # stale checkout as live and leave `already_live` and `is_live` wrong.
    #
    # Honouring the pointer unconditionally is the opposite error, and the worse
    # one: between staging and the manual restart the pointer names a checkout
    # the gateway is NOT executing, so the fleet would mark it live while the old
    # image serves real data — the exact wrong conclusion this feature exists to
    # prevent. ``service._running_checkout()`` is authoritative for what is executing, so
    # the pointer is only "live" when the two agree; otherwise it is staged
    # (see ``service._staged_target``) and resolution falls through to the definition.
    #
    # A packaged install has no running checkout to compare with. The pointer is
    # still the best answer for which row is live (removal guards keep protecting
    # it), but it is unverified: ``_LIVE_VERIFIED`` goes False so a view of it
    # says "live?" instead of asserting it.
    def _resolve_from_pointer() -> tuple[str | None, bool]:
        # Pointer read, ``_running_checkout`` (resolves this process's path) and the
        # comparison all touch the filesystem: one executor hop for the lot.
        pointed = live_target.read_target()
        if pointed is None:
            return None, True
        running = service._running_checkout()
        if running is None:
            return str(pointed), False
        if service._same_path(str(pointed), str(running)):
            return str(pointed), True
        return str(running), True

    resolved, verified = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), _resolve_from_pointer
    )
    if resolved is not None:
        _LIVE_WORKTREE, _LIVE_VERIFIED = resolved, verified
        return _LIVE_WORKTREE
    found = await _service_live_worktree()
    if found is None:
        # A gateway started by hand has no pointer and no service definition, but
        # the code it executes still names its checkout.
        running = await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), service._running_checkout
        )
        found = None if running is None else str(running)
    _LIVE_WORKTREE, _LIVE_VERIFIED = found, True
    return _LIVE_WORKTREE


async def _service_live_worktree() -> str | None:
    """The checkout the launchd agent or the systemd user unit names, or None."""

    def _service_manager() -> str | None:
        # ``shutil.which`` stats every PATH entry, so a stalled PATH mount would
        # stall the gateway's loop: the probe runs off it like every other FS step.
        if sys.platform == "darwin" and shutil.which("launchctl"):
            return "launchd"
        if sys.platform == "linux" and shutil.which("systemctl"):
            return "systemd"
        return None

    manager = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), _service_manager
    )
    if manager == "launchd":
        # launchd has no WorkingDirectory to query: the live target IS the binary
        # the agent's live-gateway launcher script execs. Reading the launcher is
        # authoritative, needs no service query, and reflects a make-live rewrite
        # of it immediately.
        return await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), service._launchd_live_worktree
        )
    if manager != "systemd":
        return None
    # The live unit, not ``service._gateway_unit_name()`` (in a pod, the pod's own unit). A
    # stat of the user unit directory picks it off the loop, and a probe of the
    # manager decides when both unit files exist.
    off = asyncio.get_running_loop().run_in_executor
    unit = await service._settle_live_gateway_unit()
    # Prefer WorkingDirectory: make-live always writes it alongside ExecStart,
    # and the baseline unit sets it too. ``--value`` prints the bare path with
    # no ``WorkingDirectory=`` prefix and, crucially, NO truncation at spaces —
    # so a checkout path containing a space resolves correctly. The ExecStart
    # parse below is only the fallback for a unit that does not answer with a
    # checkout here.
    path = None
    rc, out, _err = await host_tools.run_tool(
        [
            "systemctl",
            "--user",
            "show",
            unit,
            "--property=WorkingDirectory",
            "--value",
        ],
        timeout=5,
        keep_session_services=True,
    )
    if rc == 0 and out.strip():
        path = out.strip()
    # Only a checkout answers (``service._service_checkout``): the installer's unit sets
    # WorkingDirectory to the home directory.
    found = await off(subprocess_executor(), service._service_checkout, path)
    if found is not None:
        return found
    # Fallback: parse ExecStart's ``path=`` (an older unit that predates the
    # WorkingDirectory= directive, or one whose WorkingDirectory is not a checkout).
    path = None
    rc, out, _err = await host_tools.run_tool(
        ["systemctl", "--user", "show", unit, "-p", "ExecStart"],
        timeout=5,
        keep_session_services=True,
    )
    if rc == 0 and out:
        # systemctl prints ``ExecStart={ path=<exe> ; argv[]=... }``, with `` ; ``
        # between fields, so the path runs to the first `` ; `` and can hold a space.
        m = re.search(r"path=(.+?) ; ", out)
        if m:
            exe = Path(m.group(1))
            # <checkout>/.venv/bin/kirocrew -> <checkout>
            if ".venv" in exe.parts:
                path = str(exe.parents[2])
    return await off(subprocess_executor(), service._service_checkout, path)


# --- the single-flight cutover ---

# Single-flights the make-live cutover. Two concurrent cutovers would race on
# the shared drop-in (snapshot -> atomic-write -> daemon-reload -> systemd-run
# -> rollback): one request's failure rollback could restore/delete the OTHER
# request's successful override, restarting the gateway into the wrong
# worktree. The mutation sequence in ``_make_live_inner`` runs under this lock; a
# second concurrent request fails fast with ``busy`` rather than queueing (a
# queued cutover could apply a stale target after the winner already restarted
# the gateway out from under us).
_MAKE_LIVE_LOCK = LoopBoundLock()

# Process-local "cutover committed" latch. ``systemd-run --collect ... restart``
# only SCHEDULES the restart and returns immediately, so ``_MAKE_LIVE_LOCK`` is
# released while the restart is still pending. Without this latch a second
# cutover could then acquire the lock and mutate the drop-in for target B while
# target A's already-scheduled restart tears this gateway down mid-write —
# leaving the loaded unit and the persisted drop-in disagreeing. Once a cutover
# is successfully scheduled we set this True (BEFORE returning) and refuse every
# further request for the rest of THIS process's life with ``restart_pending``.
# It is deliberately process-local and never persisted: the fresh gateway the
# restart spawns starts with it clear. Failure paths BEFORE successful
# scheduling never set it, and ``dry_run`` never sets it.
_MAKE_LIVE_COMMITTED = False
#: Set by a staged-only restore (``restore_installed``); process-local, so the restart
#: it waits for clears it.
_RESTORE_RESTART_PENDING = False


async def _staged_cancel_available() -> bool:
    """Whether the cutover's pointer-only cancel of a staged cutover would
    be accepted on this host.

    Mirrors the cancel branch's own precondition (``not can_restart``). The
    pointer-only cancel is deliberately limited to hosts whose service manager
    this process cannot drive: on a drivable host the stage also carries a service
    DEFINITION, so the cutover refuses the shortcut with
    ``staged_cutover_pending``. The pointer state reports this so the dashboard
    only offers a cancel control the gateway will accept — note it is NOT the
    same signal as ``_gateway_service_active()``, which also goes true for the
    foreground last resort (where ``can_restart`` stays false and the cancel
    DOES work).

    Provider-aware: a process that is not the gateway takes the gateway's answer,
    because the service-manager probe is a fact about the GATEWAY's plane.
    """
    if _POINTER_PROVIDER is not None:
        return (await _POINTER_PROVIDER(False)).staged_cancel_available
    return await service._staged_cancel_available_local()


async def _take_back_restore(real: Path, *, dry_run: bool) -> dict:
    """Re-pin *real*, the running checkout, while a Restore waits on its restart.

    That Restore cleared the pointer (and on systemd removed the drop-in) and nothing
    here could restart the gateway, so this process still runs *real*. Writing the
    pointer back is enough: whatever starts the gateway next runs the installed build,
    which re-executes into the pinned checkout (``live_target.maybe_reexec``), so no
    restart is needed. Same lock, latch, restart-hold and removal-lease checks as the
    staged cancel in :func:`_make_live_inner`.
    """
    global _LIVE_WORKTREE, _LIVE_CHECK_AT, _RESTORE_RESTART_PENDING
    from kiro_crew import restart_pending

    loop = asyncio.get_running_loop()
    plan = {
        "action": "cancel_restore_installed",
        "keeps_live_target": str(real),
        "pointer_path": str(
            await loop.run_in_executor(subprocess_executor(), live_target.pointer_path)
        ),
        "restart": "not needed",
    }
    if dry_run:
        return {"ok": True, "dry_run": True, "plan": plan}
    if _MAKE_LIVE_LOCK.locked():
        return {"ok": False, "code": "busy", "error": "another make-live cutover is in progress"}
    async with _MAKE_LIVE_LOCK:
        if _MAKE_LIVE_COMMITTED:
            return {
                "ok": False,
                "code": "restart_pending",
                "error": (
                    "a cutover has been scheduled; the gateway is restarting — "
                    "retry after it comes back"
                ),
            }
        restarting = restart_pending.cutover_refusal()
        if restarting is not None:
            return restarting
        if leases.removal_in_progress():
            return {
                "ok": False,
                "code": "busy",
                "error": "a worktree removal is in progress — retry once it has completed",
            }
        try:
            prior = await loop.run_in_executor(subprocess_executor(), live_target.snapshot)
            pinned = await loop.run_in_executor(subprocess_executor(), live_target.is_pinned)
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "code": "write_failed",
                "error": (
                    "refusing to cancel the restore: the live target exists but could "
                    f"not be read, so a failed cancel could not be rolled back: "
                    f"{redact(str(exc))}"
                ),
            }
        if not _RESTORE_RESTART_PENDING or pinned:
            # Settled while waiting for the lock: a cutover pinned again.
            return {
                "ok": False,
                "code": "already_live",
                "error": f"{real.name} is already the live gateway",
            }
        try:
            await loop.run_in_executor(subprocess_executor(), live_target.write_target, real)
        except (live_target.InvalidTarget, OSError) as exc:
            # write_target can fail after replacing the file (it restricts the mode
            # last), so put the cleared document back.
            rolled_back = await loop.run_in_executor(
                subprocess_executor(), live_target.restore, prior
            )
            return {
                "ok": False,
                "code": "write_failed",
                "rolled_back": rolled_back,
                "error": (
                    "refusing to cancel the restore: the running checkout could not be "
                    f"pinned as the live target again: {redact(str(exc))}"
                ),
            }
        _RESTORE_RESTART_PENDING = False
        _LIVE_WORKTREE = None
        _LIVE_CHECK_AT = 0.0
        return {
            "ok": True,
            "cancelled": True,
            "target": str(real),
            "plan": plan,
            "notice": (
                f"Restore cancelled. {real.name} stays the live target and no restart " "is needed."
            ),
        }


async def make_live(
    path: str,
    dry_run: bool = False,
    expected_staged: str | None = None,
    *,
    undo: bool = False,
) -> dict:
    """Repoint the live gateway at *path* — the cutover's one entry point.

    The gateway's own check decides which paths are cutover targets
    (:func:`kiro_crew.gateway_cutover.target.verify_cutover_target`). Two duties sit
    here, around :func:`_make_live_inner`, which carries the whole validation and
    cutover sequence (including the ``undo`` binding):

    * **Process boundary.** Only the gateway may WRITE the pointer. In a sandboxed
      process the pointer is a bind-masked file (``os.replace`` onto it is EBUSY) —
      but the refusal is not about the error it would hit, it is about the
      boundary: a process that could write the pointer would hand that power to
      every build child in its namespace. Such a process installs a pointer
      provider at startup, so its presence is the process's identity.
    * **Cross-process exclusion.** A worktree removal in another process holds a
      removal lease — gateway-held state — across its protection re-check and
      ``git worktree remove``. A live lease refuses the cutover ``busy`` here; once
      the inner sequence holds ``_MAKE_LIVE_LOCK`` no new lease can be granted
      (:func:`acquire_removal_lease` checks that lock), so the window between this
      check and the lock is closed from the other side. A ``dry_run`` mutates
      nothing and skips the check, so a preview never waits on a removal.
    """
    if _POINTER_PROVIDER is not None:
        return {
            "ok": False,
            "code": "wrong_process",
            "error": "a cutover runs only in the gateway process, not in an app backend",
        }
    if dry_run:
        return await _make_live_inner(
            path, dry_run=True, expected_staged=expected_staged, undo=undo
        )
    if leases.removal_in_progress():
        return {
            "ok": False,
            "code": "busy",
            "error": "a worktree removal is in progress — retry once it has completed",
        }
    return await _make_live_inner(path, dry_run=False, expected_staged=expected_staged, undo=undo)


async def _make_live_inner(
    path: str,
    dry_run: bool = False,
    expected_staged: str | None = None,
    *,
    undo: bool = False,
) -> dict:
    """Repoint the live gateway at *path* by staging the live-target pointer.

    ``undo=True`` binds the request to the pointer's validated
    ``previous_checkout``. The binding is checked before validation and again
    under the single-flight lock, so a banner rendered for an older cutover can
    never repoint a newer live target. A successful undo clears the one-level
    history instead of turning itself into an implicit redo.

    ``expected_staged`` binds a CANCEL to the state the operator confirmed:
    when set, the request proceeds only while the staged target still
    resolves to that path (checked at entry and re-checked under the
    single-flight lock) AND *path* still resolves to the running checkout,
    refusing with ``stage_changed`` otherwise — without both bindings, a
    cancel confirmed against one stage/live pair could silently discard a
    different stage, or fall through to the cutover path and restart the
    gateway into a checkout that is not the live one.

    Validation order (all enforced for ``dry_run`` too): the gateway's target check
    (:func:`~kiro_crew.gateway_cutover.target.verify_cutover_target`) accepts
    the path (its own codes, ``unknown_path`` among them) and it still exists
    (``missing_path``); NOT inside a pod, fail-CLOSED on indeterminate pod status
    (``pod`` / ``pod_indeterminate``); not already live (``already_live``); the
    running live service is not another gateway's (``not_live_gateway``); the
    worktree has its own executable venv entry point
    (``live_target.target_bin``: ``.venv/bin/kirocrew``, or
    ``.venv/Scripts/kirocrew.exe`` on Windows; else Provision -> ``missing_venv``
    when absent, ``venv_not_executable`` when present but not +x) and a built SPA
    ``dist/index.html`` (else Pull+Build -> ``missing_dist``).

    A real cutover writes the pointer, then bounces the gateway through the
    service manager when there is one we can drive (DETACHED, so it survives our
    own death). When there is not, the pointer
    still stands and the response carries ``staged_only`` plus the one command
    that finishes it: the gateway reads the pointer on ITS next start, whoever
    performs it. Staging deliberately does NOT require a drivable service, which
    is what keeps a ``kirocrew service install`` host (a SYSTEM unit, needing
    root to bounce) able to cut over at all.
    """
    global _MAKE_LIVE_COMMITTED, _LIVE_WORKTREE, _LIVE_CHECK_AT, _RESTORE_RESTART_PENDING
    # A cutover already scheduled in THIS process. systemd-run has returned but
    # the restart is still pending, so refuse up-front (before any validation or
    # dry_run plan) — any further mutation would race the pending restart.
    if _MAKE_LIVE_COMMITTED:
        return {
            "ok": False,
            "code": "restart_pending",
            "error": (
                "a cutover has been scheduled; the gateway is restarting — "
                "retry after it comes back"
            ),
        }
    # A restart of the gateway is claimed or pending (``kiro_crew.restart_pending``): it
    # could land between the writes below, or after they had to be unwound. Read again
    # right after ``_MAKE_LIVE_LOCK`` is taken, as the committed latch is.
    from kiro_crew import restart_pending

    restarting = restart_pending.cutover_refusal()
    if restarting is not None:
        return restarting
    real, refusal_code, refusal = await target.verify_cutover_target(path)
    if real is None:
        return {"ok": False, "code": refusal_code or "unknown_path", "error": refusal}

    # This runs on the GATEWAY's loop, which serves the whole dashboard and every
    # app's proxied traffic: no filesystem read below may happen inline. Every probe
    # of the pointer, the data home or the service drop-in hops to the subprocess
    # executor; only in-memory state and the lock checks stay on the loop.
    _off = asyncio.get_running_loop().run_in_executor

    if not await _off(subprocess_executor(), real.exists):
        return {
            "ok": False,
            "code": "missing_path",
            "error": f"worktree path no longer exists: {real}",
        }

    pod = await _off(subprocess_executor(), service._in_pod)
    if pod is None:
        return {
            "ok": False,
            "code": "pod_indeterminate",
            "error": (
                "cannot determine whether this gateway runs inside a pod (config "
                "home unresolvable) — refusing make-live to avoid repointing the "
                "live gateway from an unattributable plane"
            ),
        }
    if pod:
        return {
            "ok": False,
            "code": "pod",
            "error": (
                "refusing make-live from inside a pod — a pod is a throwaway test "
                "instance and must never repoint the real live gateway "
                "(run this from the live dashboard)"
            ),
        }

    if undo and not await _off(subprocess_executor(), _plan._undo_binding_holds, real):
        # Pointer read + path comparison: filesystem work, off the loop like every
        # other probe here.
        return {
            "ok": False,
            "code": "undo_changed",
            "error": (
                "Undo is no longer available because the previous live "
                "checkout changed — refresh the fleet before retrying"
            ),
        }

    # A request carrying expected_staged is a CANCEL of that exact stage and
    # nothing else. Validated HERE, before any branching: if the named stage
    # completed or was re-pointed while the confirm dialog sat open, the
    # request must not fall through to the full-cutover path below — that
    # would restart the gateway back into the requested checkout, turning a
    # stale "cancel" into the destructive opposite of what the operator asked.
    # Re-checked under the single-flight lock before the pointer write.
    if expected_staged is not None:
        pending_entry = await _off(subprocess_executor(), service._staged_target)
        if pending_entry is None or not await _off(
            subprocess_executor(), service._same_path, expected_staged, pending_entry
        ):
            now_desc = (
                f"{Path(pending_entry).name} is staged now"
                if pending_entry is not None
                else "nothing is staged now"
            )
            return {
                "ok": False,
                "code": "stage_changed",
                "error": (
                    "the staged cutover changed while you were confirming: "
                    f"{now_desc}, not {Path(expected_staged).name} — refresh "
                    "the fleet and retry"
                ),
            }

    # The live target is a POINTER the gateway resolves at startup, not an edit
    # to this host's service definition — so staging never needs the service
    # manager. Restarting still does, and that is the one thing a `kirocrew
    # service install` SYSTEM unit cannot give us without root: the cutover is
    # staged either way, and when we cannot bounce the gateway ourselves we hand
    # the operator the one command that finishes it. Refusing here instead would
    # make the whole feature unreachable on the most common Linux install.
    svc = service._gateway_backend()
    unit_status = await service._live_user_unit_status()
    # Strictly systemd > launchd > foreground: when no manager is drivable at all,
    # a detached `kirocrew restart` is the LAST RESORT that can still finish the
    # cutover (``backends.restart_check``, which the pointer read's service facts
    # report too). Probed ONCE per request, so the plan and the act cannot disagree.
    check = await backends.restart_check(
        svc,
        unit_status,
        foreground_eligible=service._foreground_eligible,
        foreground_backend=service._foreground_backend,
    )
    can_restart = check.backend is not None
    foreground = check.foreground
    # The desktop app runs the gateway: the CLI refuses to restart it until the
    # app has quit, so the staged notice must say so.
    desktop_app = check.desktop_app

    live = await _live_worktree_path()
    same_as_running = live is not None and await _off(
        subprocess_executor(), service._same_path, str(real), live
    )
    if undo and (live is None or same_as_running):
        return {
            "ok": False,
            "code": "undo_not_ready",
            "error": (
                "Undo is available only after the cutover has completed and "
                "the new checkout is running"
            ),
        }
    if expected_staged is not None and not same_as_running:
        # A request carrying expected_staged is a CANCEL: it re-pins the
        # checkout the operator saw as live. If the live checkout moved since
        # the dialog (a cutover landed and re-staged in between), the request
        # names a checkout that is not the running one — falling through to the
        # cutover path below would restart the gateway into it, the
        # destructive opposite of a cancel. Refuse instead.
        live_name = Path(live).name if live else "an unknown checkout"
        return {
            "ok": False,
            "code": "stage_changed",
            "error": (
                "the live checkout changed while you were confirming: "
                f"{live_name} is running now, not {real.name} — refresh the "
                "fleet and retry"
            ),
        }
    if _RESTORE_RESTART_PENDING and not await _off(subprocess_executor(), live_target.is_pinned):
        # A Restore cleared the pointer and waits on a manual restart, which would boot
        # the installed build. Making the checkout this process executes live takes that
        # back. Judged by the process itself, not the fleet's display lookup, which can
        # name a service definition's checkout once the pointer is cleared.
        running = await _off(subprocess_executor(), service._running_checkout)
        if running is not None and await _off(
            subprocess_executor(), service._same_path, str(real), str(running)
        ):
            if expected_staged is not None:
                # A cancel confirmed against a stage; a Restore has replaced it since.
                return {
                    "ok": False,
                    "code": "stage_changed",
                    "error": (
                        "the staged cutover changed while you were confirming: a "
                        "restore of the installed build replaced it — refresh the fleet "
                        "and retry"
                    ),
                }
            return await _take_back_restore(real, dry_run=dry_run)
    if same_as_running and await _off(subprocess_executor(), service._staged_target) is None:
        # Nothing staged: pointing at the checkout already running is a no-op on
        # EVERY host. This guard sits before the cancel below so that a drivable
        # host cannot turn a harmless repeat click into a real gateway restart by
        # falling through to the cutover path.
        return {
            "ok": False,
            "code": "already_live",
            "error": f"{real.name} is already the live gateway",
        }
    if same_as_running and not can_restart:
        # Pointing at the checkout already running is normally a no-op — EXCEPT
        # while a cutover is staged, where it is the operator cancelling it. The
        # pointer names a different checkout than the running image, so re-pinning
        # the running one is exactly "stay on what is running", and it is the only
        # cancel a non-drivable host can offer: without this the operator's only
        # routes are to complete the cutover into the wrong code and reverse it
        # (two manual restarts) or to hand-delete a keystone-fenced file the
        # product never names.
        #
        # Deliberately limited to hosts this app cannot drive. A drivable host
        # also stages a service DEFINITION naming the staged checkout, and this
        # shortcut only touches the pointer — so the definition would keep naming
        # a checkout nobody intends to run. Once that checkout is pruned the unit
        # fails to start before it ever reads the pointer, turning a recoverable
        # mis-stage into a gateway that will not boot. A drivable host therefore
        # falls through to the full cutover below, which restages the definition
        # and the pointer together and restarts.
        pending_target = await _off(subprocess_executor(), service._staged_target)
        if pending_target is None:
            # Defensive re-read: the check above and this one straddle no await,
            # but keeping it means the cancel never builds a plan around a stage
            # that has since disappeared.
            return {
                "ok": False,
                "code": "already_live",
                "error": f"{real.name} is already the live gateway",
            }
        cancel_plan = {
            "action": "cancel_staged_cutover",
            "staged_target": pending_target,
            "keeps_live_target": str(real),
            "pointer_path": str(await _off(subprocess_executor(), live_target.pointer_path)),
            "restart": "not needed",
        }
        # Deleting the pointer IS a mutation, so it owes the same two duties as
        # the cutover below: never act under ``dry_run``, and never touch the
        # pointer outside the single-flight lock.
        if dry_run:
            return {"ok": True, "dry_run": True, "plan": cancel_plan}
        if _MAKE_LIVE_LOCK.locked():
            return {
                "ok": False,
                "code": "busy",
                "error": "another make-live cutover is in progress",
            }
        async with _MAKE_LIVE_LOCK:
            if _MAKE_LIVE_COMMITTED:
                return {
                    "ok": False,
                    "code": "restart_pending",
                    "error": (
                        "a cutover has been scheduled; the gateway is restarting — "
                        "retry after it comes back"
                    ),
                }
            restarting = restart_pending.cutover_refusal()
            if restarting is not None:
                return restarting
            if leases.removal_in_progress():
                # Granted between the wrapper's check and this lock; none can be
                # granted from here on, so the refusal is complete.
                return {
                    "ok": False,
                    "code": "busy",
                    "error": "a worktree removal is in progress — retry once it has completed",
                }
            # Re-read under the lock: the awaits above mean the stage may have
            # been completed or re-pointed since the entry check, and cancelling
            # a stage that is already gone would delete a pointer someone else
            # just wrote.
            pending_now = await _off(subprocess_executor(), service._staged_target)
            if pending_now is None:
                return {
                    "ok": False,
                    "code": "already_live",
                    "error": f"{real.name} is already the live gateway",
                }
            if expected_staged is not None and not await _off(
                subprocess_executor(),
                service._same_path,
                expected_staged,
                pending_now,
            ):
                # The stage moved between the entry check and the lock: this
                # cancel was confirmed against a different target, so acting
                # would discard a stage the operator never saw.
                return {
                    "ok": False,
                    "code": "stage_changed",
                    "error": (
                        "the staged cutover changed while you were confirming: "
                        f"{Path(pending_now).name} is staged now, not "
                        f"{Path(expected_staged).name} — refresh the fleet and retry"
                    ),
                }
            # Re-pin the RUNNING checkout rather than deleting the pointer.
            # Deleting only means "stay here" when the running image is the
            # installed build; if this checkout was itself selected by an earlier
            # cutover, the pointer is the only record of that choice, so removing
            # it would silently demote the operator back to the installed build
            # on the next restart — the opposite of the cancel they asked for.
            # Writing is idempotent when the pointer already named it.
            loop = asyncio.get_running_loop()
            try:
                prior_pointer = await loop.run_in_executor(
                    subprocess_executor(), live_target.snapshot
                )
            except (OSError, ValueError) as exc:
                return {
                    "ok": False,
                    "code": "write_failed",
                    "error": (
                        "refusing to cancel the staged cutover: the staged pointer "
                        "exists but could not be read, so a failed cancel could not "
                        f"be rolled back: {redact(str(exc))}"
                    ),
                }
            try:
                await loop.run_in_executor(subprocess_executor(), live_target.write_target, real)
                # The pointer is pinned again, so no restore waits on a restart.
                _RESTORE_RESTART_PENDING = False
            except (live_target.InvalidTarget, OSError) as exc:
                # InvalidTarget refuses before anything is written. OSError can
                # arrive AFTER the pointer has been replaced, because
                # write_target re-applies the owner-only mode as its last step —
                # so a failure there would otherwise leave a code-execution input
                # in place with inherited permissions while this call reported
                # failure. Roll the pointer back so the cancel is all-or-nothing,
                # and only when there was one: restore(None) UNPINS (publishes the
                # absent-equivalent stub), which is the demotion this branch
                # exists to avoid.
                rolled_back = True
                if prior_pointer is not None:
                    rolled_back = await loop.run_in_executor(
                        subprocess_executor(), live_target.restore, prior_pointer
                    )
                detail = (
                    ""
                    if rolled_back
                    else (
                        " The rollback also failed, so the pointer may name the "
                        "running checkout without owner-only permissions — check it "
                        "before the next restart."
                    )
                )
                return {
                    "ok": False,
                    "code": "write_failed",
                    "error": (
                        "refusing to cancel the staged cutover: the running "
                        "checkout could not be re-pinned as the live target: "
                        f"{redact(str(exc))}.{detail}"
                    ),
                }
            _LIVE_WORKTREE = None
            _LIVE_CHECK_AT = 0.0
            return {
                "ok": True,
                "cancelled": True,
                "target": str(real),
                "plan": cancel_plan,
                "notice": (
                    f"Staged cutover cancelled. {real.name} stays the live "
                    f"target and no restart is needed."
                ),
            }
    if same_as_running:
        # Drivable host with a stage pending. The pointer-only cancel above is
        # unsafe here (it would leave the service definition naming the staged
        # checkout), but falling through to the full cutover would bounce a live
        # gateway carrying real sessions in response to a request that reads as
        # "keep running what is already running". Refuse and name both real
        # exits instead: surprising an operator in the destructive direction is
        # worse than doing nothing.
        pending = await _off(subprocess_executor(), service._staged_target)
        pending_name = Path(pending).name if pending else "another checkout"
        return {
            "ok": False,
            "code": "staged_cutover_pending",
            "error": (
                f"a cutover to {pending_name} is already staged. This host's gateway "
                f"can be restarted from here, so cancelling by re-pointing here would leave "
                f"the service definition naming {pending_name}. Make {pending_name} "
                f"live to complete the cutover, or restart the gateway to apply it."
            ),
        }

    # Set when the manual command would restart another gateway, so no cutover may end
    # by naming it. Placed after the cancel above, which touches only this gateway's own
    # pointer. The foreground restart names this gateway's port, so it is still tried.
    not_ours: dict | None = None
    if not can_restart and await service._manual_restart_hits_another_gateway(unit_status):
        code = backends.STATUS_NOT_LIVE_GATEWAY
        error = await _off(subprocess_executor(), _plan._make_live_status_error, code)
        not_ours = {"ok": False, "code": code, "error": error}
        if foreground is None:
            return not_ours

    # The checkout's own venv entry point, the one ``live_target.validate`` and the
    # gateway's re-exec use: ``.venv/Scripts/kirocrew.exe`` on Windows.
    kcbin = live_target.target_bin(real)
    kcbin_rel = kcbin.relative_to(real).as_posix()
    dist_index = real / "src" / "kiro_crew" / "static" / "dist" / "index.html"

    def _validate_artifacts_sync() -> tuple[str, str] | None:
        """Check the CLI binary and built dist on the executor thread.

        Returns ``(code, error)`` when a required artifact is absent or
        non-executable, ``None`` when both are present and the binary is
        executable.  Running off the event loop prevents a slow or
        network-backed filesystem from stalling all gateway requests.
        """
        if not kcbin.is_file():
            return (
                "missing_venv",
                f"{real.name} has no {kcbin_rel} — provision it first before making it live",
            )
        # A present-but-non-executable binary is worse than a missing one: the
        # drop-in gets written and the old gateway is stopped, but the
        # replacement can never start (systemd ExecStart requires +x) — leaving
        # NO gateway running.  Gate on the exec bit with a DISTINCT, actionable
        # code.
        if not os.access(kcbin, os.X_OK):
            return (
                "venv_not_executable",
                (
                    f"{real.name} has a non-executable {kcbin_rel} — run "
                    "`chmod +x` on it or provision the worktree again before making "
                    "it live (a non-executable binary stops the live gateway but "
                    "cannot start the replacement, leaving no gateway running)"
                ),
            )
        if not dist_index.is_file():
            return (
                "missing_dist",
                (
                    f"{real.name} has no built dashboard "
                    "(src/kiro_crew/static/dist/index.html) — build it "
                    "first; cutover without a built dist serves a broken dashboard"
                ),
            )
        return None

    # Early probe: surface an obvious missing-artifact error before reaching
    # the plan or the lock.  Not authoritative — a concurrent provision or
    # rebuild can change these artifacts between this check and the cutover
    # lock below.  The authoritative re-validation happens inside the lock.
    _loop = asyncio.get_running_loop()
    artifact_err = await _loop.run_in_executor(subprocess_executor(), _validate_artifacts_sync)
    if artifact_err is not None:
        code, msg = artifact_err
        return {"ok": False, "code": code, "error": msg}

    def _plan_sync() -> dict:
        # validate() stats the target; keep it off the loop with the other probes.
        return _plan._make_live_plan(
            real, kcbin, svc=svc if can_restart else None, foreground=foreground
        )

    try:
        plan = await _off(subprocess_executor(), _plan_sync)
    except live_target.InvalidTarget as exc:
        return {
            "ok": False,
            "code": "unsafe_path",
            "error": (
                "refusing make-live: the worktree path cannot be used as a live "
                f"target: {redact(str(exc))}"
            ),
        }
    except backends._UnsafeTargetValue as exc:
        return {
            "ok": False,
            "code": "unsafe_path",
            "error": (
                "refusing make-live: the worktree path is not safely representable "
                "in a service definition (a control character, a leading or "
                "trailing space, or a trailing backslash): "
                f"{redact(str(exc))}"
            ),
        }
    plan["target"] = str(real)
    if dry_run:
        return {"ok": True, "dry_run": True, "plan": plan}

    # Serialize the mutation sequence: two concurrent cutovers racing on the
    # shared drop-in (snapshot -> write -> reload -> restart -> rollback) could
    # have one request's rollback restore/delete the OTHER's successful
    # override, restarting into the wrong worktree. Fail fast with ``busy`` on
    # contention rather than queueing — a queued cutover would apply a stale
    # target after the winner already restarted the gateway. The check and the
    # acquire are atomic here (no ``await`` between them on the single-threaded
    # event loop), so the busy response cannot itself race the lock.
    if _MAKE_LIVE_LOCK.locked():
        return {"ok": False, "code": "busy", "error": "another make-live cutover is in progress"}
    async with _MAKE_LIVE_LOCK:
        # Re-check the committed latch now that we hold the lock. A request
        # that passed the entry check just before the WINNING cutover latched
        # (the entry check and the lock acquire are separated by awaits) would
        # otherwise fall through here and mutate the drop-in a second time while
        # the winner's restart is already tearing us down.
        if _MAKE_LIVE_COMMITTED:
            return {
                "ok": False,
                "code": "restart_pending",
                "error": (
                    "a cutover has been scheduled; the gateway is restarting — "
                    "retry after it comes back"
                ),
            }
        restarting = restart_pending.cutover_refusal()
        if restarting is not None:
            return restarting
        if leases.removal_in_progress():
            # Granted between the wrapper's check and this lock; none can be granted
            # from here on, so the refusal is complete.
            return {
                "ok": False,
                "code": "busy",
                "error": "a worktree removal is in progress — retry once it has completed",
            }
        # Re-validate artifacts inside the lock: a concurrent provision or
        # rebuild may have changed the binary or dist between the early probe
        # above and now.  The cutover commits the exact state on disk at this
        # moment, so these are the artifacts it actually stages.
        artifact_err = await _loop.run_in_executor(subprocess_executor(), _validate_artifacts_sync)
        if artifact_err is not None:
            code, msg = artifact_err
            return {"ok": False, "code": code, "error": msg}
        if undo and not await _off(subprocess_executor(), _plan._undo_binding_holds, real):
            return {
                "ok": False,
                "code": "undo_changed",
                "error": (
                    "Undo is no longer available because the previous live "
                    "checkout changed — refresh the fleet before retrying"
                ),
            }
        # Snapshot the prior live target BEFORE staging so a failed cutover can
        # be rolled back — a persisted pointer would otherwise silently activate
        # on the NEXT unrelated restart. Staging itself is atomic (temp file +
        # os.replace), so a partial write can never leave a truncated pointer
        # either.
        #
        # An UNREADABLE (as opposed to absent) prior pointer aborts here, before
        # anything is staged: restore interprets None as "there was nothing
        # here" and DELETES the pointer, so continuing would let a failed
        # restart destroy a live target we merely could not read.
        try:
            prior_content = await _off(subprocess_executor(), live_target.snapshot)
        except (OSError, ValueError) as exc:
            # ValueError covers an undecodable pointer: it exists, so rollback
            # cannot treat it as absent (that DELETES it), and the cutover is
            # refused rather than made unreversible.
            return {
                "ok": False,
                "code": "write_failed",
                "error": (
                    "refusing make-live: the current live target exists but "
                    f"could not be read, so a failed cutover could not be rolled "
                    f"back: {redact(str(exc))}"
                ),
            }
        # A drivable service may ALSO carry staging from an earlier cutover whose
        # definition names a worktree directly. Leaving that definition pinned to
        # a stale checkout is a live landmine: once that worktree is pruned the
        # unit's ExecStart binary is gone, the service fails EXEC on its next
        # start, and the pointer is never even read — no gateway comes up. So the
        # definition is restaged alongside the pointer whenever we can drive it,
        # keeping the two in agreement and the ExecStart binary always present.
        prior_definition: str | None = None
        if can_restart:
            assert svc is not None
            try:
                prior_definition = await _off(subprocess_executor(), svc.snapshot)
            except OSError as exc:
                return {
                    "ok": False,
                    "code": "write_failed",
                    "error": (
                        "refusing make-live: the current service definition exists "
                        "but could not be read, so a failed cutover could not be "
                        f"rolled back: {redact(str(exc))}"
                    ),
                }

        if can_restart and isinstance(svc, backends.LaunchdBackend):
            # The launcher about to be rewritten may be the installer's; keep it for
            # the restore, which cannot re-derive it from a checkout. A failed record
            # never blocks the cutover: the write also deletes any older record, so
            # the restore answers restore_no_installer_record and the owner
            # reinstalls by hand.
            try:
                await _off(
                    subprocess_executor(),
                    installer_launcher.record_first_cutover,
                    svc.live_program(),
                    prior_definition,
                )
            except OSError as exc:
                host_tools.logger.warning(
                    "make-live: the installed build's launchd launcher could not be "
                    "recorded (an older record is deleted when it can be), so a restore "
                    "will not be able to put it back: %s",
                    redact_log_via_context(str(exc)),
                )

        def _unwind_sync() -> bool:
            """Restore both staged surfaces. False when either did not land."""
            ok = live_target.restore(prior_content)
            if can_restart and svc is not None:
                ok = svc.rollback(prior_definition) and ok
            return ok

        async def _unwind() -> bool:
            # Both halves block: restore() ends in restrict_to_owner, which
            # rewrites a DACL on Windows, and svc.rollback() rewrites the service
            # definition. Offload them for the same reason the write below is
            # offloaded — an unwind must not stall every other gateway request for
            # the duration of blocking filesystem work.
            return await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), _unwind_sync
            )

        try:
            # write_target ends in restrict_to_owner, which rewrites a DACL
            # on Windows. Run it off the loop so a cutover cannot stall every
            # other gateway request for the duration of that subprocess.
            loop = asyncio.get_running_loop()

            def _write_pointer_sync() -> Path:
                previous = None
                if not undo and live is not None:
                    try:
                        previous = live_target.validate(live)
                    except live_target.InvalidTarget:
                        # A cutover remains available when the running checkout
                        # is not itself provisioned enough to be a safe Undo
                        # destination. The pointer simply carries no history.
                        pass
                return live_target.write_target(
                    real,
                    previous_checkout=previous,
                )

            await loop.run_in_executor(subprocess_executor(), _write_pointer_sync)
        except live_target.InvalidTarget as exc:
            return {"ok": False, "code": "unsafe_path", "error": redact(str(exc))}
        except OSError as exc:
            return {
                "ok": False,
                "code": "write_failed",
                "rolled_back": await _unwind(),
                "error": redact(str(exc)),
            }

        # Nothing MANAGED bounces the gateway on this host. When the foreground
        # last resort is usable it finishes the cutover below; otherwise the
        # cutover is STAGED and the operator finishes it — reported as a success
        # with the exact command, not a failure: the pointer is written and
        # correct, and the next start of the gateway — however it happens —
        # comes up on the new target. The staged-only outcome is deliberately
        # NOT latched as committed: no restart is pending, so a subsequent
        # cutover to a different worktree must stay allowed.
        if not can_restart:
            _LIVE_WORKTREE = None
            _LIVE_CHECK_AT = 0.0
            if foreground is not None:
                # Capture identity BEFORE establishing the restart, mirroring
                # the drivable path: the detached bounce can tear this process
                # down at any moment after the spawn.
                start_id = await foreground.start_id()
                restarted, fg_err = await foreground.restart_detached()
                if restarted:
                    # A restart IS pending now — latch exactly as the drivable
                    # path does, so no further cutover mutates the pointer
                    # while the detached `kirocrew restart` is acting on it.
                    _MAKE_LIVE_COMMITTED = True
                    # Pinned again and succeeded: no restore waits on a restart. A
                    # cutover that fails unwinds to the old pointer and keeps it.
                    _RESTORE_RESTART_PENDING = False
                    return {
                        "ok": True,
                        "cutover": True,
                        "target": str(real),
                        "plan": plan,
                        "start_id": start_id,
                    }
                if not_ours is not None:
                    # No command could finish this stage, so it does not stay.
                    return {**not_ours, "rolled_back": await _unwind()}
                # FAIL SAFE: the spawn was never established, so nothing has
                # been signalled and the gateway is untouched. The pointer
                # stays staged (it is written and correct) and the operator
                # gets the exact status-quo advisory. Rolling the pointer back
                # here would be strictly worse: it would turn "finish with one
                # command" into "start over".
                host_tools.logger.warning(
                    "foreground restart could not be established (%s); "
                    "falling back to the manual-restart advisory",
                    fg_err,
                )
                plan = {
                    **plan,
                    "restart": "manual",
                    "manual_restart": _plan._manual_restart_command(),
                }
            # The notice names the live unit, which a stat picks: render it off the loop.
            notice = await backends._off_loop(
                lambda: _plan._staged_notice(real.name, unit_status, desktop_app=desktop_app)
            )
            _RESTORE_RESTART_PENDING = False
            return {
                "ok": True,
                "cutover": True,
                "staged_only": True,
                "target": str(real),
                "plan": plan,
                "manual_restart": _plan._manual_restart_command(),
                "notice": notice,
            }
        assert svc is not None  # can_restart implies a backend

        staged, code, err = await svc.stage(real, kcbin)
        if not staged:
            rolled_back = await _unwind()
            # Re-read definitions so the loaded config matches the restored disk
            # state rather than the rejected override.
            await svc.reload()
            return {
                "ok": False,
                "code": code,
                "rolled_back": rolled_back,
                "error": redact(err),
            }

        # The restart tears down THIS gateway, so it is handed
        # to the service manager to perform (systemd-run on Linux, launchd's
        # stop/relaunch transaction on macOS) so it survives our own death. Capture the
        # pre-restart identity FIRST so the dashboard reuses the same handshake
        # it uses for restart-gateway (wait for a DIFFERENT start id, not "a 200
        # came back") -- a cutover is just a restart into different code, so it
        # has the identical early-200 hazard. None-safe (see service._gateway_start_id).
        start_id = await service._gateway_start_id()
        restarted, err = await svc.restart_detached()
        if not restarted:
            rolled_back = await _unwind()
            await svc.reload()
            return {
                "ok": False,
                "code": "restart_failed",
                "rolled_back": rolled_back,
                "error": redact(err),
            }

        # COMMITTED: the restart is scheduled (the call returns before it
        # lands). Latch process-locally BEFORE returning so no further cutover
        # can mutate the live target while the restart is pending — the fresh
        # process the restart spawns starts with this clear.
        _MAKE_LIVE_COMMITTED = True
        _RESTORE_RESTART_PENDING = False

        # Invalidate the live-worktree cache so the next fleet poll re-resolves
        # the live checkout.
        _LIVE_WORKTREE = None
        _LIVE_CHECK_AT = 0.0

        return {
            "ok": True,
            "cutover": True,
            "target": str(real),
            "plan": plan,
            "start_id": start_id,
        }


__all__ = (
    "PointerProvider",
    "PointerState",
    "PointerUnavailable",
    "acquire_removal_lease",
    "install_pointer_provider",
    "make_live",
    "pointer_state",
    "running_in_backend",
)
