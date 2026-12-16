"""What Dev Fleet knows about the live gateway: its pointer, its service, its leases.

Dev Fleet does not repoint or restart the gateway itself. Make live, its staged
cancel and Switch back are Kiro Crew's ``POST /api/gateway/live-target/cutover``, and
Restart is Kiro Crew's ``POST /api/restart``, both called by the page with the owner's
own session. This module answers what the page shows around them, and holds the
backend's removal leases on Kiro Crew's lease route, which keep a cutover off a
worktree being removed.

Two processes share this module, and the split between them is the security
boundary this module exists to respect:

* The **gateway process** owns the live-target pointer, and Kiro Crew answers it at
  ``GET /api/gateway/live-target``. Dev Fleet's code in that process (its hook routes
  and agent verbs) reads no pointer state.
* The **sandboxed backend** (``server.py``) never touches the pointer file: the OS
  mask over ``live_target.json`` applies to it and to every child it spawns — a
  worktree's ``npm ci`` lifecycle scripts run in the backend's namespace, so any
  file the backend could write, a checkout under build could write too. The
  backend READS pointer state through Kiro Crew's route instead, via the provider
  installed by :func:`install_pointer_provider`.

Every pointer-derived read (:func:`pointer_state`, ``_live_worktree_path``,
``_staged_target_resolved``) therefore goes through that provider. A process with
none installed is refused with :class:`PointerUnavailable`; nothing here reads the
pointer file.

The gateway's service, whether a restart from the dashboard runs by itself and why
not, comes in the same answer (its ``service`` object, App Kit level 78): Kiro Crew
asks its own restart check, the one its cutover acts on, so nothing here probes a
service manager.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib as _importlib
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, AsyncIterator, Awaitable, Callable

from kiro_crew import _facade_mirror
from kiro_crew.apps.builtins.dev_fleet import _host
from kiro_crew.gateway_cutover.leases import (
    _LEASE_CONFIRMS,
    _LEASE_LOSS_EVENTS,
    _REMOVAL_LEASE_RENEW_SECS,
    _REMOVAL_LEASE_TTL_SECS,
    LeaseOutcome,
)
from kiro_crew.loop_lock import LoopBoundLock


@dataclass(frozen=True)
class GatewayService:
    """The ``service`` object of Kiro Crew's ``GET /api/gateway/live-target`` answer.

    ``manager`` is ``"systemd"``, ``"launchd"`` or ``"foreground"`` while a restart from
    the dashboard runs by itself, else ``None``, and ``active`` is whether one does.
    ``start_id`` is the running gateway's start identity (digits) or ``None``;
    ``reason`` is ``None`` while ``active``, else Kiro Crew's remedy for why a restart is
    manual; ``manual_restart_command`` is the command that finishes one by hand.
    """

    manager: str | None
    active: bool
    start_id: str | None
    reason: str | None
    manual_restart_command: str


@dataclass(frozen=True)
class PointerState:
    """What the live-target pointer says, resolved against the running gateway.

    The fields of Kiro Crew's ``GET /api/gateway/live-target`` answer. ``live`` is the
    checkout the gateway is RUNNING from (or ``None``), ``staged`` the pointer target
    when a cutover is written but not yet in effect, ``staged_cancel_available``
    whether the pointer-only cancel of that stage would be accepted on this host, and
    ``previous`` the pointer's validated one-level undo target or ``None``. One value
    object rather than four calls so the backend fetching it over the broker pays one
    round trip and cannot see a torn view.

    ``live_verified`` is False when ``live`` came from the pointer alone: the gateway
    runs from a packaged / site-packages install, so it cannot confirm the pointer's
    checkout is the code being executed. The fleet view shows that row as "live?"
    rather than "live".

    ``service`` is the answer's service object, or ``None`` when it carried none the
    broker could read: the service state is then unknown, which hides Restart.
    """

    live: str | None
    staged: str | None
    staged_cancel_available: bool
    previous: str | None = None
    live_verified: bool = True
    service: GatewayService | None = None


class PointerUnavailable(RuntimeError):
    """The pointer state could not be established (the broker did not answer).

    Raised — never swallowed into ``None`` — because ``None`` means "nothing is live /
    nothing is staged", and a prune that read that from a broker outage would delete
    the very worktree a cutover is staged on. Callers decide how to degrade: the
    fleet view reports the outage, destructive paths refuse.
    """


PointerProvider = Callable[[bool], Awaitable[PointerState]]

#: ``None`` in the gateway, which reads no pointer state; the backend installs its
#: broker client.
_POINTER_PROVIDER: PointerProvider | None = None


def install_pointer_provider(provider: PointerProvider | None) -> None:
    """Route every pointer-derived read through *provider* (``None`` refuses them).

    Called once by ``server.main()``, the one place that knows it is the sandboxed
    backend, with a client for Kiro Crew's ``GET /api/gateway/live-target``.
    """
    global _POINTER_PROVIDER
    _POINTER_PROVIDER = provider


async def pointer_state(*, fresh: bool = False) -> PointerState:
    """The pointer state, as Kiro Crew's ``GET /api/gateway/live-target`` answers it.

    Read through the provider ``server.main()`` installs in the backend; ``fresh``
    bypasses the display caches on both sides. With no provider installed (the
    gateway, which reads no pointer state) the read is refused as an outage: this
    process never answers it from the pointer file.
    """
    provider = _POINTER_PROVIDER
    if provider is None:
        raise PointerUnavailable(
            "no live-target provider in this process: only the Dev Fleet backend reads "
            "the pointer, through Kiro Crew's GET /api/gateway/live-target"
        )
    return await provider(fresh)


#: The backend's end of the lease: three awaitables installed by ``server.main``
#: alongside the pointer provider: ``acquire(path) -> token | None``,
#: ``renew(token) -> bool``, ``release(token) -> None``, each a call of Kiro Crew's lease
#: route. ``None`` in the gateway, which runs no removal.
RemovalLeaseClient = tuple[
    Callable[[str], Awaitable[str | None]],
    Callable[[str], Awaitable[bool]],
    Callable[[str], Awaitable[None]],
]
_REMOVAL_LEASE_CLIENT: RemovalLeaseClient | None = None


def install_removal_lease_client(client: RemovalLeaseClient | None) -> None:
    global _REMOVAL_LEASE_CLIENT
    _REMOVAL_LEASE_CLIENT = client


@contextlib.asynccontextmanager
async def pod_start_reservation(path: str) -> AsyncIterator[bool]:
    """Hold the checkout at *path* against removal leases while a pod start runs.

    Yields whether the start may go ahead. In the gateway (no lease client installed)
    an agent's pod start is held through the App Kit context
    (``ctx.checkout_start_reservation``, ``_host``): ``False`` while a removal lease
    names *path*, live or lapsed inside its grace barrier, or without this app's
    approved lease route entry; otherwise the start is recorded in the gateway's lease
    registry until the block exits, and a removal lease on that worktree is refused in
    the meantime.

    In the backend (a lease client is installed) the pod start and every removal already
    take ``worktree_ops._wt_lock``, so this yields ``True`` and records nothing.
    """
    if _REMOVAL_LEASE_CLIENT is not None:
        yield True
        return
    async with _host.checkout_start_reservation(path) as reserved:
        yield reserved


@contextlib.asynccontextmanager
async def removal_lease(path: str) -> AsyncIterator[LeaseOutcome]:
    """Hold a renewed removal lease on *path* for the block; yields the outcome.

    The lease is taken, heartbeated and released through the gateway broker; a broker
    outage at acquisition yields a refusal with cause ``"unavailable"`` and a declined
    acquisition one with cause ``"busy"`` (the removal then refuses — it cannot prove no
    cutover is in flight). A process with no lease client (the gateway, which runs no
    removal) is refused ``"unavailable"`` too. Callers that cannot wrap a long block in
    ``try`` test the outcome and return their own refusal.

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
    if _REMOVAL_LEASE_CLIENT is None:
        yield LeaseOutcome(False, "unavailable")
        return
    acquire, renew, release = _REMOVAL_LEASE_CLIENT
    try:
        token = await acquire(path)
    except PointerUnavailable:
        yield LeaseOutcome(False, "unavailable")
        return
    if token is None:
        yield LeaseOutcome(False, "busy")
        return
    lost = asyncio.Event()
    last_ok = time.monotonic()

    async def _heartbeat() -> None:
        nonlocal last_ok
        while True:
            await asyncio.sleep(_REMOVAL_LEASE_RENEW_SECS)
            try:
                ok = await renew(token)
            except PointerUnavailable:
                # Transient while the lease still has TTL left. But a gateway that has
                # been unreachable for a whole TTL has let the lease lapse (the grace
                # barrier still holds there) — the holder must treat that as lost too,
                # or an outage would leave it believing in a lease the gateway has dropped.
                if time.monotonic() - last_ok >= _REMOVAL_LEASE_TTL_SECS:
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
        except PointerUnavailable:
            ok = False
        if not ok:
            lost.set()
        return ok

    beat = asyncio.create_task(_heartbeat())
    _LEASE_LOSS_EVENTS[path] = lost
    _LEASE_CONFIRMS[path] = _confirm
    try:
        yield LeaseOutcome(True)
    finally:
        _LEASE_LOSS_EVENTS.pop(path, None)
        _LEASE_CONFIRMS.pop(path, None)
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
        try:
            await release(token)
        except PointerUnavailable:
            # The lease expires on its own; the gateway is the one that vanished.
            pass


async def _staged_target_resolved() -> str | None:
    """The staged cutover target :func:`pointer_state` names, or ``None``."""
    return (await pointer_state()).staged


async def _live_worktree_path(*, fresh: bool = False) -> str | None:
    """The checkout the live gateway is RUNNING from, as :func:`pointer_state` names it.

    ``fresh=True`` bypasses the display cache -- destructive callers
    (worktree removal) must never authorize against a stale answer: the
    gateway can switch checkouts within the TTL window.
    """
    return (await pointer_state(fresh=fresh)).live


# --- the gateway's service, as the pointer read reports it ---

# Serialises this process's worktree removals: ``worktree_ops_removal`` holds it from
# the protection re-check through ``git worktree remove``.
_MAKE_LIVE_LOCK = LoopBoundLock()

#: The reason shown while the pointer read, and with it the service object, could not
#: be read: whether a restart would run by itself is then unknown.
_SERVICE_UNKNOWN_REASON = (
    "the gateway's service state could not be read, so Dev Fleet cannot restart it for you"
)
#: Appended to a manual reason while the pointer names no live worktree.
_UNKNOWN_WORKTREE_HINT = (
    ". The running gateway does not belong to any known worktree, so "
    "restarting it would not apply a Pull+Build of the main checkout"
)


def _gateway_service_active(pointer: PointerState | None) -> bool:
    """Whether a restart from the dashboard runs by itself, per *pointer*'s service.

    ``None`` (the pointer read failed) and a service object the broker could not read
    are both "unknown", which is not active.
    """
    return pointer is not None and pointer.service is not None and pointer.service.active


def _gateway_service_reason(pointer: PointerState | None) -> str | None:
    """Human-readable reason a restart from the dashboard is manual, or ``None``.

    *pointer* is the one snapshot the fleet view reads, ``None`` when that read failed.
    The reason is Kiro Crew's own, from the service object. The live-checkout hint is
    appended while the pointer names no live worktree, the case that motivated this
    field: on a packaged desktop app the gateway runs from inside the bundle, so even a
    successful restart would not pick up a Pull+Build of the main checkout. An outage
    is "unknown", not "no worktree", so it gets no hint.
    """
    if _gateway_service_active(pointer):
        return None
    if pointer is None or pointer.service is None:
        return _SERVICE_UNKNOWN_REASON
    reason = pointer.service.reason or _SERVICE_UNKNOWN_REASON
    if pointer.live is None:
        reason += _UNKNOWN_WORKTREE_HINT
    return reason


def _manual_restart_command(pointer: PointerState | None) -> str | None:
    """The command that finishes a restart by hand, as Kiro Crew names it, or ``None``."""
    if pointer is None or pointer.service is None:
        return None
    return pointer.service.manual_restart_command


async def _gateway_start_id() -> str | None:
    """The live gateway's start identity, from the pointer read, or ``None``.

    Read from the broker's cached answer, never ``fresh``: a restart's successor reaps
    every app backend, so the backend that answers after one starts with no cache and
    reads the new identity, while the old one can only report the old identity, which
    the page reads as "not back yet". An outage, or no identity, is ``None``.
    """
    try:
        pointer = await pointer_state()
    except PointerUnavailable:
        return None
    return None if pointer.service is None else pointer.service.start_id


__all__ = (
    "GatewayService",
    "PointerProvider",
    "LeaseOutcome",
    "PointerState",
    "PointerUnavailable",
    "RemovalLeaseClient",
    "_MAKE_LIVE_LOCK",
    "_gateway_service_active",
    "_gateway_service_reason",
    "_gateway_start_id",
    "_live_worktree_path",
    "_manual_restart_command",
    "_own_checkout_path",
    "_staged_target_resolved",
    "confirm_removal_lease",
    "install_removal_lease_client",
    "pod_start_reservation",
    "removal_lease_lost",
    "removal_lease",
    "install_pointer_provider",
    "pointer_state",
)


# This module is the facade of Dev Fleet's live-target code, and every name is
# reached through it as ``live.<name>`` (``server.py`` re-exports ``__all__``): a read is
# served by the owner that binds the name, and a write -- ``monkeypatch.setattr``,
# ``mock.patch`` -- reaches every owner holding it (:mod:`._facade_mirror`). Owners
# never import this module. The shared state stays here: the pointer provider, the
# removal lock, the pod start's hold and the backend's lease client. New work goes to
# the owner of its responsibility:
#   ``live_leases`` -- the holder's side of a removal lease: its outcome, loss events,
#     confirmations and timings
#   ``live_checkout`` -- the own-package probe the removal guard uses

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.gateway_cutover.leases",
    "kiro_crew.apps.builtins.dev_fleet.live_checkout",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=()).served)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.apps.builtins.dev_fleet.live_checkout import _own_checkout_path  # noqa: F401
    from kiro_crew.gateway_cutover.leases import (  # noqa: F401
        _POD_STARTS,
        _REMOVAL_LEASE_GRACE_SECS,
        _REMOVAL_LEASE_MAX_OUTSTANDING,
        _REMOVAL_LEASES,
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

if TYPE_CHECKING:  # names it serves from outside the owner family, from their homes
    from kiro_crew.apps.builtins.dev_fleet._host import running_package_dir  # noqa: F401
