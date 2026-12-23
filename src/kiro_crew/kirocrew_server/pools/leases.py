"""A runner lease's life: request, placement, holds, release and the sweep.

A lease asks for one slot on a runner of one of the pools it names, in order. It
is placed at once when a runner is free (:mod:`.placement`), else it waits and
every pass of :class:`LeaseService` tries again; a lease no runner of any pool
could ever meet is refused as ``unsatisfiable`` instead of waiting forever.

Waiting leases are served first come, first served: oldest ``requested_at``
first. A new request (or a resumed parked lease) that finds a runner free first
lets every older lease waiting on any of its pools try, oldest first, and takes
what is left, so a slot freed between two sweeps goes to the lease that has
waited longest, not to whoever asks next. A waiting lease no free runner can
meet (another OS, labels, a per-person cap) holds nothing back: younger leases
that do fit are placed past it.

Placed, the server queues ``lease_start`` for the runner (the runner work
queue) and the lease is ``starting`` until the runner reports it
up, then ``active``. Released, a lease is ``held`` for its hold (the pool's
``hold.minutes`` unless the request asked for less or more, within
``hold.max_minutes``): its runner and disk stay, so the same chat resumes
there; the pool's ``hold.per_person`` caps how many one person holds at once,
and a release past the cap ends the lease. A held lease past ``hold_until``
ends (``hold_expired``); an active lease idle past ``idle_minutes`` is released
into its hold; a lease on a runner gone longer than :data:`RUNNER_LOST_SECONDS`
fails (``runner_lost``). Ending queues ``lease_end``. An ``aux`` lease ends with
the lease it hangs off.

Ending for good (not a release into a hold) applies the pool's ``cleanup``: by
default the runner purges every container and volume the lease ran, and in an
autoscaled pool the runner is retired: it takes no other lease, exits once
idle, and its token stops working, so the next lease gets a fresh machine.

In a pool with ``snapshots.enabled`` an expired hold saves instead of ending:
the lease is ``saving`` while its runner packs the folder into an encrypted
snapshot (:mod:`.snapshots`), then ``parked`` on no runner for the pool's
``snapshots.retention_days``. Resuming a parked lease places it again with its
snapshot restored; a lease that had been restored and loses its runner parks
from that snapshot instead of failing.

A chat's lease on a cloud sandbox whose pool suspends (:mod:`.suspend`) goes the
same way, but its sandbox stays: at the end of its hold the sandbox is paused at its
provider and the lease ``parked`` on it, and resuming brings that sandbox back. The
snapshot, saved by default there, is what the lease parks on once the sandbox goes.

The loop runs as the database's leader (one server process of several). Time no
server led it (stopped, crashed, asleep) counts against no lease or runner
(:mod:`.leadership`).
Contract: ``docs/system-specs/modules/kirocrew-server.md``
section 4, Runner pools.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from dataclasses import dataclass, replace
from typing import Any, Iterable, Optional, Sequence

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import (
    compute_groups,
    fork_leases,
    model,
    runner_settings,
    snapshots,
    suspend,
    transfers,
)
from kiro_crew.kirocrew_server.pools.disabled_members import ACTION_LEASE_STOP, stop_disabled
from kiro_crew.kirocrew_server.pools.leadership import Leadership
from kiro_crew.kirocrew_server.pools.placement import Candidate, Plan, PoolView, plan, plan_balanced
from kiro_crew.kirocrew_server.pools.store_execs import LeaseExec
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_AUX,
    LEASE_ENDED,
    LEASE_FAILED,
    LEASE_HELD,
    LEASE_KINDS,
    LEASE_LIVE,
    LEASE_PARKED,
    LEASE_PLACED,
    LEASE_SAVING,
    LEASE_STARTING,
    LEASE_WAITING,
    LEASE_WORKSPACE,
    Pool,
    RunnerLease,
)
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER, Member, Runner
from kiro_crew.kirocrew_server.store_runners import STATUS_RETIRED

logger = logging.getLogger(__name__)

#: Seconds between sweeps when nothing wakes the loop sooner.
SWEEP_SECONDS = 5.0
#: A runner unheard from for longer is offline: no lease is placed on it.
ONLINE_SECONDS = 90.0
#: A placed lease whose runner has been gone this long fails as ``runner_lost``.
RUNNER_LOST_SECONDS = 600.0
#: How long a retired runner's row stays, so the scaler sees it and ends its machine.
RETIRED_KEEP_SECONDS = 900.0
LEADER_NAME = "lease-sweeper"
LEADER_TTL_SECONDS = 30.0

ACTION_LEASE_START = "lease_start"
ACTION_LEASE_END = "lease_end"
ACTION_LEASE_SAVE = "lease_save"
ACTION_LEASE_EXEC = "lease_exec"
LEASE_ACTIONS = (
    ACTION_LEASE_START,
    ACTION_LEASE_END,
    ACTION_LEASE_SAVE,
    suspend.ACTION_LEASE_SUSPEND,
    ACTION_LEASE_STOP,
    ACTION_LEASE_EXEC,
)
#: Bounds of one command run in a lease's folder.
MAX_EXEC_SECONDS = 1800
MAX_COMMAND_CHARS = 16384
EXEC_RECHECK_SECONDS = 1.0

END_RELEASED = "released"
END_HOLD_EXPIRED = "hold_expired"
END_RUNNER_LOST = "runner_lost"
END_PARENT_ENDED = "parent_ended"
END_START_FAILED = "start_failed"
END_CANCELLED = "cancelled"
END_POOL_REMOVED = "pool_removed"
END_SNAPSHOT_FAILED = "snapshot_failed"
END_SNAPSHOT_EXPIRED = "snapshot_expired"
DAY_SECONDS = 86400.0
PARKED_LOST_DETAIL = "Its runner was lost; it resumes from its last snapshot."
_UNSATISFIABLE_DETAIL = (
    "No runner in its pool can take this chat now. Its files are kept: try again later."
)
#: Tries at saving a held lease's folder before it is given up, and the wait after the
#: first that failed, which doubles each time: some 15 minutes in all.
SAVE_ATTEMPTS = 5
SAVE_RETRY_SECONDS = 60.0
MAX_LABEL = 120


class LeaseError(Exception):
    """A lease request or change the server refuses; ``status`` and ``code`` for the API."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.extra = extra


@dataclass(frozen=True)
class Requested:
    """A new lease, its plan, and the secret working in it takes (``lease_access``), shown
    once; ``""`` for a lease asked for without one."""

    lease: RunnerLease
    plan: Plan
    exec_secret: str


def pool_settings(pool: Pool) -> model.PoolSettings:
    """A stored pool's settings; a document this version cannot read reads as defaults."""
    try:
        return model.parse_settings(pool.settings)
    except model.PoolError:
        logger.warning("Kiro Crew Server: pool %s has settings this server cannot read", pool.id)
        return model.PoolSettings()


def admits(
    store: Any,
    pool: Pool,
    settings: model.PoolSettings,
    member: Member,
    *,
    shared: Optional[set[str]] = None,
) -> bool:
    """Whether ``member`` may place leases on ``pool``.

    An admin may use every pool. A pool is shared through the compute groups
    that hold it (:mod:`.compute_groups`; ``shared`` is
    :func:`~.compute_groups.shared_pool_ids` when the caller has it). The
    desktops' pool is no group's: it keeps its own rule (named, in a named
    group, or everyone), since each desktop takes only its own member's work.
    """
    if not member.is_active:
        return False
    if member.is_admin:
        return True
    if pool.id != store.desktop_pool_id():
        found = compute_groups.shared_pool_ids(store, member) if shared is None else shared
        return pool.id in found
    if settings.everyone:
        return True
    named = {(m.grantee_type, m.grantee) for m in store.pool_members(pool.id)}
    if (GRANTEE_MEMBER, member.id) in named:
        return True
    return any((GRANTEE_GROUP, key) in named for key in member.group_keys)


class LeaseService:
    """Requests, changes and the sweeping loop of runner leases."""

    def __init__(self, ctx: ServerContext, queue: Any) -> None:
        self.ctx = ctx
        #: The live link into a lease, set by ``sandboxes.install``
        #: (``pools.session_channel.SessionChannel``).
        self.sessions: Any = None
        self.queue = queue
        self.suspender = suspend.Suspender(self)
        self.lead = Leadership(
            ctx,
            LEADER_NAME,
            "leases-" + secrets.token_hex(6),
            LEADER_TTL_SECONDS,
            on_lapse=ctx.store.give_back_lease_time,
        )
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._closing = False
        #: Commands someone is waiting on, by exec id; set when the runner reports.
        self._exec_waiters: dict[str, asyncio.Event] = {}

    # -- reading ---------------------------------------------------------------------------
    def online(self, runner: Runner) -> bool:
        return runner.status == "active" and self.ctx.clock() - runner.last_seen_at <= (
            ONLINE_SECONDS
        )

    def views(self, member: Member, pool_ids: Sequence[str]) -> list[PoolView]:
        """Placement's view of ``pool_ids`` for ``member``, in order (runs under the store)."""
        store = self.ctx.store
        # A desktop runner is its member's own computer: no one else's lease goes there.
        # A copied sandbox's runner is its own lease's (``fork_leases.plan_on_copy``).
        reserved = set(store.fork_runners().values())
        runners = [
            r
            for r in store.runners()
            if r.pool_id and (not r.owner_id or r.owner_id == member.id) and r.id not in reserved
        ]
        lease_load = store.runner_lease_load()
        person = store.person_lease_load(member.id)
        shared = compute_groups.shared_pool_ids(store, member)
        out: list[PoolView] = []
        for pool_id in pool_ids:
            pool = store.pool(pool_id)
            if pool is None:
                continue
            settings = pool_settings(pool)
            members = tuple(
                _candidate(
                    r,
                    used=lease_load.get(r.id, 0),
                    online=self.online(r),
                    pool_labels=settings.labels,
                )
                for r in runners
                if r.pool_id == pool.id and r.status == "active"
            )
            out.append(
                PoolView(
                    id=pool.id,
                    name=pool.name,
                    settings=settings,
                    admits=admits(store, pool, settings, member, shared=shared),
                    runners=members,
                    person_load=person.get(pool.id, {}).get("all", 0),
                    cursor=pool.cursor,
                )
            )
        return out

    # -- requests --------------------------------------------------------------------------
    def expand(
        self, member: Member, asked: Sequence[str], need: model.Requires
    ) -> tuple[tuple[str, ...], model.Requires, frozenset[str], int]:
        """``asked`` with each compute group opened into its pools (runs under the store).

        Returns the pools, ``need`` tightened with the kind a split group's
        choice asks for, the pools only a group brought, and the tightest idle
        release the groups named allow (0 when none sets one).
        """
        try:
            opened = compute_groups.expand(self.ctx.store, member, asked)
        except compute_groups.TargetError as exc:
            raise LeaseError(exc.status, exc.code, str(exc)) from None
        try:
            need = need.tighten(opened.requires)
        except model.PoolError as exc:
            raise LeaseError(400, "invalid_requires", str(exc)) from None
        return opened.pools, need, opened.from_groups, opened.max_idle_minutes

    async def request(
        self,
        member: Member,
        *,
        kind: str,
        pools: Sequence[str],
        requires: object = None,
        hold_minutes: Optional[int] = None,
        idle_minutes: Optional[int] = None,
        label: str = "",
        parent_id: str = "",
        with_secret: bool = True,
    ) -> Requested:
        if kind not in LEASE_KINDS:
            raise LeaseError(400, "invalid_kind", "kind is workspace or aux")
        if not pools or len(pools) > 8 or len(set(pools)) != len(pools):
            raise LeaseError(400, "invalid_pools", "Name one to eight different pools, in order.")
        try:
            need = model.parse_requires(requires)
        except model.PoolError as exc:
            raise LeaseError(400, "invalid_requires", str(exc)) from None
        store = self.ctx.store
        return await store.call(
            self._request,
            member,
            kind,
            tuple(pools),
            need,
            hold_minutes,
            idle_minutes,
            label[:MAX_LABEL],
            parent_id,
            with_secret,
        )

    async def fork(
        self,
        member: Member,
        source_id: str,
        *,
        hold_minutes: Optional[int] = None,
        idle_minutes: Optional[int] = None,
        label: str = "",
    ) -> Requested:
        """A new workspace lease on a copy of ``source_id``'s sandbox (:mod:`.fork_leases`).

        The caller has checked that the request holds the source's secret.
        """

        def begin() -> Requested:
            exec_secret = ids.new_secret(ids.LEASE_EXEC_PREFIX)
            lease = fork_leases.begin(
                self,
                member,
                source_id,
                hold_minutes=hold_minutes,
                idle_minutes=idle_minutes,
                label=label[:MAX_LABEL],
                exec_secret=exec_secret,
            )
            return Requested(lease, self._try_place(lease, member), exec_secret)

        return await self.ctx.store.call(begin)

    def _request(
        self,
        member: Member,
        kind: str,
        pools: tuple[str, ...],
        need: model.Requires,
        hold_minutes: Optional[int],
        idle_minutes: Optional[int],
        label: str,
        parent_id: str,
        with_secret: bool,
    ) -> Requested:
        store = self.ctx.store
        balance = any(compute_groups.is_target(p) for p in pools)
        pools, need, from_groups, idle_cap = self.expand(member, pools, need)
        found = [store.pool(p) for p in pools]
        missing = [p for p, pool in zip(pools, found) if pool is None]
        if missing:
            raise LeaseError(404, "pool_not_found", f"No pool {missing[0]}.")
        if kind == LEASE_AUX and from_groups:
            # A group's pools that lend no runner for steps are left out of a
            # borrow, not refused; a pool named outright is checked below.
            kept = [
                (p, pool)
                for p, pool in zip(pools, found)
                if p not in from_groups or (pool is not None and pool_settings(pool).aux_enabled)
            ]
            if not kept:
                raise LeaseError(
                    403, "aux_disabled", "No pool in this group lends runners to agents for a step."
                )
            pools, found = tuple(p for p, _ in kept), [pool for _, pool in kept]
        first = found[0]
        assert first is not None
        settings = pool_settings(first)
        if kind == LEASE_AUX:
            # A chat on a lease ties what it borrows to that lease, so the borrow
            # ends with it; a chat on its own gateway borrows with no parent.
            parent = store.runner_lease(parent_id) if parent_id else None
            if parent_id and (parent is None or parent.owner_id != member.id or not parent.live):
                raise LeaseError(
                    400, "invalid_parent", "A borrowed runner hangs off one of your live leases."
                )
            mine = [
                lease
                for lease in store.runner_leases(owner_id=member.id)
                if lease.kind == LEASE_AUX
            ]
            for pool in found:
                assert pool is not None
                aux = pool_settings(pool)
                if not aux.aux_enabled:
                    raise LeaseError(
                        403,
                        "aux_disabled",
                        f"{pool.name} does not lend runners to agents for a step.",
                    )
                if aux.aux_per_person and len(mine) >= aux.aux_per_person:
                    raise LeaseError(
                        409,
                        "aux_limit",
                        f"You already borrow {len(mine)} runner(s), the most {pool.name} allows."
                        " Release one first.",
                    )
        views = self.views(member, pools)
        result = plan_balanced(views, need) if balance else plan(views, need)
        if result.unsatisfiable:
            # A group may lead with a pool that has no runner to name what is missing.
            first_step = next(
                (s for s in result.steps if s.missing and s.missing != "a runner"),
                result.steps[0],
            )
            if all(s.outcome == "not_member" for s in result.steps):
                raise LeaseError(403, "not_member", "You are not a member of any of these pools.")
            raise LeaseError(
                409,
                "unsatisfiable",
                "No runner in these pools could ever take this lease: it needs "
                + (first_step.missing or "something no runner has")
                + ".",
                plan=result.to_public(),
            )
        exec_secret = ids.new_secret(ids.LEASE_EXEC_PREFIX) if with_secret else ""
        lease = store.create_lease(
            kind=kind,
            owner_id=member.id,
            pools=pools,
            requires=need.to_public(),
            class_key=need.key,
            parent_id=parent_id if kind == LEASE_AUX else "",
            label=label,
            hold_minutes=model.hold_minutes(settings, hold_minutes),
            # A group's and the person's own; the pool it lands on adds its own.
            idle_minutes=model.tightest_idle(idle_cap, idle_minutes or 0),
            exec_secret=exec_secret,
            balance=balance,
        )
        self.ctx.audit(member, "lease.request", lease.id, kind=kind, pools=list(pools))
        if result.placed:
            result = self._place_in_turn(lease, member, result)
        return Requested(store.runner_lease(lease.id) or lease, result, exec_secret)

    def _landing_rules(self, lease: RunnerLease, pool_id: str) -> dict[str, int]:
        """The hold and the idle limit ``lease`` has in ``pool_id``, the pool it lands on.

        It may have asked for several pools, or a group of them, each with rules of
        its own, and one that waits lands later than it was asked for.
        """
        store = self.ctx.store
        landed, before = store.pool(pool_id), store.pool(lease.pool_id or lease.pools[0])
        settings = pool_settings(landed) if landed else model.PoolSettings()
        asked: Optional[int] = lease.hold_minutes
        if before is not None and asked == pool_settings(before).hold.minutes:
            # Nobody chose it: it is what the pool asked for first gives.
            asked = None
        return {
            "hold_minutes": model.hold_minutes(settings, asked),
            "idle_minutes": model.tightest_idle(settings.idle_minutes, lease.idle_minutes),
        }

    def _place(self, lease: RunnerLease, member: Member, result: Plan) -> Optional[RunnerLease]:
        """Put ``lease`` on the runner ``result`` chose; ``None`` if another writer moved it."""
        store = self.ctx.store
        now = self.ctx.clock()
        runner = store.runner(result.runner)
        if runner is not None and runner.owner_id and runner.owner_id != lease.owner_id:
            # Placement never offers another member's desktop; this is the backstop.
            return None
        placed = store.update_lease(
            lease.id,
            expect=(LEASE_WAITING,),
            state=LEASE_STARTING,
            pool_id=result.pool,
            runner_id=result.runner,
            **self._landing_rules(lease, result.pool),
            detail="",
            last_active_at=now,
        )
        if placed is None:
            return None
        if result.cursor is not None:
            store.set_pool_cursor(result.pool, result.cursor)
        store.record_wait(result.pool, lease.class_key, lease.kind, now - lease.requested_at)
        payload: dict[str, Any] = {"lease_id": lease.id, "kind": lease.kind, "owner": member.id}
        if runner is not None:
            # Which of the isolations the admin offers this runner for the lease runs in.
            try:
                need = model.parse_requires(lease.requires)
            except model.PoolError:
                need = model.Requires()
            offered = runner_settings.offered_isolations(runner.info, runner.settings)
            isolation = need.isolation_on(offered)
            if isolation:
                payload["isolation"] = isolation
        if lease.snapshot_id and snapshots.ready(self.ctx, lease.snapshot_id):
            payload["restore"] = lease.snapshot_id
        store.enqueue_work(result.runner, lease.id, ACTION_LEASE_START, payload)
        self.queue.notify(result.runner)
        if runner is not None and runner.ephemeral:
            # An ephemeral runner serves one lease: it is spent the moment it has one.
            store.set_runner_draining(runner.id, True)
        self.ctx.audit("leases", "lease.placed", lease.id, pool=result.pool, runner=result.runner)
        return placed

    # -- changes -----------------------------------------------------------------------------
    async def release(
        self, lease: RunnerLease, actor: Member | str, *, hold: bool = True
    ) -> RunnerLease:
        return await self.ctx.store.call(self._release, lease.id, actor, hold)

    def _release(self, lease_id: str, actor: Member | str, hold: bool) -> RunnerLease:
        """Release into the lease's hold, or end it when it has none or the cap is reached.

        A chat whose pool suspends or snapshots is put away instead of ended.
        """
        store = self.ctx.store
        lease = store.runner_lease(lease_id)
        if lease is None:
            raise LeaseError(404, "not_found", "No such lease.")
        if not lease.live:
            return lease
        if lease.state == LEASE_HELD:
            return lease
        if lease.state != LEASE_ACTIVE or not hold:
            return self._end(lease, END_RELEASED, actor)
        # A sandbox being copied is held until it is, then suspended or ended by the sweep.
        copying = self.suspender.being_copied(lease)
        if lease.hold_minutes <= 0 and not copying:
            return self._put_away(lease, END_RELEASED, actor)
        pool = store.pool(lease.pool_id)
        settings = pool_settings(pool) if pool else model.PoolSettings()
        held = store.person_lease_load(lease.owner_id).get(lease.pool_id, {}).get("held", 0)
        if settings.hold.per_person and held >= settings.hold.per_person and not copying:
            return self._put_away(lease, END_RELEASED, actor)
        until = self.ctx.clock() + lease.hold_minutes * 60
        moved = store.update_lease(
            lease.id, expect=(LEASE_ACTIVE,), state=LEASE_HELD, hold_until=until
        )
        self.ctx.audit(actor, "lease.hold", lease.id, until=until)
        self.wake()
        return moved or lease

    async def update(
        self,
        lease: RunnerLease,
        actor: Member | str,
        *,
        hold_minutes: Optional[int] = None,
        label: Optional[str] = None,
    ) -> RunnerLease:
        return await self.ctx.store.call(self._update, lease.id, actor, hold_minutes, label)

    def _update(
        self,
        lease_id: str,
        actor: Member | str,
        hold_minutes: Optional[int],
        label: Optional[str],
    ) -> RunnerLease:
        """Change what a live lease's owner may change: how long it is held once
        released (or, if held, from now) and its label."""
        store = self.ctx.store
        lease = store.runner_lease(lease_id)
        if lease is None or not lease.live:
            raise LeaseError(404, "not_found", "No such live lease.")
        fields: dict[str, Any] = {}
        if hold_minutes is not None:
            pool = store.pool(lease.pool_id or lease.pools[0])
            settings = pool_settings(pool) if pool else model.PoolSettings()
            if not 0 <= hold_minutes <= settings.hold.max_minutes:
                raise LeaseError(
                    400,
                    "invalid_hold",
                    f"A hold here is 0 to {settings.hold.max_minutes} minutes.",
                )
            fields["hold_minutes"] = hold_minutes
            if lease.state == LEASE_HELD:
                fields["hold_until"] = self.ctx.clock() + hold_minutes * 60
        if label is not None:
            fields["label"] = label[:MAX_LABEL]
        if not fields:
            return lease
        updated = store.update_lease(lease.id, expect=LEASE_LIVE, **fields)
        if hold_minutes is not None:
            self.ctx.audit(actor, "lease.hold_set", lease.id, minutes=hold_minutes)
        return updated or lease

    async def resume(self, lease: RunnerLease, actor: Member | str) -> RunnerLease:
        return await self.ctx.store.call(self._resume, lease.id, actor)

    def _resume(self, lease_id: str, actor: Member | str) -> RunnerLease:
        """Take a held lease back on its own runner, so its disk is where it left it.

        A parked one comes back from its snapshot, or in the sandbox it was
        suspended in; one still being suspended comes back once that is done.
        """
        store = self.ctx.store
        lease = store.runner_lease(lease_id)
        if lease is None or not lease.live:
            raise LeaseError(404, "not_found", "No such live lease.")
        if lease.state == LEASE_PARKED:
            return self.suspender.resume(lease, actor) or self._unpark(lease, actor)
        if lease.state == LEASE_SAVING:
            self.suspender.want(lease)
            return lease
        if lease.state != LEASE_HELD:
            return lease
        resumed = store.update_lease(
            lease.id,
            expect=(LEASE_HELD,),
            state=LEASE_ACTIVE,
            hold_until=0,
            last_active_at=self.ctx.clock(),
            detail="",
        )
        # The next save starts over, with all its tries.
        snapshots.remove_unfinished(self.ctx, lease.id)
        self.ctx.audit(actor, "lease.resume", lease.id)
        return resumed or lease

    def _unpark(self, lease: RunnerLease, actor: Member | str) -> RunnerLease:
        """Put a parked lease back in line; placed, it starts from its snapshot."""
        store = self.ctx.store
        now = self.ctx.clock()
        waiting = store.update_lease(
            lease.id,
            expect=(LEASE_PARKED,),
            state=LEASE_WAITING,
            parked_until=0,
            requested_at=now,
            last_active_at=now,
            detail="",
        )
        self.ctx.audit(actor, "lease.resume", lease.id)
        if waiting is None:
            return store.runner_lease(lease.id) or lease
        member = store.member(lease.owner_id)
        if member is not None:
            self._place_in_turn(waiting, member)
        self.wake()
        return store.runner_lease(lease.id) or waiting

    def _try_place(self, lease: RunnerLease, member: Member) -> Plan:
        fork = fork_leases.waiting_fork(self, lease)
        if fork is not None:
            on_copy = fork_leases.plan_on_copy(self, lease, fork)
            if on_copy.placed:
                self._place(lease, member, on_copy)
            return on_copy
        try:
            need = model.parse_requires(lease.requires)
        except model.PoolError:
            need = model.Requires()
        views = self.views(member, lease.pools)
        result = plan_balanced(views, need) if lease.balance else plan(views, need)
        if result.placed:
            self._place(lease, member, result)
        return result

    def _place_in_turn(
        self, lease: RunnerLease, member: Member, result: Optional[Plan] = None
    ) -> Plan:
        """Place the waiting ``lease`` after every older lease that could take its runner.

        ``result`` is a plan already made for it; it is taken as is when no older
        lease waits on any pool the lease could reach. Otherwise those leases
        try first, oldest first, and ``lease`` is planned again on what is left.
        """
        ahead = self._waiting_ahead(lease)
        if result is not None and result.placed and not ahead:
            self._place(lease, member, result)
            return result
        for other in ahead:
            self._place_waiting(other)
        return self._try_place(lease, member)

    def _waiting_ahead(self, lease: RunnerLease) -> list[RunnerLease]:
        """The waiting leases older than ``lease`` that compete for its runners, oldest first.

        A runner serves one pool, so two leases compete when they share a pool,
        and through a chain of shared pools: an older lease that shares a pool
        with one that shares a pool with ``lease`` keeps its turn on both.
        """
        mine = (lease.requested_at, lease.id)
        older = [
            other
            for other in self.ctx.store.runner_leases(states=(LEASE_WAITING,), limit=1000)
            if other.id != lease.id and (other.requested_at, other.id) < mine
        ]
        reach = set(lease.pools)
        kept: set[str] = set()
        grew = True
        while grew:
            grew = False
            for other in older:
                if other.id not in kept and reach.intersection(other.pools):
                    kept.add(other.id)
                    reach.update(other.pools)
                    grew = True
        return [other for other in older if other.id in kept]

    def _place_waiting(self, lease: RunnerLease) -> Optional[Plan]:
        """One waiting lease's turn: placed, refused, ended, or told what it waits on.

        ``None`` when the lease was ended without a plan (its owner or a pool is gone).
        """
        store = self.ctx.store
        member = store.member(lease.owner_id)
        if member is None or not member.is_active:
            if not (lease.snapshot_id and snapshots.ready(self.ctx, lease.snapshot_id)):
                self._end(lease, END_CANCELLED, "leases")
            else:
                self._park(lease, lease.snapshot_id, "")
            return None
        if any(store.pool(p) is None for p in lease.pools):
            self._end(lease, END_POOL_REMOVED, "leases")
            return None
        result = self._try_place(lease, member)
        if result.unsatisfiable:
            self._park_or_fail(
                lease, "unsatisfiable", _UNSATISFIABLE_DETAIL if lease.snapshot_id else ""
            )
        elif not result.placed:
            waiting_on = ", ".join(f"{s.pool}: {s.outcome}" for s in result.steps)
            if waiting_on != lease.detail:
                store.update_lease(lease.id, expect=(LEASE_WAITING,), detail=waiting_on)
        return result

    # -- commands ----------------------------------------------------------------------------
    async def exec(
        self,
        lease: RunnerLease,
        member: Member,
        command: str,
        timeout: float,
        *,
        upload_id: str = "",
        collect: Sequence[str] = (),
    ) -> LeaseExec:
        return await self.ctx.store.call(
            self._exec, lease.id, member, command, timeout, upload_id, tuple(collect)
        )

    def _exec(
        self,
        lease_id: str,
        member: Member,
        command: str,
        timeout: float,
        upload_id: str = "",
        collect: tuple[str, ...] = (),
    ) -> LeaseExec:
        """Queue ``command`` in the lease's folder on its runner (runs under the store).

        ``upload_id`` names an upload of this lease to unpack first; ``collect`` the
        paths the runner packs and stores once the command ends (:mod:`.transfers`).
        """
        store = self.ctx.store
        lease = store.runner_lease(lease_id)
        if lease is None or lease.owner_id != member.id:
            raise LeaseError(404, "not_found", "No such lease.")
        if lease.state not in (LEASE_ACTIVE, LEASE_HELD):
            raise LeaseError(
                409,
                "lease_not_running",
                "The lease is not on a runner yet; wait until it is active.",
            )
        if lease.state == LEASE_HELD:
            self._resume(lease.id, member)
        if not command.strip() or len(command) > MAX_COMMAND_CHARS:
            raise LeaseError(
                400, "invalid_command", f"A command is 1 to {MAX_COMMAND_CHARS} characters."
            )
        if not 1 <= timeout <= MAX_EXEC_SECONDS:
            raise LeaseError(
                400, "invalid_timeout", f"A timeout is 1 to {MAX_EXEC_SECONDS} seconds."
            )
        if upload_id and not transfers.has_upload(self.ctx, lease.id, upload_id):
            raise LeaseError(404, "upload_not_found", "No such upload for this lease.")
        try:
            paths = transfers.collect_paths(collect)
        except ValueError as exc:
            raise LeaseError(400, "invalid_collect", str(exc)) from None
        made = store.create_exec(
            lease.id, member.id, command, timeout, upload_id=upload_id, collect=paths
        )
        payload: dict[str, Any] = {
            "lease_id": lease.id,
            "exec_id": made.id,
            "command": command,
            "timeout": timeout,
        }
        if upload_id:
            payload["upload_id"] = upload_id
        if paths:
            payload["collect"] = list(paths)
        work_id = store.enqueue_work(
            lease.runner_id, lease.id, ACTION_LEASE_EXEC, payload, supersede=False
        )
        store.set_exec_work(made.id, work_id)
        store.update_lease(lease.id, expect=(LEASE_ACTIVE,), last_active_at=self.ctx.clock())
        self.queue.notify(lease.runner_id)
        self.ctx.audit(member, "lease.exec", lease.id, exec_id=made.id, command=command[:200])
        return store.lease_exec(made.id) or made

    def _exec_reported(
        self,
        lease: Optional[RunnerLease],
        runner_id: str,
        ok: bool,
        detail: str,
        outcome: dict[str, Any],
    ) -> None:
        exec_id = str(outcome.get("exec_id") or "")
        if not exec_id or lease is None or lease.runner_id != runner_id:
            return
        self.ctx.store.finish_exec(
            exec_id,
            ok=ok,
            exit_code=outcome.get("exit_code"),
            output=str(outcome.get("output") or ""),
            detail=detail,
        )
        self.ctx.store.update_lease(
            lease.id, expect=(LEASE_ACTIVE,), last_active_at=self.ctx.clock()
        )
        self._exec_finished(exec_id)

    def _fail_execs(self, lease_id: str) -> None:
        """The lease is off its runner: nothing will answer the commands still open."""
        why = "The lease ended before the command did."
        for exec_id in self.ctx.store.fail_open_execs(lease_id, why):
            self._exec_finished(exec_id)

    def _exec_finished(self, exec_id: str) -> None:
        waiter = self._exec_waiters.get(exec_id)
        if waiter is not None:
            waiter.set()

    async def wait_exec(self, exec_id: str, seconds: float) -> Optional[LeaseExec]:
        """The exec once it finishes or ``seconds`` pass, whichever is first.

        The report may land on another server process, so the store is read again
        every :data:`EXEC_RECHECK_SECONDS` as well as when this process hears it.
        """
        store = self.ctx.store
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, seconds)
        waiter = self._exec_waiters.setdefault(exec_id, asyncio.Event())
        try:
            while True:
                found = await store.call(store.lease_exec, exec_id)
                left = deadline - loop.time()
                if found is None or found.finished or left <= 0:
                    return found
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(waiter.wait(), timeout=min(left, EXEC_RECHECK_SECONDS))
        finally:
            self._exec_waiters.pop(exec_id, None)

    # -- snapshots -------------------------------------------------------------------------
    def _snapshot_days(self, lease: RunnerLease) -> int:
        """How many days a snapshot of ``lease`` is kept; 0 when its pool saves none.

        In a pool of cloud sandboxes their setting says, for the chats in them.
        """
        settings = self.suspender.cloud_settings(lease.pool_id)
        if settings is not None and self.suspender.sandbox_of(lease):
            return settings.snapshot_days if lease.kind == LEASE_WORKSPACE else 0
        pool = self.ctx.store.pool(lease.pool_id) if lease.pool_id else None
        rules = pool_settings(pool) if pool else None
        return rules.snapshot_retention_days if rules is not None and rules.snapshots else 0

    def _put_away(self, lease: RunnerLease, reason: str, actor: Member | str) -> RunnerLease:
        """``lease`` is idle and its runner is to let it go: suspend it, else save it, else
        end it for ``reason``."""
        suspended = self.suspender.begin(lease, actor)
        if suspended is not None:
            return suspended
        # Borrowed for a step, a lease has nothing to come back to.
        if (lease.kind == LEASE_WORKSPACE or lease.state == LEASE_HELD) and self.save_if_on(lease):
            return self.ctx.store.runner_lease(lease.id) or lease
        return self._end(lease, reason, actor)

    def save_if_on(self, idle: RunnerLease) -> bool:
        """Snapshot a lease its runner is to let go; False when its pool keeps none."""
        if not self._snapshot_days(idle):
            return False
        moved = self.ctx.store.update_lease(
            idle.id,
            expect=(LEASE_ACTIVE, LEASE_HELD),
            state=LEASE_SAVING,
            hold_until=0,
            detail="",
        )
        if moved is not None:
            self._ask_save(moved)
        return True

    def copy_if_on(self, suspending: RunnerLease) -> bool:
        """Snapshot a lease whose sandbox is being suspended; False when its pool keeps none."""
        if not self._snapshot_days(suspending):
            return False
        # What earlier tries left; the snapshot it parked on last stays until this one is in.
        snapshots.remove_for_lease(self.ctx, suspending.id, keep=suspending.snapshot_id)
        self._ask_save(suspending)
        return True

    def stop_saving(self, lease: RunnerLease) -> None:
        """Stop waiting for the lease's snapshot being saved."""
        self.ctx.store.drop_work(lease.id, [ACTION_LEASE_SAVE])
        snapshots.remove_unfinished(self.ctx, lease.id)

    def leave_to_snapshot(self, lease: RunnerLease) -> None:
        """Take a lease its snapshot already holds off its runner."""
        self._queue_end(lease, lease.runner_id)
        self._park(lease, lease.snapshot_id, "")

    def _ask_save(self, saving: RunnerLease) -> None:
        """Ask the lease's runner to snapshot its folder."""
        payload = snapshots.begin(self.ctx, saving)
        self.ctx.store.enqueue_work(saving.runner_id, saving.id, ACTION_LEASE_SAVE, payload)
        self.queue.notify(saving.runner_id)

    def _save_failed(self, lease: RunnerLease, runner_id: str, detail: str) -> None:
        """A save that failed is tried again: ending the lease deletes the only copy.

        The lease is held meanwhile, so its owner can take it back, and it is saved
        again a little later each time (:data:`SAVE_ATTEMPTS`).
        """
        self.ctx.store.bump_counter("pcs_snapshot_failures_total", lease.pool_id, "save")
        failed = snapshots.unfinished(self.ctx, lease.id)
        if failed < SAVE_ATTEMPTS:
            again = self.ctx.clock() + SAVE_RETRY_SECONDS * 2 ** max(0, failed - 1)
            self.ctx.store.update_lease(
                lease.id,
                expect=(LEASE_SAVING,),
                state=LEASE_HELD,
                hold_until=again,
                detail=detail,
            )
            return
        self._park_or_fail(lease, END_SNAPSHOT_FAILED, detail, "runner:" + runner_id)

    def _park_or_fail(
        self, lease: RunnerLease, reason: str, detail: str, actor: Member | str = "leases"
    ) -> RunnerLease:
        """``lease`` cannot go on where it is: park it on its last snapshot, else fail it."""
        if lease.snapshot_id and snapshots.ready(self.ctx, lease.snapshot_id):
            parked = self._park(lease, lease.snapshot_id, detail or PARKED_LOST_DETAIL)
            if parked is not None:
                if lease.runner_id and reason != END_RUNNER_LOST:
                    self._queue_end(lease, lease.runner_id)
                return parked
        if detail:
            lease = self.ctx.store.update_lease(lease.id, detail=detail) or lease
        return self._end(lease, reason, actor, failed=True)

    def _park(self, lease: RunnerLease, snapshot_id: str, detail: str) -> Optional[RunnerLease]:
        """Take ``lease`` off its runner, its sandbox or the line, keeping only ``snapshot_id``."""
        store = self.ctx.store
        pool = store.pool(lease.pool_id) if lease.pool_id else None
        cloud = self.suspender.cloud_settings(lease.pool_id)
        # A snapshot already saved is kept its time also where no more are saved now.
        days = (cloud.snapshot_days if cloud else 0) or (
            pool_settings(pool) if pool else model.PoolSettings()
        ).snapshot_retention_days
        parked = store.update_lease(
            lease.id,
            expect=(*LEASE_PLACED, LEASE_WAITING, LEASE_PARKED),
            state=LEASE_PARKED,
            runner_id="",
            snapshot_id=snapshot_id,
            parked_until=self.ctx.clock() + days * DAY_SECONDS,
            hold_until=0,
            detail=detail,
        )
        if parked is not None:
            snapshots.remove_for_lease(self.ctx, lease.id, keep=snapshot_id)
            self._fail_execs(lease.id)
            store.drop_work(lease.id, [a for a in LEASE_ACTIONS if a != ACTION_LEASE_END])
            self.wake()
        return parked

    def without_sandbox(self, lease: RunnerLease, detail: str, *, wanted: bool) -> bool:
        """Park ``lease``, whose suspended sandbox goes, on its snapshot; False without one.

        ``wanted``: its owner is waiting for it, so it goes on to a new sandbox at once.
        """
        if not snapshots.ready(self.ctx, lease.snapshot_id):
            return False
        parked = self._park(lease, lease.snapshot_id, detail)
        if parked is not None and wanted:
            self._unpark(parked, "leases")
        return parked is not None

    async def touch(self, lease: RunnerLease) -> None:
        store = self.ctx.store
        await store.call(
            store.update_lease, lease.id, expect=(LEASE_ACTIVE,), last_active_at=self.ctx.clock()
        )

    async def end(self, lease: RunnerLease, reason: str, actor: Member | str) -> RunnerLease:
        return await self.ctx.store.call(self._end_by_id, lease.id, reason, actor)

    def _end_by_id(self, lease_id: str, reason: str, actor: Member | str) -> RunnerLease:
        lease = self.ctx.store.runner_lease(lease_id)
        if lease is None:
            raise LeaseError(404, "not_found", "No such lease.")
        return self._end(lease, reason, actor)

    def end_failed(self, lease: RunnerLease, reason: str, detail: str) -> RunnerLease:
        """End ``lease`` as failed, saying why (runs under the store)."""
        lease = self.ctx.store.update_lease(lease.id, detail=detail) or lease
        return self._end(lease, reason, "leases", failed=True)

    def finish(
        self, lease: RunnerLease, reason: str, actor: Member | str, *, failed: bool = False
    ) -> RunnerLease:
        """End ``lease`` for good (runs under the store)."""
        return self._end(lease, reason, actor, failed=failed)

    def _end(
        self, lease: RunnerLease, reason: str, actor: Member | str, *, failed: bool = False
    ) -> RunnerLease:
        store = self.ctx.store
        if not lease.live:
            return lease
        ended = store.update_lease(
            lease.id,
            expect=LEASE_LIVE,
            state=LEASE_FAILED if failed else LEASE_ENDED,
            end_reason=reason,
            ended_at=self.ctx.clock(),
            hold_until=0,
        )
        if ended is None:
            return store.runner_lease(lease.id) or lease
        # Its sandbox, if one was ever suspended for it, is killed on the next pass.
        store.delete_suspension(lease.id)
        if lease.runner_id and lease.state in LEASE_PLACED and reason != END_RUNNER_LOST:
            self._queue_end(lease, lease.runner_id)
        if failed:
            store.bump_counter("pcs_lease_failures_total", lease.pool_id, reason)
            self.ctx.audit(actor, "lease.failed", lease.id, reason=reason)
        else:
            self.ctx.audit(actor, "lease.end", lease.id, reason=reason)
        snapshots.remove_for_lease(self.ctx, lease.id)
        transfers.remove_for_lease(self.ctx, lease.id)
        self._fail_execs(lease.id)
        for child in store.runner_leases(parent_id=lease.id):
            self._end(child, END_PARENT_ENDED, actor)
        self.wake()
        return ended

    def _queue_end(self, lease: RunnerLease, runner_id: str) -> None:
        """Tell ``runner_id`` the lease is done there for good, with the pool's cleanup.

        Only an end for good comes here: a release into a hold keeps the runner
        and its folder. ``purge`` asks the runner to remove every container and
        volume the lease ran, not only its folder; a pool that retires runners
        also retires this one (:meth:`_retire`).
        """
        store = self.ctx.store
        pool = store.pool(lease.pool_id) if lease.pool_id else None
        settings = pool_settings(pool) if pool else model.PoolSettings()
        payload: dict[str, Any] = {"lease_id": lease.id}
        if settings.cleanup.purge:
            payload["purge"] = True
        store.enqueue_work(runner_id, lease.id, ACTION_LEASE_END, payload)
        self.queue.notify(runner_id)
        if pool is not None and settings.retires_runners:
            self._retire(runner_id, pool, lease.id)

    def _retire(self, runner_id: str, pool: Pool, lease_id: str) -> None:
        """Serve no other lease on the runner; it exits once idle and the sweep retires it.

        Only a runner an autoscaler started: one enrolled into ``pool`` that is no
        member's desktop and not one of the static pool's hand-registered runners,
        which nothing would replace.
        """
        store = self.ctx.store
        runner = store.runner(runner_id)
        if (
            runner is None
            or runner.retiring
            or runner.desktop
            or runner.ephemeral
            or runner.pool_id != pool.id
            or pool.id == store.static_pool_id()
        ):
            return
        if store.set_runner_retiring(runner_id):
            self.ctx.audit("leases", "runner.retire", runner_id, pool=pool.id, lease=lease_id)

    # -- the runner's side -------------------------------------------------------------------
    def on_report(
        self,
        runner_id: str,
        lease_id: str,
        action: str,
        ok: bool,
        detail: str,
        outcome: Optional[dict[str, Any]] = None,
    ) -> None:
        """A runner reported ``action`` for ``lease_id`` (runs under the store)."""
        store = self.ctx.store
        lease = store.runner_lease(lease_id)
        if action == ACTION_LEASE_EXEC:
            self._exec_reported(lease, runner_id, ok, detail, outcome or {})
            return
        if action == ACTION_LEASE_STOP:
            return
        if lease is None or lease.runner_id != runner_id:
            return
        if action == ACTION_LEASE_SAVE:
            saved = store.lease_snapshots(lease.id)
            newest = saved[-1].id if saved else ""
            stored = newest != lease.snapshot_id and snapshots.ready(self.ctx, newest)
            if self.suspender.on_copied(lease, newest if stored else "", detail):
                return
            if lease.state == LEASE_SAVING and stored:
                # Stored is stored, also when the runner lost the answer that said so.
                # The folder goes with the runner's slot; the snapshot is what stays.
                self.leave_to_snapshot(replace(lease, snapshot_id=newest))
            elif lease.state == LEASE_SAVING:
                self._save_failed(lease, runner_id, detail)
            return
        if action == suspend.ACTION_LEASE_SUSPEND:
            self.suspender.on_report(lease, ok, detail)
            return
        if action == ACTION_LEASE_START:
            if ok:
                self.suspender.on_started(lease.id)
                store.update_lease(
                    lease.id,
                    expect=(LEASE_STARTING,),
                    state=LEASE_ACTIVE,
                    started_at=self.ctx.clock(),
                    last_active_at=self.ctx.clock(),
                    detail="",
                )
            elif not self.suspender.start_failed(lease, detail):
                self._park_or_fail(lease, END_START_FAILED, detail, "runner:" + runner_id)

    # -- the sweep ---------------------------------------------------------------------------
    def sweep(self) -> dict[str, int]:
        """End expired holds, hold idle leases, fail lost ones, place waiting ones.

        Also removes spent ephemeral runners once they have gone quiet. A lease
        whose runner is not back since the server started is left as it is until
        the runner returns or is lost.

        Runs under the store. What it did, by kind, for the caller's log and tests.
        """
        store = self.ctx.store
        now = self.ctx.clock()
        did = {"expired": 0, "idled": 0, "lost": 0, "placed": 0, "retired": 0}
        stop_disabled(self)
        runners = {r.id: r for r in store.runners()}
        lost_runners: dict[str, str] = {}
        for lease in store.runner_leases(states=LEASE_PLACED, limit=10000):
            runner = runners.get(lease.runner_id)
            gone = runner is None or runner.status != "active"
            if not gone and runner is not None:
                gone = self.lead.unseen(runner.last_seen_at) > RUNNER_LOST_SECONDS
                if self.lead.awaits(runner.last_seen_at, RUNNER_LOST_SECONDS):
                    continue
            if gone and self.suspender.excuses(lease, now):
                continue
            if gone:
                self._park_or_fail(lease, END_RUNNER_LOST, "")
                lost_runners[lease.runner_id] = lease.pool_id
                did["lost"] += 1
            elif lease.state == LEASE_HELD and lease.hold_until and lease.hold_until <= now:
                if self.suspender.being_copied(lease):
                    continue
                store.bump_counter("pcs_holds_expired_total", lease.pool_id)
                self._put_away(lease, END_HOLD_EXPIRED, "leases")
                did["expired"] += 1
            elif (
                lease.state == LEASE_ACTIVE
                and lease.idle_minutes
                and now - lease.last_active_at > lease.idle_minutes * 60
                and not store.has_open_execs(lease.id)
            ):
                self._release(lease.id, "leases", True)
                did["idled"] += 1
        for pool_id in lost_runners.values():
            store.bump_counter("pcs_runners_lost_total", pool_id)
        for lease in store.runner_leases(states=(LEASE_PARKED,), limit=10000):
            if lease.parked_until and lease.parked_until <= now:
                if store.suspension(lease.id) is not None:
                    self.suspender.let_go(lease, suspend.END_SUSPEND_EXPIRED)
                else:
                    self._end(lease, END_SNAPSHOT_EXPIRED, "leases")
                did["expired"] += 1
        busy = store.runner_lease_load()
        asleep = self.suspender.runner_ids()
        for runner in runners.values():
            # A spent ephemeral runner exits after its lease; its row goes once it is quiet.
            if (
                runner.ephemeral
                and runner.draining
                and not busy.get(runner.id)
                and runner.id not in asleep
                and self.lead.unseen(runner.last_seen_at) > ONLINE_SECONDS
                and not self.lead.awaits(runner.last_seen_at, RUNNER_LOST_SECONDS)
            ):
                store.delete_runner(runner.id)
                did["retired"] += 1
        did["retired"] += self._sweep_retiring(runners.values(), busy)
        # Oldest first: the line a waiting lease's ``availability.position`` reports.
        for lease in store.runner_leases(states=(LEASE_WAITING,), limit=1000):
            result = self._place_waiting(lease)
            if result is not None and result.placed:
                did["placed"] += 1
        return did

    def _sweep_retiring(self, runners: Iterable[Runner], busy: dict[str, int]) -> int:
        """Retire each retiring runner gone idle; forget retired ones the scaler has had.

        Idle is no placed lease and no work it has not reported (its ``lease_end``
        above all), or unseen past :data:`RUNNER_LOST_SECONDS`.
        """
        store = self.ctx.store
        open_work = store.runners_with_open_work()
        retired = 0
        for runner in runners:
            if runner.status == STATUS_RETIRED:
                if self.lead.unseen(runner.last_seen_at) > RETIRED_KEEP_SECONDS:
                    store.delete_runner(runner.id)
                continue
            if not runner.retiring or busy.get(runner.id):
                continue
            lost = self.lead.unseen(runner.last_seen_at) > RUNNER_LOST_SECONDS
            if runner.id in open_work and not lost:
                continue
            if store.retire_runner(runner.id):
                self.ctx.audit("leases", "runner.retired", runner.id, pool=runner.pool_id)
                retired += 1
        return retired

    # -- the loop ----------------------------------------------------------------------------
    def wake(self) -> None:
        self._wake.set()

    async def member_changed(self, member_id: str) -> None:
        """An admin disabled or enabled the member: what they have open follows at once."""
        self.wake()
        if self.sessions is not None:
            await self.sessions.recheck_member(member_id)

    def begin(self) -> None:
        if self._task is None:
            self._closing = False
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def close(self) -> None:
        self._closing = True
        self._wake.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        store = self.ctx.store
        with contextlib.suppress(Exception):
            await store.call(self.lead.release)

    async def tick(self) -> None:
        """One turn of the loop: sweep, if this process leads."""
        store = self.ctx.store
        if await store.call(self.lead.hold):
            await store.call(self.sweep)

    async def run(self) -> None:
        while not self._closing:
            self._wake.clear()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad sweep never ends the loop
                logger.exception("Kiro Crew Server: a lease sweep failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=SWEEP_SECONDS)


def _candidate(
    runner: Runner, *, used: int, online: bool, pool_labels: tuple[str, ...] = ()
) -> Candidate:
    """Placement's view of ``runner``: its slots, labels and the isolations it is offered for.

    The offered isolations ride in the facts placement matches (``isolations``),
    added here from the admin's settings, never from what the runner reports.
    Its labels are its own, its pool's and the tags its facts give it
    (``model.system_tags``).
    """
    offered = runner_settings.offered_isolations(runner.info, runner.settings)
    return Candidate(
        id=runner.id,
        name=runner.name,
        capacity=runner_settings.effective_capacity(runner.capacity, offered),
        used=used,
        online=online,
        labels=effective_labels(runner, pool_labels),
        facts={**runner.facts, "isolations": offered},
        weight=_weight(runner),
        draining=runner.draining,
    )


def effective_labels(runner: Runner, pool_labels: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Every label a lease can ask ``runner`` for: its own, its pool's and its facts' tags."""
    return tuple(sorted({*runner.labels, *pool_labels, *model.system_tags(runner.facts)}))


def _weight(runner: Runner) -> int:
    """A runner's placement weight: a ``weight=N`` label, else 1."""
    for label in runner.labels:
        if label.startswith("weight="):
            with contextlib.suppress(ValueError):
                return max(1, min(100, int(label.split("=", 1)[1])))
    return 1


__all__ = [
    "ACTION_LEASE_END",
    "ACTION_LEASE_EXEC",
    "ACTION_LEASE_SAVE",
    "ACTION_LEASE_START",
    "LEASE_ACTIONS",
    "LeaseError",
    "LeaseService",
    "Requested",
    "admits",
    "pool_settings",
    "LEASE_WORKSPACE",
]
