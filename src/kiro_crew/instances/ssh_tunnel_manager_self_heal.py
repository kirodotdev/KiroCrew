"""The two-tier self-heal of a tunnel, for ``kiro_crew.instances.ssh_tunnel_manager``.

The exit and healthy seams a child reports through, the recovery backoff, the
generation-gated rebuild, the recovered record write, and tracking and cancelling
the recovery tasks.

Each ``SshTunnelManager`` member here is a module-level function whose first parameter
is ``self``; the class in :mod:`kiro_crew.instances.ssh_tunnel_manager` binds it by
name, so the instance state, every patch of a method and every ``__new__`` build stay
on the one class.

Instance fields written: ``_recover_attempts``, ``_recover_since``, ``_recovery_by_instance``,
``_recovery_tasks``, ``_tokens``, ``_tunnel_epoch``, ``_tunnels``.

Instance fields read: ``_hop_guard``, ``_lock``, ``_max_recovery``, ``_probe_fails``,
``_reconfiguring``, ``_recover_backoff_max``, ``_registry``, ``_shut_down``,
``_ssh_compression``, ``_tunnel_factory``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import replace as dataclass_replace
from typing import TYPE_CHECKING

from kiro_crew.instances.constants import (
    DEFAULT_RECOVER_BACKOFF_MAX_SECS as _RECOVER_BACKOFF_MAX_SECS,
)
from kiro_crew.instances.registry import Instance, is_headless_provisioner
from kiro_crew.instances.ssh_tunnel_manager_child import TunnelState, _SshTunnel
from kiro_crew.instances.ssh_tunnel_manager_transport import _Mint, _ssm_resolver, _TransportParams
from kiro_crew.instances.token_mint import TokenMintError
from kiro_crew.instances.validation import (
    SshValidationError,
    SsmTargetUnresolvedError,
    SsmValidationError,
)

if TYPE_CHECKING:
    from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager

#: The manager's own logger: this code logs under the facade module's name.
logger = logging.getLogger("kiro_crew.instances.ssh_tunnel_manager")


# Self-heal respawn backoff: wait this base (doubled per consecutive attempt,
# capped) before rebuilding a failed tunnel, so a flapping link / bind race
# can't spin a tight respawn loop. Applied in the scheduling seam (_on_tunnel_exit)
# so direct _recover() callers (tests) aren't slowed.
_RECOVER_BACKOFF_BASE_SECS = 1.0


# After the attempt cap is spent the tunnel stays in ERROR, but a cause that
# lives outside the host (the laptop slept, the VPN dropped, DNS was down) clears
# on its own. One further recovery cycle per this many seconds picks the tunnel
# back up once it does; a disconnect or removal ends the cycle.
_GIVE_UP_RETRY_SECS = 300.0

# Wall-clock bound on one outage. Once a tunnel has been failing to come back for
# this long, self-heal stops and the tunnel stays in ERROR for the operator. A crew
# reached through an asg:/param: resolver is the exception: the instance it names can
# still change, so it opens a fresh window and retries every _GIVE_UP_RETRY_SECS.
_RECOVER_WINDOW_SECS = 3600.0


def _recover_backoff_secs(attempt: int, cap: float = _RECOVER_BACKOFF_MAX_SECS) -> float:
    """Exponential backoff before a self-heal rebuild, capped at *cap*. *attempt* is 1-based."""
    base = _RECOVER_BACKOFF_BASE_SECS * (2 ** min(max(0, attempt - 1), 32))
    return min(base, cap)


def _recovery_task_name(instance_id: str) -> str:
    """Name of a scheduled self-heal task, so a diagnosis task tracked beside it is not mistaken for one."""
    return f"self-heal:{instance_id}"


class _RecoverySuperseded(Exception):
    """A self-heal found the tunnel generation moved mid-flight.

    Raised by :meth:`SshTunnelManager._rebuild` when its epoch-gated install
    is refused, by :meth:`SshTunnelManager._mark_recovered` when its record is,
    and at every stand-down in :meth:`SshTunnelManager._recover_tiers` for a
    forward that is not its own any more (the generation moved, or a carried
    credential does not pair with the hop): the recovery must stand down entirely — falling
    through to the next tier instead would re-mint against a world the recovery
    has already been superseded in.
    Caught in :meth:`SshTunnelManager._recover`, which resumes the recovery when
    what superseded it was a connect that has since failed.
    """


# Named by the path callers import it from: a traceback and an error chain render a
# class as ``module.qualname``, so this module's name stays out of that text.
_RecoverySuperseded.__module__ = "kiro_crew.instances.ssh_tunnel_manager"


def _track_recovery(self: SshTunnelManager, instance_id: str, task: asyncio.Task) -> None:  # type: ignore[type-arg]
    """Retain a background task so it is not GC'd, indexed by instance."""
    self._recovery_tasks.add(task)
    per = self._recovery_by_instance.setdefault(instance_id, set())
    per.add(task)

    def _done(t: asyncio.Task) -> None:  # type: ignore[type-arg]
        self._recovery_tasks.discard(t)
        bucket = self._recovery_by_instance.get(instance_id)
        if bucket is not None:
            bucket.discard(t)
            if not bucket:
                self._recovery_by_instance.pop(instance_id, None)

    task.add_done_callback(_done)


async def _cancel_recovery(self: SshTunnelManager, instance_id: str) -> None:
    """Cancel and AWAIT this instance's in-flight recovery.

    Self-heal reads the instance record before it takes the lock, so a
    recovery already in flight holds the PRE-edit coordinates. Letting it
    proceed would reinstall a tunnel to the old machine after the edit
    landed — and because ``connect()`` is idempotent, that tunnel would then
    be handed out for the new settings. Awaiting the cancellation is the
    point: returning while the task is still unwinding would leave exactly
    the race this closes.
    """
    tasks = list(self._recovery_by_instance.get(instance_id, ()))
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    # A cancelled recovery is expected to raise CancelledError; anything else
    # it raises is its own business and already logged by its done-callback.
    await asyncio.gather(*tasks, return_exceptions=True)


def _on_tunnel_healthy(self: SshTunnelManager, instance_id: str) -> None:
    """Sync seam invoked by a tunnel's probe loop on a proven live forward.

    A successful end-to-end probe is the only signal that clears the
    self-heal attempt counter. A rebuild's ``start()`` confirms only the LOCAL
    bind, so clearing there would let a dead far end rebuild forever without
    reaching the cap; gating on one post-rebuild probe would ratchet the
    counter up whenever a probe missed a still-booting far end. So the counter
    climbs only while the forward stays dead across rebuilds (``_recover``
    then reaches ``_MAX_RECOVERY`` and hands off to diagnosis).
    """
    self._recover_attempts.pop(instance_id, None)
    self._recover_since.pop(instance_id, None)


def _on_tunnel_exit(self: SshTunnelManager, instance_id: str) -> None:
    """Sync seam invoked by a tunnel's monitor on unexpected exit.

    Takes the port back FIRST, synchronously, from the in-memory lease cache. This is
    the whole reason that cache exists: the child is already gone, so the lent port is
    free at the OS level from this instant, and any `await` before the bind -- even
    the thread hop of a registry read -- is a window in which another local process
    can take it and be handed the still-valid credential. A bind on loopback does not
    block, so nothing is gained by moving it off the loop and the ordering is what
    matters. The recovery task below then reconciles against the registry, which stays
    the source of truth.

    Schedules the async 2-tier recovery as a tracked task (kept from GC,
    exceptions logged). The backoff lives in this seam so a flapping link
    cannot spin a tight respawn loop, while direct ``_recover`` callers are
    not slowed.
    """
    self._hold_lent_port_now(instance_id)
    if self._shut_down:
        # A child dying while shutdown stops the others would otherwise open a
        # window after shutdown closed them all, and a recovery scheduled past
        # shutdown's cancel loop would run from the row after cleanup.
        logger.info("Skipping self-heal for %s: the manager is shut down", instance_id)
        return
    if instance_id in self._reconfiguring:
        # Its coordinates are being rewritten; whatever this recovery read
        # would already be stale. The reconfiguration tears the tunnel down
        # itself, and the user reconnects against the new record.
        logger.info("Skipping self-heal for %s: reconfiguration in progress", instance_id)
        return
    # The outage opens here, not at the first attempt: a connect that lands during
    # the backoff and fails pops the tunnel, and the open window is what tells
    # ``_recover`` that crew apart from one that was disconnected (see there).
    self._recover_since.setdefault(instance_id, time.monotonic())
    delay = _recover_backoff_secs(
        self._recover_attempts.get(instance_id, 0) + 1, self._recover_backoff_max
    )
    task = asyncio.create_task(
        self._recover_after(instance_id, delay), name=_recovery_task_name(instance_id)
    )
    self._track_recovery(instance_id, task)
    task.add_done_callback(
        lambda t: (
            logger.error("Self-heal task crashed: %s", t.exception())
            if not t.cancelled() and t.exception()
            else None
        )
    )


def _retry_recovery(self: SshTunnelManager, instance_id: str, delay: float) -> None:
    """Schedule the next self-heal attempt after one that ended without a live forward.

    A rebuild that fails after its child started is retried by the tunnel's own
    exit seam. A failure before that point (the mint cannot reach its service, ssh
    dies while dialing) arms no monitor, so nothing else would ever run again; the
    attempt counter keeps this bounded. A recovery already queued for the instance
    (the exit seam got there first) is the next attempt, so none is added.
    """
    if self._shut_down:
        return
    name = _recovery_task_name(instance_id)
    current = asyncio.current_task()
    if any(
        t is not current and not t.done() and t.get_name() == name
        for t in self._recovery_by_instance.get(instance_id, ())
    ):
        return
    task = asyncio.create_task(self._recover_after(instance_id, delay), name=name)
    self._track_recovery(instance_id, task)
    task.add_done_callback(
        lambda t: (
            logger.error("Self-heal task crashed: %s", t.exception())
            if not t.cancelled() and t.exception()
            else None
        )
    )


async def _recover_after(self: SshTunnelManager, instance_id: str, delay: float) -> None:
    """Sleep *delay* (backoff) then run the 2-tier self-heal.

    Takes the hop holds FIRST, before the backoff and before any recovery attempt.
    The child is already gone by the time this runs, so its lent port is free at the
    OS level while the credential naming it stays valid -- and the rebuild that would
    re-occupy it is the whole backoff away, or never, once attempts run out. Waiting
    for the rebuild to close that window would leave it open for the backoff on every
    flap and permanently on the give-up path.
    """
    try:
        leases = await asyncio.to_thread(self._registry.live_hop_lease_deadlines)
        self._apply_hop_holds(leases)
    except Exception:
        logger.exception("Could not take hop holds after %s's forward exited", instance_id)
    if delay > 0:
        await asyncio.sleep(delay)
    if instance_id in self._reconfiguring:
        # Scheduled just before the barrier went up, or the barrier rose
        # during the backoff: either way this attempt holds stale coordinates.
        # Logged like ``_on_tunnel_exit``'s own skip: a recovery that ends here
        # otherwise leaves no line at all for an instance that stays down.
        logger.info("Skipping self-heal for %s: reconfiguration in progress", instance_id)
        return
    try:
        await self._recover(instance_id)
    finally:
        # ONE re-settle covers every exit, and the in-use invariant is what makes
        # it correct in both directions: a rebuild that SUCCEEDED leaves the tunnel
        # CONNECTED, so its port counts as in use and the hold is dropped for the
        # live forward; a rebuild that failed or gave up leaves it in any other
        # state, so the port is not in use and the hold is taken. Enumerating the
        # recovery's failure exits instead would mean a new `return` silently
        # skipping it. `suppress(Exception)` deliberately does not catch
        # `CancelledError`, so a shutdown-cancelled recovery propagates rather than
        # awaiting inside a cancelled task.
        with contextlib.suppress(Exception):
            leases = await asyncio.to_thread(self._registry.live_hop_lease_deadlines)
            self._apply_hop_holds(leases)


async def _rebuild(
    self: SshTunnelManager,
    inst: Instance,
    params: _TransportParams,
    local_port: int,
    expected_epoch: int,
) -> _SshTunnel | None:
    """Build + start a fresh tunnel for *inst*, replacing the live one.

    Returns the installed tunnel when its start succeeds, else ``None`` —
    the object (not a bare bool) so the recovery can tell ITS install from
    one that raced in during the unlocked awaits (see _mark_recovered).

    Stops the existing tunnel first so its child dies and frees the port;
    an orphaned child would keep the port, failing every replacement's bind
    while satisfying ``_port_reachable`` — a tight respawn loop.

    The install is gated, under the manager lock, on the stamp still reading
    *expected_epoch*: during the unlocked ``old.stop()`` a ``connect()`` may
    install a replacement (or a ``disconnect`` end the generation), and an
    ungated install would orphan it. On refusal the unstarted tunnel is
    discarded and :class:`_RecoverySuperseded` is raised. ``old`` is read
    under the lock with the stamp checked first, so a connect that landed
    during the caller's unlocked awaits (a chained crew's hop persist) is
    found live and left alone rather than stopped and only then refused.
    """
    async with self._lock:
        if self._tunnel_epoch.get(inst.id, 0) != expected_epoch:
            raise _RecoverySuperseded(inst.id)
        old = self._tunnels.get(inst.id)
    if old is not None:
        with contextlib.suppress(Exception):
            await old.stop()
    tunnel = self._tunnel_factory(
        inst.id,
        params.ssh_host,
        local_port,
        params.forward_remote_port(inst.remote_port),
        connect_timeout_secs=self._connect_timeout_for(params.method),
        compression=self._ssh_compression,
        probe_failure_threshold=self._probe_fails,
        on_exit=self._on_tunnel_exit,
        **params.tunnel_kwargs(),
    )
    tunnel.status.turn_url = params.turn_url(local_port)
    tunnel._on_healthy = self._on_tunnel_healthy
    tunnel._timeout_tunable = True  # budget is _connect_timeout_for(...)
    async with self._lock:
        if self._tunnel_epoch.get(inst.id, 0) != expected_epoch:
            raise _RecoverySuperseded(inst.id)
        self._tunnels[inst.id] = tunnel
        # A self-heal reinstall is a new generation too: a mint in flight
        # against the tunnel this one replaces must not land on it.
        self._tunnel_epoch[inst.id] = expected_epoch + 1
        # Nor may one that landed first, once the forward reaches another instance.
        if old is not None and old.status.ssm_target != tunnel.status.ssm_target:
            self._tokens.pop(inst.id, None)
    # Our OWN hold, if we have one, is on this port, so the bind below would lose to
    # it. Let go IMMEDIATELY before that bind and take it straight back unless the
    # bind succeeded -- which is what makes the unheld window exactly the bind it
    # exists for.
    #
    # Releasing any earlier, in the recovery's locked phase, would leave the port
    # unheld across tier 2's mint whenever tier 1's rebuild fails -- bounded by the
    # mint timeout rather than by a bind -- with the chained credential still naming
    # it. The caller's `finally` is no substitute: it runs only after the whole
    # two-tier recovery returns. Releasing here means a failed start re-takes the
    # port before returning, so tier 2 mints with it held.
    #
    # The `finally` is what covers every exit, including `_RecoverySuperseded` from the
    # revalidation below. A successful start needs no hold: the live forward owns the
    # port, `_apply_hop_holds` excludes it from `want`, and the re-arm here is a no-op
    # against a lease the cache does not name.
    self._hop_guard.release(local_port)
    owned = False
    try:
        started = await tunnel.start()
        # A disconnect or connect landing before start() spawns the child
        # stops a tunnel with no process (a no-op) and untracks it, leaving
        # ours the only handle on the later spawn. Revalidate under the lock
        # and reap our own child when displaced.
        async with self._lock:
            superseded = (
                self._tunnels.get(inst.id) is not tunnel
                or self._tunnel_epoch.get(inst.id, 0) != expected_epoch + 1
            )
        if superseded:
            with contextlib.suppress(Exception):
                await tunnel.stop()
            raise _RecoverySuperseded(inst.id)
        # Only a start that SURVIVED the revalidation owns the port. The
        # superseded path above stops our own child, which frees the port again,
        # so it must fall through to the re-arm like any other failure.
        owned = bool(started)
        return tunnel if started else None
    finally:
        if not owned:
            self._hold_lent_port_by_number(local_port)


async def _mark_recovered(
    self: SshTunnelManager, instance_id: str, mine: _SshTunnel, expected_epoch: int
) -> None:
    """Record *mine* as the recovered tunnel iff its generation is current.

    Between the gated install (see :meth:`_rebuild`) and this record a
    ``connect()`` may replace *mine* or a ``disconnect`` tear it down; writing
    ``was_connected=True`` then would revive, across restarts, an instance the
    user turned off. *expected_epoch* is the Phase 1 stamp plus this recovery's
    own installs, and teardown bumps the stamp too, so any interleaving reads as
    a mismatch and the record is refused. Nothing needs unwinding: every
    displacing path stops what it displaces.

    The attempt counter is NOT reset here: a bind-only rebuild does not prove
    the far end answers; only a probe success clears it (see :meth:`_probe_loop`).

    The rebuilt child's identity (``forwarder_pid``, ``forwarder_start``,
    ``local_port``) moves with ``was_connected`` in one write, taken from
    :meth:`_forwarder_identity_hints` so it matches :meth:`connect`'s. A rebuild
    takes its port from the LIVE tunnel when one is tracked (see
    :meth:`_recover_tiers`), which may differ from the recorded one. And
    ``forwarder_sig`` is a MAC over the port, so recording a pid against a different
    port than the one it was signed with leaves the signature failing verification —
    the reclaim then refuses the very child this write exists to record, and every
    consumer reading the recorded port (the pane URL, :meth:`diagnose`'s fallback)
    addresses a port nothing is listening on.

    The persist stays INSIDE the manager lock so a concurrent
    :meth:`disconnect`'s ``was_connected=False`` can never be overwritten by
    this write landing late; ``_persist_hint`` holds the lock until the worker
    write completes, even under cancellation.

    A refused record raises :class:`_RecoverySuperseded`, like a refused install:
    whatever displaced *mine* may itself have failed since (see :meth:`_recover`).
    """
    async with self._lock:
        tunnel = self._tunnels.get(instance_id)
        if tunnel is not mine or self._tunnel_epoch.get(instance_id, 0) != expected_epoch:
            logger.info("Discarding a superseded self-heal rebuild for %s", instance_id)
            raise _RecoverySuperseded(instance_id)
        await self._persist_hint(
            self._registry.update,
            instance_id,
            **await self._forwarder_identity_hints(instance_id, tunnel),
        )


async def _recover(self: SshTunnelManager, instance_id: str) -> None:
    """Run one 2-tier self-heal (:meth:`_recover_tiers`); resume it if a connect
    superseded it and then failed.

    A connect landing mid-recovery moves the generation and the recovery stands
    down, rightly: the connect owns the crew. A connect that then FAILS pops its
    tunnel and arms nothing, so with the recovery gone nothing on the gateway
    tries the crew again; the only retry left is a dashboard window's auto-connect,
    which backs off toward half an hour. ``was_connected`` still records the
    intent and the outage window is still open, so the recovery is scheduled
    again with its normal backoff, counted against the same attempt cap and
    window, and runs from the registry row (see :meth:`_recover_tiers`).
    """
    try:
        await self._recover_tiers(instance_id)
    except _RecoverySuperseded:
        await self._resume_if_superseding_connect_failed(instance_id)


async def _resume_if_superseding_connect_failed(self: SshTunnelManager, instance_id: str) -> None:
    """Schedule the next attempt when the connect that superseded a recovery failed.

    ``connect`` holds the manager lock from its first line to its return, so under
    that lock it is never in flight: a tracked tunnel is one another owner (the
    superseding connect, a later exit seam) or this recovery's own install left
    there, and in neither case is a resume for it. No tunnel while this manager's
    outage window for the crew is still open means the connect failed on a host
    that is down. Only that case is resumed: self-heal never supersedes a connect,
    and a recovery resumed here stands down again for any newer connect the same
    way. A disconnect closes the window and ``shutdown`` closes every window, so
    neither schedules anything. Whether the operator still wants the crew
    connected, and whether the crew is one a recovery may run for from the row at
    all (a CHAINED crew is not), is read when the backoff ends, under the lock, in
    :meth:`_recover_tiers`.
    """
    async with self._lock:
        if instance_id in self._tunnels or instance_id not in self._recover_since:
            return
    attempts = self._recover_attempts.get(instance_id, 0)
    logger.info(
        "Self-heal for %s resumes: the connect that superseded it failed [after attempt %d]",
        instance_id,
        attempts,
    )
    self._retry_recovery(
        instance_id, _recover_backoff_secs(attempts + 1, self._recover_backoff_max)
    )


async def _recover_tiers(self: SshTunnelManager, instance_id: str) -> None:
    """2-tier self-heal for an unhealthy tunnel (either transport).

    Tier 1: rebuild the tunnel (reusing the existing token).
    Tier 2: if rebuild fails, re-mint the token over the instance's
    transport, then rebuild. A fargate instance has no token, so its tier 2
    is a second rebuild.
    A CHAINED crew is minted for BEFORE tier 1, because only the mint reply
    names the port the parent's forward to this crew listens on, and tier 1's
    rebuild has to dial it; its tier 2 is therefore a second rebuild too.
    Capped at ``_MAX_RECOVERY`` consecutive attempts (cleared only by
    :meth:`_on_tunnel_healthy`) so a broken host cannot churn forever. No-ops
    if the instance was disconnected, removed or already recovered.

    The slow remote I/O (mint, rebuild) runs WITHOUT the manager lock, like
    ``_refresh_token_once``, so self-heal cannot stall connect, disconnect or
    shutdown; the lock covers only state checks and storing a new token.

    Raises :class:`_RecoverySuperseded` wherever it stands down for a forward that
    is not its own any more; :meth:`_recover` decides whether to resume.

    With NO tracked tunnel the recovery runs from the registry row, provided the
    operator still wants the crew connected (``was_connected``), the crew is
    neither disabled nor cloud-stopped, and this manager's outage window for it is
    still open: that is a crew whose connect failed after displacing the tunnel the
    recovery was for. The row's recorded port is the one that connect preferred, so
    the rebuild lands where the pane's origin already is; a port another row records
    or a hop lease covers is one connect would not prefer, so it is not run. A
    disconnect clears the intent and the window, and ``shutdown`` clears every
    window, so neither reads this way. A CHAINED crew is never run from the row:
    ``connect`` refuses a chained forward on its cycle guard and its far-end
    identity check, which this recovery does not run, and a connect that fails
    before reaching them leaves the window open, so a rebuild from the row would
    store the carried token on an unverified hop. Such a crew is left to the next
    connect, as before.
    """
    # Phase 1 — validate + bump the attempt counter under the lock, then release.
    async with self._lock:
        if self._shut_down:
            return
        inst = await asyncio.to_thread(self._registry.get, instance_id)
        current = self._tunnels.get(instance_id)
        if inst is None:
            # Logged: this is the one recovery exit that otherwise leaves no
            # record, and an instance left down with no line is what an
            # operator cannot diagnose.
            logger.info("Self-heal for %s not run: the instance was removed", instance_id)
            return
        if current is None:
            if instance_id not in self._recover_since or not inst.was_connected:
                logger.info(
                    "Self-heal for %s not run: the instance was disconnected or removed",
                    instance_id,
                )
                return
            if inst.disabled or inst.cloud_stopped or inst.via_instance_id:
                if inst.disabled:
                    why = "disabled"
                elif inst.cloud_stopped:
                    why = "stopped"
                else:
                    why = "chained, with no forward tracked"
                logger.info("Self-heal for %s not run: the crew is %s", instance_id, why)
                return
            logger.info("Self-heal for %s runs from its record: no forward is tracked", instance_id)
        elif current.status.state == TunnelState.CONNECTED:
            self._recover_attempts.pop(instance_id, None)
            return  # already healthy (e.g. user reconnected)

        now = time.monotonic()
        since = self._recover_since.setdefault(instance_id, now)
        if now - since > _RECOVER_WINDOW_SECS:
            # A resolver target (asg:/param:) can still come to name another
            # instance, and a replacement whose handover outlasts the window ends
            # exactly that way: the pointer flips after self-heal stopped looking.
            # Such a crew opens a fresh window and keeps the slow give-up retry
            # while the operator wants it connected; a fixed target stops here.
            keeps_trying = _ssm_resolver(inst) is not None
            if keeps_trying:
                logger.error(
                    "Self-heal for %s still down %.0f minutes after the first failure; "
                    "its SSM target is looked up again every %.0fs",
                    instance_id,
                    (now - since) / 60,
                    _GIVE_UP_RETRY_SECS,
                )
            else:
                logger.error(
                    "Giving up self-heal for %s: still down %.0f minutes after the first failure",
                    instance_id,
                    (now - since) / 60,
                )
            if current is not None:
                lead = (
                    f"still down after {_RECOVER_WINDOW_SECS / 3600:g}h; retrying every "
                    f"{_GIVE_UP_RETRY_SECS / 60:g} min"
                    if keeps_trying
                    else f"gave up reconnecting after {_RECOVER_WINDOW_SECS / 3600:g}h"
                )
                # A resolver crew comes back here every window while the same
                # tracked forward stays in ERROR: keep one copy of the lead.
                cause = current.status.error or ""
                if cause == lead or cause.startswith(lead + ": "):
                    cause = cause[len(lead) + 2 :]
                current.status.error = lead + (f": {cause}" if cause else "")
            self._recover_attempts.pop(instance_id, None)
            self._schedule_diagnosis(instance_id)
            if keeps_trying:
                self._recover_since[instance_id] = now
                self._retry_recovery(instance_id, _GIVE_UP_RETRY_SECS)
            else:
                self._recover_since.pop(instance_id, None)
            return
        attempts = self._recover_attempts.get(instance_id, 0) + 1
        self._recover_attempts[instance_id] = attempts
        if attempts > self._max_recovery:
            logger.error(
                "Giving up self-heal for %s after %d attempts; trying again in %.0fs",
                instance_id,
                self._max_recovery,
                _GIVE_UP_RETRY_SECS,
            )
            self._schedule_diagnosis(instance_id)
            self._recover_attempts.pop(instance_id, None)
            self._retry_recovery(instance_id, _GIVE_UP_RETRY_SECS)
            return

        # What the forward being healed dialled, from the live record when there is
        # one, else from the row. Taken here, under the lock: ``_tunnels`` is read
        # live by ``_with_dialled_target``, and a connect that lands and fails
        # during the lookup below pops the record it would otherwise read. Nothing
        # below reads ``current`` or ``_tunnels`` for these again.
        from_row = current is None
        local_port = (current.status.local_port if current is not None else 0) or inst.local_port
        dialled_target = current.status.ssm_target if current is not None else ""
        dialled_inst = self._with_dialled_target(inst)
        if not local_port:
            # shortcut: with no forward tracked the rebuild has only the row's
            # recorded port, and a row with none was reset by a disconnect or an
            # edit since, which leaves the crew to its Connect; allocate one here if
            # a recovery ever has to run from a row without a port.
            logger.info("Self-heal for %s not run: no port is recorded", instance_id)
            return
        if from_row and (
            local_port in await asyncio.to_thread(self._registry.live_hop_leases)
            or await asyncio.to_thread(self._port_recorded_by_another_row, local_port, instance_id)
        ):
            # Connect takes a fresh port then (see its preference): a token minted
            # for another crew may still point at this one.
            logger.info(
                "Self-heal for %s not run: its recorded port is shared or lent", instance_id
            )
            return
        # The hold is NOT released here. Releasing it in this locked phase would leave
        # the port unheld across tier 2's mint whenever tier 1's rebuild fails, while
        # the chained credential still names it, and the caller's `finally` is no
        # substitute because it runs only after the whole two-tier recovery returns.
        # The release lives in `_rebuild`, immediately before the bind that needs it
        # and taken straight back when that bind does not produce a live forward, so
        # every slow step here -- the mint above all -- runs with the port held.
        # Which tunnel generation this recovery found. Nothing between here
        # and tier 1's rebuild installs a tunnel, so tier 2 can bind its
        # store to the ONE bump that a failed tier-1 rebuild is guaranteed
        # to make (see the store below). A chained crew's mint below does
        # await, so every step past this point re-reads the stamp under the
        # lock and stands down when it has moved -- the mint discards its
        # token and `_rebuild` raises _RecoverySuperseded.
        epoch = self._tunnel_epoch.get(instance_id, 0)

    # An asg:/param: target is looked up again here, without the lock, so the
    # rebuild reaches the instance it names now. A connect or disconnect can land
    # during that await, so the stamp is read again after it, as after the chained
    # mint below.
    try:
        found = await self._with_resolved_target(inst)
    except SsmTargetUnresolvedError as e:
        # A lookup can come right by itself (a rolling replacement ends with one
        # instance), so it is retried like a failed mint, within the same cap.
        logger.warning("Self-heal for %s could not look up the SSM target: %s", instance_id, e)
        self._retry_recovery(
            instance_id, _recover_backoff_secs(attempts + 1, self._recover_backoff_max)
        )
        return
    except SsmValidationError as e:
        # The row's profile or region, read before any lookup runs.
        logger.warning("Self-heal aborted for %s: %s", instance_id, e)
        return
    # Validated right before anything is built, against the instance the open
    # forward dialled. With no forward tracked there is no dialled instance, so a
    # resolver target is validated from the instance it names now, as connect does.
    try:
        params = self._resolve_transport(
            found if from_row else dialled_inst, await self._with_parent(inst)
        )
    except (SshValidationError, SsmValidationError) as e:
        logger.warning("Self-heal aborted for %s: %s", instance_id, e)
        return
    skip_tier1 = False
    if found is not inst:
        params = self._resolve_transport(found)
        async with self._lock:
            if self._tunnel_epoch.get(instance_id, 0) != epoch:
                logger.info(
                    "Self-heal for %s stood down: superseded during its lookup", instance_id
                )
                raise _RecoverySuperseded(instance_id)
            # Tier 1 reuses the held token, which only the instance the old
            # forward reached issued, so a forward moving to another instance
            # drops it. A crew holding none skips to tier 2, which mints from the
            # instance the forward will reach before it rebuilds. The stamp moves
            # as a failed tier-1 install would move it, so tier 2 binds to the
            # generation it expects and a mint in flight for the old forward is
            # refused, or dropped by the rebuild's install if it lands first.
            if params.ssm_target != dialled_target:
                self._tokens.pop(instance_id, None)
            if not self._tokens.get(instance_id):
                skip_tier1 = True
                self._tunnel_epoch[instance_id] = epoch + 1

    # A mint answer carried until the forward it is for is installed: a chained
    # crew's, taken at the top of this recovery for the hop it names, or tier
    # 2's for a forward moving to another instance.
    carried_mint: _Mint | None = None

    # Phase 2 — slow remote I/O WITHOUT the lock.
    # A CHAINED crew is minted for BEFORE tier 1 rebuilds -- the same
    # inversion `connect` makes, for the same reason: the forward's target
    # port must come from the parent, not from our row. A parent that came
    # back on a different loopback port is the commonest reason this crew
    # needs healing at all, and `ssh -L` binds the LOCAL side whatever
    # answers remotely, so `start()` -- which waits only for the local
    # forward to accept -- reports success against a hop that is gone. Tier 1
    # would then mark the crew recovered, reset the attempt counter, and
    # never reach the tier-2 mint that is the only place the parent names its
    # current port: healthy on the board, unreachable in fact, every cycle.
    # The mint rides the PARENT's hop, which is already up, so it runs before
    # this crew has any forward of its own.
    if params.is_chained:
        logger.info("Self-heal mint through parent for %s [attempt %d]", instance_id, attempts)
        try:
            mint = await self._mint_for(inst, params)
        except TokenMintError as e:
            # The hop runs through the parent, so a parent we cannot mint
            # over is a parent we cannot heal through either. Standing down
            # keeps the attempt counted, so _MAX_RECOVERY still ends in
            # diagnosis rather than a silent forever-retry.
            logger.warning("Self-heal mint through parent failed for %s: %s", instance_id, e)
            self._retry_recovery(
                instance_id, _recover_backoff_secs(attempts + 1, self._recover_backoff_max)
            )
            return
        hop = mint.hop
        if not hop:
            # Falling back to the row's port is the exposure `connect`
            # refuses: the row's copy arrived over a pane's postMessage, so a
            # forged notice would choose which loopback-only service on the
            # parent this gateway forwards and renders as a crew.
            logger.warning(
                "Self-heal aborted for %s: crew %r named no port for its forward to this crew",
                instance_id,
                params.via_instance_id,
            )
            return
        async with self._lock:
            if instance_id not in self._tunnels:
                raise _RecoverySuperseded(instance_id)  # disconnected while minting -- discard
            if self._tunnel_epoch.get(instance_id, 0) != epoch:
                logger.info("Discarding a superseded self-heal mint for %s", instance_id)
                raise _RecoverySuperseded(instance_id)
        if hop != params.via_remote_port:
            # The parent disagrees with the row. Its answer wins and is
            # persisted, so a later reconnect dials the same port this does.
            await self._persist_hint(self._registry.update, instance_id, via_remote_port=hop)
            inst = dataclass_replace(inst, via_remote_port=hop)
            params = dataclass_replace(params, via_remote_port=hop)
        # The token is NOT stored here, and that is the whole point of the
        # reorder: the forward still dials the hop the parent has just moved
        # off, so this crew's credential would be stored against a forward
        # that now reaches whichever crew the parent gave that port to. It is
        # carried to tier 1's rebuild and stored once the forward rides the
        # hop it was minted for -- the store refuses it before then anyway,
        # because the two ports disagree.
        carried_mint = mint

    # Tier 1 — rebuild tunnel, reuse existing token.
    rebuilt = None
    if not skip_tier1:
        logger.info("Self-heal tier 1 (rebuild tunnel) for %s [attempt %d]", instance_id, attempts)
        try:
            rebuilt = await self._rebuild(inst, params, local_port, expected_epoch=epoch)
        except _RecoverySuperseded:
            # A connect or disconnect moved the generation mid-rebuild. Not a
            # tier failure: falling through to tier 2 would re-mint against a
            # world this recovery has been superseded in.
            logger.info("Self-heal for %s stood down: superseded mid-rebuild", instance_id)
            raise
    if rebuilt is not None:
        # The rebuild's install is the one bump expected past the Phase 1
        # stamp; anything else means the world moved mid-rebuild and
        # _mark_recovered unwinds instead of recording.
        if carried_mint is not None:
            # NOW the forward rides the hop this credential was minted for.
            async with self._lock:
                if not self._store_token(
                    inst, carried_mint, minted_at_epoch=epoch + 1, binds_forward=True
                ):
                    raise _RecoverySuperseded(instance_id)
                self._schedule_token_refresh(instance_id)
        await self._mark_recovered(instance_id, rebuilt, epoch + 1)
        logger.info("Self-heal tier 1 finished for %s", instance_id)
        return

    # Tier 2 -- re-mint the dashboard token, then rebuild. A fargate instance
    # has no token, so its tier 2 is the rebuild alone: the tier-1 failure
    # already bumped the generation once, which is the stamp the second
    # rebuild binds to below. A chained crew's tier 2 is the rebuild alone
    # too, for the opposite reason -- its mint runs at the top of this
    # recovery, seconds ago, and carries the hop port tier 1 dialled.
    # A HEADLESS crew (fargate or MicroVM) also takes the re-forward arm:
    # ``_mint_for`` raises for it, which would stand the recovery down.
    if params.method == "fargate" or params.headless or params.is_chained:
        logger.info("Self-heal tier 2 (re-forward) for %s", instance_id)
    else:
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- the format names a token, its arguments never carry one
        logger.info("Self-heal tier 2 (re-mint token) for %s", instance_id)
        try:
            mint = await self._mint_for(inst, params)
        except TokenMintError as e:
            logger.warning("Self-heal re-mint failed for %s: %s", instance_id, e)
            self._retry_recovery(
                instance_id, _recover_backoff_secs(attempts + 1, self._recover_backoff_max)
            )
            return
        async with self._lock:
            # The stamp alone: a teardown bumps it, and a recovery running from the
            # row has no forward tracked until the rebuild below installs one.
            if self._tunnel_epoch.get(instance_id, 0) != epoch + 1:
                logger.info("Discarding a superseded self-heal mint for %s", instance_id)
                raise _RecoverySuperseded(instance_id)
            # This mint ran for the generation tier 1 installed, which is
            # exactly ONE bump past the Phase 1 stamp: a failed tier-1 rebuild
            # always installs (and bumps for) its replacement before start()
            # reports failure, and every path that raises instead never
            # reaches this store. The store refuses any other value, and the
            # rebuild below would otherwise replace the current tunnel using
            # this recovery's stale record.
            if skip_tier1:
                # No forward reaches this mint's instance until the rebuild installs
                # one, and that install drops a credential from any other instance;
                # the stamp check above is the whole reading until then.
                carried_mint = mint
            else:
                if not self._store_token(
                    inst, mint, minted_at_epoch=epoch + 1, binds_forward=False
                ):
                    raise _RecoverySuperseded(instance_id)
                self._schedule_token_refresh(instance_id)
    try:
        rebuilt = await self._rebuild(inst, params, local_port, expected_epoch=epoch + 1)
    except _RecoverySuperseded:
        logger.info("Self-heal for %s stood down: superseded mid-rebuild", instance_id)
        raise
    if rebuilt is not None:
        # epoch + 2: tier 1's failed install and this rebuild's own are
        # the two bumps this recovery made itself.
        if carried_mint is not None:
            # A chained crew's tier 2 mints nothing, so the answer still waiting
            # from the top of this recovery is published here -- against this
            # rebuild's generation, now that its forward rides the hop. So is a
            # moved forward's tier-2 mint, now that it reaches the issuer.
            async with self._lock:
                if not self._store_token(
                    inst, carried_mint, minted_at_epoch=epoch + 2, binds_forward=True
                ):
                    raise _RecoverySuperseded(instance_id)
                self._schedule_token_refresh(instance_id)
        await self._mark_recovered(instance_id, rebuilt, epoch + 2)
        # Same rule as the connect path's mint, and for the same reason: a
        # headless crew has no dashboard session to prime, whatever transport
        # reaches it. Leaving this one keyed on the transport would put the
        # self-heal path on the transport while the connect path asks about
        # the crew.
        if params.method != "fargate" and not is_headless_provisioner(inst.provisioner_id):
            await self._prime_peer_session(instance_id)
        logger.info("Self-heal tier 2 finished for %s", instance_id)
    else:
        logger.warning("Self-heal failed for %s even after re-mint", instance_id)
        self._retry_recovery(
            instance_id, _recover_backoff_secs(attempts + 1, self._recover_backoff_max)
        )
