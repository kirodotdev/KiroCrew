"""Dev Fleet's view of the gateway's live-target cutover.

The cutover itself is core's (:mod:`kiro_crew.gateway_cutover`): the single-flight
cutover and its restart, the committed latch, staged cancel, undo, the pointer state
and the removal-lease registry. This module is their facade for Dev Fleet: every name
is reached through it as ``live.<name>`` (``server.py`` re-exports ``__all__``), a read
is served by the core module that binds the name, and a write -- ``monkeypatch.setattr``,
``mock.patch`` -- reaches every module holding it (:mod:`kiro_crew._facade_mirror`).

Two processes share it, and the split between them is the security boundary:

* The **gateway process** owns the live-target pointer (``service/live_target.py``).
  The cutover and the restart run THERE, behind Dev Fleet's in-gateway routes
  (``gateway_routes.py``), authorised by the dashboard owner's own request.
* The **sandboxed backend** (``server.py``) never touches the pointer file: the OS
  mask over ``live_target.json`` applies to it and to every child it spawns. It reads
  the pointer state through the gateway instead, by the provider ``server.main``
  installs (``install_pointer_provider``), and holds a removal lease through it by the
  client it installs here (:func:`install_removal_lease_client`).

What stays here is Dev Fleet's own: the backend's end of the removal lease
(:func:`removal_lease`), the pod-start reservation, the reason the fleet view gives
for a service it cannot drive, and :func:`_make_live`, the cutover with Dev Fleet's
own target check (a worktree the fleet discovered of the checkout it manages).
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib as _importlib
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, AsyncIterator, Awaitable, Callable, Iterator

from kiro_crew import _facade_mirror

# ``runtime`` is part of this facade's surface (``live.runtime``), so it stays bound here.
from kiro_crew.apps.builtins.dev_fleet import gateway_service, repository, runtime  # noqa: F401
from kiro_crew.gateway_cutover import cutover as _cutover
from kiro_crew.gateway_cutover import leases as _leases
from kiro_crew.gateway_cutover import plan as _plan
from kiro_crew.gateway_cutover import service as _service
from kiro_crew.service import gateway_backends as _backends

#: The backend's end of the lease — three awaitables installed by ``server.main``
#: alongside the pointer provider: ``acquire(path) -> token | None``,
#: ``renew(token) -> bool``, ``release(token) -> None``. ``None`` in the gateway, where
#: core's registry (``gateway_cutover.leases``) is called directly.
RemovalLeaseClient = tuple[
    Callable[[str], Awaitable[str | None]],
    Callable[[str], Awaitable[bool]],
    Callable[[str], Awaitable[None]],
]
_REMOVAL_LEASE_CLIENT: RemovalLeaseClient | None = None


def install_removal_lease_client(client: RemovalLeaseClient | None) -> None:
    global _REMOVAL_LEASE_CLIENT
    _REMOVAL_LEASE_CLIENT = client


async def _local_acquire(path: str) -> str | None:
    # Same process as the cutover: the caller holds ``_MAKE_LIVE_LOCK`` (see
    # ``worktree_ops``), which is itself the exclusion — the lease is recorded so
    # ``removal_in_progress`` answers, not to re-arbitrate against that lock.
    return _cutover.acquire_removal_lease(path, check_cutover=False)


async def _local_renew(token: str) -> bool:
    return _leases.renew_removal_lease(token)


async def _local_release(token: str) -> None:
    _leases.release_removal_lease(token)


@contextlib.contextmanager
def pod_start_reservation(path: str) -> Iterator[bool]:
    """Hold the checkout at *path* against removal leases while a pod start runs.

    Yields whether the start may go ahead. In the gateway (no lease client installed)
    it yields ``False`` while a removal lease names *path*, live or lapsed inside its
    grace barrier; otherwise it records the start in ``_POD_STARTS`` until the block
    exits, and :func:`acquire_removal_lease` refuses a removal of that worktree in the
    meantime. The check and the record are adjacent with no await between them, on the
    loop that also serves the lease routes.

    In the backend (a lease client is installed) the pod start and every removal already
    take ``worktree_ops._wt_lock``, so this yields ``True`` and records nothing.
    """
    if _REMOVAL_LEASE_CLIENT is not None:
        yield True
        return
    if _leases._lease_names(path):
        yield False
        return
    key = _leases._worktree_key(path)
    _leases._POD_STARTS[key] = _leases._POD_STARTS.get(key, 0) + 1
    try:
        yield True
    finally:
        remaining = _leases._POD_STARTS.get(key, 0) - 1
        if remaining > 0:
            _leases._POD_STARTS[key] = remaining
        else:
            _leases._POD_STARTS.pop(key, None)


@contextlib.asynccontextmanager
async def removal_lease(path: str) -> AsyncIterator[_leases.LeaseOutcome]:
    """Hold a renewed removal lease on *path* for the block; yields the outcome.

    In the backend the lease is taken, heartbeated and released through the gateway
    broker; a broker outage at acquisition yields a refusal with cause
    ``"unavailable"`` and a declined acquisition one with cause ``"busy"`` (the removal
    then refuses — it cannot prove no cutover is in flight). In the gateway it is the
    local registry. Callers that cannot wrap a long block in ``try`` test the outcome
    and return their own refusal.

    While the block runs, a heartbeat task renews the lease every
    :data:`_REMOVAL_LEASE_RENEW_SECS`, so it cannot lapse during a long removal
    (pod shutdown, ``_GIT_MUTATION_LOCK`` queueing, the git mutation itself). If a
    renewal is REFUSED — the gateway restarted and forgot the lease, or the token was
    released — the heartbeat records the loss and stops; the block is not cancelled
    from outside, because the git mutation inside it runs uninterruptibly by design and
    an exception delivered mid-``git worktree remove`` would be the corruption this lock
    exists to prevent. Callers that must not START a mutation after a loss check
    :func:`removal_lease_lost` at their mutation boundary.
    """
    acquire, renew, release = (
        _REMOVAL_LEASE_CLIENT
        if _REMOVAL_LEASE_CLIENT is not None
        else (_local_acquire, _local_renew, _local_release)
    )
    try:
        token = await acquire(path)
    except _cutover.PointerUnavailable:
        yield _leases.LeaseOutcome(False, "unavailable")
        return
    if token is None:
        yield _leases.LeaseOutcome(False, "busy")
        return
    lost = asyncio.Event()
    last_ok = time.monotonic()

    async def _heartbeat() -> None:
        nonlocal last_ok
        while True:
            await asyncio.sleep(_leases._REMOVAL_LEASE_RENEW_SECS)
            try:
                ok = await renew(token)
            except _cutover.PointerUnavailable:
                # Transient while the lease still has TTL left. But a gateway that has
                # been unreachable for a whole TTL has let the lease lapse (the grace
                # barrier still holds there) — the holder must treat that as lost too,
                # or an outage would leave it believing in a lease the gateway has dropped.
                if time.monotonic() - last_ok >= _leases._REMOVAL_LEASE_TTL_SECS:
                    lost.set()
                    return
                continue
            if not ok:
                lost.set()
                return
            last_ok = time.monotonic()

    async def _confirm() -> bool:
        """An explicit renewal NOW: the proof a mutation boundary needs."""
        if lost.is_set():
            return False
        try:
            ok = await renew(token)
        except _cutover.PointerUnavailable:
            ok = False
        if not ok:
            lost.set()
        return ok

    beat = asyncio.create_task(_heartbeat())
    _leases._LEASE_LOSS_EVENTS[path] = lost
    _leases._LEASE_CONFIRMS[path] = _confirm
    try:
        yield _leases.LeaseOutcome(True)
    finally:
        _leases._LEASE_LOSS_EVENTS.pop(path, None)
        _leases._LEASE_CONFIRMS.pop(path, None)
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
        try:
            await release(token)
        except _cutover.PointerUnavailable:
            # The lease expires on its own; the gateway is the one that vanished.
            pass


async def _gateway_service_reason() -> str | None:
    """Human-readable reason the gateway service cannot be driven, or ``None``.

    Reuses the make-live eligibility codes so one probe explains both controls.
    The live-checkout hint is appended for the case that motivated this field:
    on a packaged desktop app the gateway runs from inside the bundle, so even a
    successful restart would not pick up a Pull+Build of the main checkout — and
    the previous UI said nothing at all.
    """
    if await _service._gateway_service_active():
        return None
    status = await _service._live_user_unit_status()
    # The message names the live unit, which a stat picks: render it off the loop.
    reason = await _backends._off_loop(_plan._make_live_status_error, status)
    if status in {"no_agent", "no_user_unit"}:
        # The pointer read goes through the broker in the backend. An outage there
        # is "unknown", not "no worktree": the hint below is advisory, and raising
        # out of a payload field would collapse the whole fleet view to an error
        # when the rows themselves are fine.
        try:
            unknown_worktree = await _cutover._live_worktree_path() is None
        except _cutover.PointerUnavailable:
            unknown_worktree = False
        if unknown_worktree:
            reason += (
                ". The running gateway does not belong to any known worktree, so "
                "restarting it would not apply a Pull+Build of the main checkout"
            )
    return reason


async def _fleet_target(path: str) -> tuple[Path | None, str, str]:
    """Dev Fleet's target check: a worktree the fleet discovered, by path.

    ``repository._find_worktree_by_path`` resolves *path* against the ``git worktree
    list`` the gateway runs for Dev Fleet's main checkout, so the caller's path is only
    ever a selector of the fleet's own set.
    """
    found, err = await repository._find_worktree_by_path(path)
    if found is None:
        return None, "unknown_path", err or f"path is not a known worktree: {path!r}"
    return Path(found["path"]), "", ""


async def _make_live(
    path: str,
    dry_run: bool = False,
    expected_staged: str | None = None,
    *,
    undo: bool = False,
) -> dict:
    """Repoint the live gateway at *path*, one of the fleet's own worktrees.

    Core's cutover (``gateway_cutover.cutover.make_live``) with Dev Fleet's target
    check: refused ``wrong_process`` in the backend, ``busy`` while a removal lease is
    live, and otherwise validated, staged and restarted there.
    """
    return await _cutover.make_live(
        path, dry_run, expected_staged, undo=undo, target_check=_fleet_target
    )


__all__ = (
    "PointerProvider",
    "LeaseOutcome",
    "PointerState",
    "PointerUnavailable",
    "RemovalLeaseClient",
    "_GATEWAY_SERVICE_ACTIVE",
    "_GATEWAY_SERVICE_CHECK_AT",
    "_GATEWAY_SERVICE_TTL",
    "_LIVE_CHECK_AT",
    "_LIVE_GATEWAY_LABEL",
    "_LIVE_GATEWAY_UNITS",
    "_LIVE_TTL",
    "_LIVE_WORKTREE",
    "_MAKE_LIVE_COMMITTED",
    "_MAKE_LIVE_LOCK",
    "_SD_CTRL_RE",
    "_SD_NEEDS_QUOTE_RE",
    "_UnsafeUnitValue",
    "_dropin_content",
    "_dropin_path",
    "_foreground_backend",
    "_foreground_eligible",
    "_gateway_backend",
    "_gateway_label",
    "_gateway_service_active",
    "_gateway_service_reason",
    "_gateway_start_id",
    "_gateway_unit_name",
    "_in_pod",
    "_launchd_live_worktree",
    "_live_gateway_unit",
    "_live_user_unit_status",
    "_live_worktree_path",
    "_make_live",
    "_make_live_inner",
    "_make_live_plan",
    "_make_live_status_error",
    "_manual_restart_command",
    "_own_checkout_path",
    "_restart_gateway",
    "_running_checkout",
    "_sd_value",
    "_settle_live_gateway_unit",
    "_staged_cancel_available",
    "_staged_cancel_available_local",
    "_staged_notice",
    "_staged_target",
    "_staged_target_resolved",
    "acquire_removal_lease",
    "confirm_removal_lease",
    "install_removal_lease_client",
    "pod_start_reservation",
    "release_removal_lease",
    "removal_lease_lost",
    "renew_removal_lease",
    "removal_in_progress",
    "removal_lease",
    "install_pointer_provider",
    "pointer_state",
)


# The state the cutover shares -- the pointer provider, the live-worktree cache, the
# cutover lock and latch, lease acquisition, the restart and the cutover itself -- is
# core's. New work goes to the core module of its responsibility:
#   ``host_tools`` -- the one spawn path every service-manager call takes
#   ``leases`` -- the removal-lease and checkout-start registries
#   ``service`` -- the checkout probes (own package, launchd program, running checkout,
#     staged target, the local staged-cancel check) and the live gateway as a service:
#     unit, backend, probes, drop-in
#   ``plan`` -- a cutover's dry-run plan, operator-facing text, and the undo binding
#   ``target`` -- the gateway's own check of a cutover target
#   ``cutover`` -- the pointer state, the cutover and the restart
# The service managers themselves are ``kiro_crew.service.gateway_backends``, reached as
# ``live.gateway_service``.

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.gateway_cutover.host_tools",
    "kiro_crew.gateway_cutover.leases",
    "kiro_crew.gateway_cutover.service",
    "kiro_crew.gateway_cutover.plan",
    "kiro_crew.gateway_cutover.target",
    "kiro_crew.gateway_cutover.cutover",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=()).served)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.gateway_cutover.cutover import (  # noqa: F401
        _LIVE_CHECK_AT,
        _LIVE_TTL,
        _LIVE_VERIFIED,
        _LIVE_WORKTREE,
        _MAKE_LIVE_COMMITTED,
        _MAKE_LIVE_LOCK,
        _POINTER_PROVIDER,
        PointerProvider,
        PointerState,
        PointerUnavailable,
        TargetCheck,
        _live_worktree_path,
        _make_live_inner,
        _restart_gateway,
        _service_live_worktree,
        _staged_cancel_available,
        _staged_target_resolved,
        acquire_removal_lease,
        install_pointer_provider,
        make_live,
        pointer_state,
        running_in_backend,
    )
    from kiro_crew.gateway_cutover.host_tools import (  # noqa: F401
        _remove,
        _text,
        logger,
        run_tool,
    )
    from kiro_crew.gateway_cutover.leases import (  # noqa: F401
        _LEASE_CONFIRMS,
        _LEASE_LOSS_EVENTS,
        _POD_STARTS,
        _REMOVAL_LEASE_GRACE_SECS,
        _REMOVAL_LEASE_MAX_OUTSTANDING,
        _REMOVAL_LEASE_RENEW_SECS,
        _REMOVAL_LEASE_TTL_SECS,
        _REMOVAL_LEASES,
        LeaseOutcome,
        _lease_names,
        _RemovalLease,
        _renewable_removal_lease,
        _sweep_removal_leases,
        _worktree_key,
        confirm_removal_lease,
        release_removal_lease,
        removal_in_progress,
        removal_lease_lost,
        renew_removal_lease,
    )
    from kiro_crew.gateway_cutover.plan import (  # noqa: F401
        _make_live_plan,
        _make_live_status_error,
        _manual_restart_command,
        _staged_notice,
        _undo_binding_holds,
    )
    from kiro_crew.gateway_cutover.service import (  # noqa: F401
        _CGROUP_WALK,
        _GATEWAY_SERVICE_ACTIVE,
        _GATEWAY_SERVICE_CHECK_AT,
        _GATEWAY_SERVICE_INFLIGHT,
        _GATEWAY_SERVICE_TTL,
        _GATEWAY_START_ID_CACHE,
        _GATEWAY_START_ID_INFLIGHT,
        _GATEWAY_START_ID_TTL,
        _LIVE_GATEWAY_LABEL,
        _LIVE_GATEWAY_UNIT_RUNNING,
        _LIVE_GATEWAY_UNITS,
        _PROC_READ_LIMIT,
        _SD_CTRL_RE,
        _SD_NEEDS_QUOTE_RE,
        _UNIT_RUNNING_STATES,
        _cached_gateway_start_id,
        _dropin_content,
        _dropin_path,
        _foreground_backend,
        _foreground_eligible,
        _gateway_backend,
        _gateway_label,
        _gateway_service_active,
        _gateway_service_probe,
        _gateway_start_id,
        _gateway_start_id_read,
        _gateway_unit_name,
        _in_pod,
        _joinable,
        _launchd_live_worktree,
        _live_gateway_unit,
        _live_user_unit_status,
        _own_checkout_path,
        _own_gateway_unit,
        _own_source_checkout,
        _parent_pid,
        _present_gateway_units,
        _read_cgroup,
        _running_checkout,
        _same_path,
        _sd_value,
        _service_checkout,
        _settle_gateway_unit,
        _settle_live_gateway_unit,
        _staged_cancel_available_local,
        _staged_target,
        _UnsafeUnitValue,
        _user_unit_dir,
        _user_unit_in_cgroup,
    )
    from kiro_crew.gateway_cutover.target import (  # noqa: F401
        _GIT_LOCATION_VARS,
        _GIT_TIMEOUT_SECS,
        PACKAGE_PARTS,
        _git_env,
        _is_link,
        _listed_worktrees,
        _match,
        _opened_directory,
        _owner_refusal,
        _package_refusal,
        _prepare_scan,
        _refuse,
        _syntax_refusal,
        _trusted_git,
        repository_of,
        verify_cutover_target,
    )

if TYPE_CHECKING:  # names it serves from outside the owner family, from their homes
    from kiro_crew import (  # noqa: F401
        git_config_hooks,
        platform_compat,
        sandbox,
    )
    from kiro_crew.executors import (  # noqa: F401
        subprocess_executor,
    )
    from kiro_crew.instances import (  # noqa: F401
        run_marker,
    )
    from kiro_crew.loop_lock import (  # noqa: F401
        LoopBoundLock,
    )
    from kiro_crew.sandbox import (  # noqa: F401
        create_subprocess_limited,
        sandboxed_spawn_argv_async,
    )
    from kiro_crew.security import (  # noqa: F401
        redact,
    )
    from kiro_crew.service import gateway_backends as backends  # noqa: F401
    from kiro_crew.service import live_target  # noqa: F401
