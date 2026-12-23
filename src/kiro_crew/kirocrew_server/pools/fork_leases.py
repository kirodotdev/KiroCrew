"""A lease that starts as a copy of another lease's cloud sandbox: who may, and its runner.

A chat on a cloud sandbox sets its disk up once (a clone, installed packages),
then asks for leases with ``fork_from`` set to its own: each gets a copy of that
sandbox instead of an empty one. This is the leases' half; the cloud loop makes
the copy and stops it (:mod:`.cloud_forks`), and the copy's own clean-up is
:mod:`~kiro_crew.kirocrew_server.sandboxes.fork_prepare`.

* **Only your own.** The source is an active workspace lease of the same member,
  asked for with that lease's secret (:mod:`.lease_access`): the copy holds
  everything the source's folder does. A shared folder's lease is never copied.
* **Never someone else's runner.** The runner a copy enrolls serves the lease it
  was made for and no other, and that lease takes no other runner: it waits for
  its copy, and fails with the reason when none can be made. It never starts
  empty instead.
* **Bounded.** A copy counts against the pool's per-person cap and its
  ``autoscale.max``, and one source has at most :data:`MAX_COPIES_PER_SOURCE`.

Every function runs under the store. Contract:
``docs/system-specs/modules/kirocrew-server.md`` section 4, "Forked sandboxes".
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Optional

from kiro_crew.kirocrew_server.pools import model
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import TOKEN_NAME_PREFIX
from kiro_crew.kirocrew_server.pools.placement import STEP_FULL, STEP_PLACED, Plan, Step
from kiro_crew.kirocrew_server.pools.store_forks import LEASE_COPIABLE, LeaseFork
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_PLACED,
    LEASE_WAITING,
    LEASE_WORKSPACE,
    RunnerLease,
)

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.pools.leases import LeaseService
    from kiro_crew.kirocrew_server.store import Member, Store

#: The copies one lease's sandbox may have at once.
MAX_COPIES_PER_SOURCE = 8
END_FORK_FAILED = "fork_failed"
UNSUPPORTED_MESSAGE = (
    "This lease's sandbox cannot be copied: only a runner that a pool's cloud sandbox"
    " provider started can be."
)


def new_request_key(lease_id: str) -> str:
    return f"{lease_id}-{secrets.token_hex(6)}"


def _source_sandbox(store: "Store", source: RunnerLease) -> str:
    """The cloud sandbox ``source`` runs in, or ``""`` when no provider started its runner."""
    runner = store.runner(source.runner_id) if source.runner_id else None
    token = store.pool_token(runner.token_id) if runner is not None and runner.token_id else None
    setting = store.pool_cloud(source.pool_id) if source.pool_id else None
    if runner is None or token is None or setting is None or not setting.enabled:
        return ""
    if token.name != TOKEN_NAME_PREFIX + runner.name or token.pool_id != source.pool_id:
        return ""
    return runner.name


def copyable(store: "Store", lease: RunnerLease) -> bool:
    """Whether a lease may be asked for with ``fork_from`` set to ``lease``."""
    return (
        lease.kind == LEASE_WORKSPACE and lease.needs_secret and bool(_source_sandbox(store, lease))
    )


def begin(
    service: "LeaseService",
    member: "Member",
    source_id: str,
    *,
    hold_minutes: Optional[int],
    idle_minutes: Optional[int],
    label: str,
    exec_secret: str,
) -> RunnerLease:
    """A lease of ``member``'s that waits for a copy of ``source_id``'s sandbox.

    The caller has checked that the request holds the source's secret.
    """
    from kiro_crew.kirocrew_server.pools.leases import LeaseError, admits, pool_settings

    store = service.ctx.store
    source = store.runner_lease(source_id)
    if source is None or source.owner_id != member.id:
        raise LeaseError(404, "not_found", "No such lease to copy.")
    if source.kind != LEASE_WORKSPACE or not source.needs_secret:
        raise LeaseError(409, "fork_unsupported", "Only a chat's own lease can be copied.")
    if source.state not in LEASE_COPIABLE:
        raise LeaseError(
            409,
            "lease_not_running",
            "The sandbox to copy is not running. Send its chat a message to bring it back, then"
            " try again.",
        )
    sandbox = _source_sandbox(store, source)
    pool = store.pool(source.pool_id)
    if not sandbox or pool is None:
        raise LeaseError(409, "fork_unsupported", UNSUPPORTED_MESSAGE)
    settings = pool_settings(pool)
    if not admits(store, pool, settings, member):
        raise LeaseError(403, "not_member", "You may no longer use this lease's pool.")
    asleep = service.suspender.asleep(pool.id)
    forks = [f for f in store.open_forks(pool.id) if f.sandbox_id not in asleep]
    if sum(1 for f in forks if f.source_lease_id == source.id) >= MAX_COPIES_PER_SOURCE:
        raise LeaseError(
            409,
            "fork_limit",
            f"This sandbox already has {MAX_COPIES_PER_SOURCE} copies running, the most it"
            " may. End one first.",
        )
    placed = store.runner_leases(pool_id=pool.id, states=LEASE_PLACED, limit=10000)
    on_runners = {lease.id for lease in placed}
    coming = [store.runner_lease(f.lease_id) for f in forks if f.lease_id not in on_runners]
    waiting = [lease for lease in coming if lease is not None and lease.state == LEASE_WAITING]
    if settings.autoscale.max and len(placed) + len(waiting) >= settings.autoscale.max:
        raise LeaseError(
            409,
            "fork_limit",
            f"{pool.name} runs at most {settings.autoscale.max} sandbox(es) and all are in use."
            " End one first.",
        )
    mine = sum(1 for lease in (*placed, *waiting) if lease.owner_id == member.id)
    if settings.per_person and mine >= settings.per_person:
        raise LeaseError(
            409,
            "fork_limit",
            f"You already use {mine} runner(s) in {pool.name}, the most it allows."
            " End one first.",
        )
    lease = store.create_lease(
        kind=LEASE_WORKSPACE,
        owner_id=member.id,
        pools=(pool.id,),
        requires=source.requires,
        class_key=source.class_key,
        parent_id="",
        label=label,
        hold_minutes=model.hold_minutes(settings, hold_minutes),
        idle_minutes=model.tightest_idle(
            settings.idle_minutes, source.idle_minutes, idle_minutes or 0
        ),
        exec_secret=exec_secret,
        balance=False,
    )
    store.create_lease_fork(
        lease.id,
        source_lease_id=source.id,
        source_sandbox_id=sandbox,
        pool_id=pool.id,
        request_key=new_request_key(lease.id),
    )
    service.ctx.audit(
        member, "lease.fork", lease.id, source=source.id, pool=pool.id, sandbox=sandbox
    )
    return lease


def waiting_fork(service: "LeaseService", lease: RunnerLease) -> Optional[LeaseFork]:
    """The copy ``lease`` waits for, or ``None`` when it takes any runner that fits.

    A lease whose copy is stopped takes any: only one restored from its snapshot
    still waits then (:func:`give_up` ends the rest).
    """
    fork = service.ctx.store.lease_fork(lease.id)
    return fork if fork is not None and fork.open else None


def plan_on_copy(service: "LeaseService", lease: RunnerLease, fork: LeaseFork) -> Plan:
    """Where ``lease`` goes: its copy's own runner once that is online, and nowhere else."""
    store = service.ctx.store
    runner = store.runner(store.fork_runners().get(lease.id, ""))
    if (
        runner is None
        or runner.pool_id != fork.pool_id
        or runner.draining
        or not service.online(runner)
    ):
        return Plan(steps=[Step(pool=fork.pool_id, outcome=STEP_FULL)])
    return Plan(
        pool=fork.pool_id,
        runner=runner.id,
        steps=[Step(pool=fork.pool_id, outcome=STEP_PLACED, runner=runner.id, capacity=1)],
    )


def give_up(service: "LeaseService", fork: LeaseFork, why: str) -> None:
    """The copy is gone, or never came: end the lease that still waits for it, with ``why``.

    A lease that was on the copy ends by its own rules (its runner is lost), and
    one with a snapshot to restore goes back to any runner that fits.
    """
    store = service.ctx.store
    store.fork_done(fork.lease_id)
    lease = store.runner_lease(fork.lease_id)
    if lease is not None and lease.state == LEASE_WAITING and not lease.snapshot_id:
        service.end_failed(lease, END_FORK_FAILED, why)


__all__ = [
    "END_FORK_FAILED",
    "MAX_COPIES_PER_SOURCE",
    "begin",
    "give_up",
    "new_request_key",
    "plan_on_copy",
    "waiting_fork",
]
