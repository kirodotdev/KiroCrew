"""Suspending an idle chat's cloud sandbox and bringing it back.

A cloud sandbox serves one lease and goes when that lease ends. With
``suspend_days`` set (:class:`~.cloud_sandboxes.CloudSettings`), a ``workspace``
lease whose hold runs out keeps its sandbox instead: the provider pauses it, the
lease is ``parked`` on it, and resuming the lease brings the same sandbox back
with its files. The provider half is E2B's pause and connect calls
(:mod:`.cloud_e2b`), so any service speaking them works.

The steps, one ``lease_suspensions`` row each (:mod:`.store_suspend`):

1. :meth:`Suspender.begin`: the lease is ``saving`` and its runner is asked to
   stop the chat's agents and take its secrets back (``quieting``), so neither a
   sign-in nor a secret is in what the provider stores.
2. The runner reports, and where the pool saves snapshots (``snapshot_days``, on by
   default) it saves one of the chat's folder (``copying``). A chat asked for
   meanwhile does not wait for that, and one that cannot be saved is suspended
   all the same.
3. The cloud loop pauses the sandbox (``pausing``), and the
   lease is ``parked`` for ``suspend_days`` (``suspended``).
4. :meth:`Suspender.resume`: the lease is ``starting`` on the runner it had
   (``resuming``). The loop connects the sandbox (``waking``) and asks its runner
   to start the lease again: the folder is there, and the agents start on the
   sign-ins and secrets the server holds now.

A sandbox only ever returns to its own lease: the row binds the two, and ending
the lease deletes the row, which has the loop kill the sandbox. A parked lease
that runs past its days, is the oldest past ``suspend_per_person`` or whose sandbox
the provider lost goes on parked on its snapshot, and ends if it has none.

Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Cloud
sandbox pools".
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Iterable, Optional, Protocol

import aiohttp

from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools import snapshots
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import CloudSettings, Sandbox
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_PARKED,
    LEASE_SAVING,
    LEASE_STARTING,
    LEASE_WORKSPACE,
    RunnerLease,
)
from kiro_crew.kirocrew_server.pools.store_suspend import (
    AWAKE,
    COPYING,
    PAUSING,
    QUIETING,
    RESUMING,
    SUSPENDED,
    SUSPENSION_BUSY,
    WAKING,
    Suspension,
)

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.pools.leases import LeaseService
    from kiro_crew.kirocrew_server.store import Member

logger = logging.getLogger(__name__)

ACTION_LEASE_SUSPEND = "lease_suspend"

END_SUSPEND_EXPIRED = "suspend_expired"
END_SUSPEND_LIMIT = "suspend_limit"
END_SANDBOX_GONE = "sandbox_gone"
GONE_DETAIL = "The sandbox this chat was suspended in is gone, and its files with it."
SAVED_DETAIL = "This chat's sandbox is gone. It goes on from its last saved files."

DAY_SECONDS = 86400.0
#: How long the runner has to stop the agents before the suspension is given up.
QUIET_SECONDS = 300.0
#: How long the runner has to save the chat's folder before it is suspended without.
COPY_SECONDS = 900.0
#: How long the provider has to pause a sandbox, or to bring it back and its runner to
#: start the lease again; asked every pass.
PROVIDER_SECONDS = 600.0
#: How long a chat waits for the pool to run fewer sandboxes before it is parked again:
#: short of ``session_wake.WAKE_WAIT_SECONDS``, so who sent the message is told why, and
#: of :data:`PROVIDER_SECONDS`, so one let in at the end still has time to come back.
FULL_WAIT_SECONDS = 240.0
#: A busy chat's sandbox is suspended this long before its lifetime would kill it.
LIFETIME_MARGIN_SECONDS = 120.0
#: A suspended sandbox found running for this long is paused again.
SETTLE_SECONDS = 120.0
#: What the provider keeps a paused sandbox past the day this server ends its lease.
RETENTION_SLACK_SECONDS = 3600
#: The sweep leaves a silent runner's lease to the cloud loop, which bounds each step,
#: until a step has lasted this long: then no loop is running.
EXCUSED_SECONDS = PROVIDER_SECONDS * 3
_PROVIDER_ERRORS = (ProviderError, aiohttp.ClientError, asyncio.TimeoutError)


class SuspendProvider(Protocol):
    async def pause(self, sandbox_id: str) -> None: ...

    async def keep_paused(self, sandbox_id: str, seconds: int) -> None: ...

    async def connect(self, sandbox_id: str, seconds: int) -> None: ...

    async def exists(self, sandbox_id: str) -> bool: ...

    async def extend(self, sandbox_id: str, seconds: int) -> None: ...


class Suspender:
    """The suspended leases of one server; the lease service owns it.

    Every method but :meth:`step` runs under the store.
    """

    def __init__(self, leases: LeaseService) -> None:
        self.leases = leases
        self.ctx = leases.ctx
        #: What the provider said it lacks, for the cloud loop too: a sandbox found gone here
        #: is not waited for again there.
        self.absences = cloud.Absences()

    # -- reading ---------------------------------------------------------------------------
    def cloud_settings(self, pool_id: str) -> Optional[CloudSettings]:
        """The pool's cloud setting while it is on; ``None`` otherwise."""
        row = self.ctx.store.pool_cloud(pool_id) if pool_id else None
        if row is None or not row.enabled:
            return None
        try:
            return cloud.parse_settings(row.config)
        except cloud.CloudError:
            return None

    def settings(self, pool_id: str) -> Optional[CloudSettings]:
        """The pool's cloud setting while it is on and suspends; ``None`` otherwise."""
        settings = self.cloud_settings(pool_id)
        return settings if settings is not None and settings.suspend_days else None

    def sandbox_of(self, lease: RunnerLease) -> str:
        """The cloud sandbox ``lease`` runs in, or ``""``."""
        store = self.ctx.store
        runner = store.runner(lease.runner_id) if lease.runner_id else None
        token = store.pool_token(runner.token_id) if runner is not None else None
        if runner is None or token is None or runner.status != "active":
            return ""
        return str(runner.name) if token.name == cloud.TOKEN_NAME_PREFIX + runner.name else ""

    def held_back(self, lease_id: str) -> Optional[Suspension]:
        """The lease's suspension while its sandbox is not back yet."""
        row = self.ctx.store.suspension(lease_id)
        return row if row is not None and row.state in SUSPENSION_BUSY else None

    def runner_ids(self) -> set[str]:
        """The runners asleep in a suspended sandbox: silent, and still their lease's."""
        return {
            row.runner_id for row in self.ctx.store.suspensions() if row.state in SUSPENSION_BUSY
        }

    def asleep(self, pool_id: str) -> set[str]:
        """The pool's sandboxes that are suspended, or on their way there or back."""
        return {
            row.sandbox_id
            for row in self.ctx.store.suspensions(pool_id)
            if row.state in SUSPENSION_BUSY
        }

    def being_copied(self, lease: RunnerLease) -> bool:
        """Whether another lease waits for a copy of ``lease``'s sandbox (:mod:`.cloud_forks`)."""
        sources = self.ctx.store.forking_sources()
        return bool(sources) and self.sandbox_of(lease) in sources

    def excuses(self, lease: RunnerLease, now: float) -> bool:
        """Whether a silent runner is expected of this placed lease."""
        row = self.held_back(lease.id)
        runner = self.ctx.store.runner(lease.runner_id)
        if row is None or runner is None or runner.status != "active":
            return False
        return now - row.changed_at <= EXCUSED_SECONDS

    # -- suspending ------------------------------------------------------------------------
    def begin(self, lease: RunnerLease, actor: Member | str) -> Optional[RunnerLease]:
        """Start suspending ``lease``'s sandbox; ``None`` when it cannot be."""
        from kiro_crew.kirocrew_server.pools.leases import ONLINE_SECONDS

        store = self.ctx.store
        if lease.kind != LEASE_WORKSPACE or self.settings(lease.pool_id) is None:
            return None
        box_id = self.sandbox_of(lease)
        runner = store.runner(lease.runner_id)
        if not box_id or runner is None or self.being_copied(lease):
            return None
        if self.leases.lead.unseen(runner.last_seen_at) > ONLINE_SECONDS:
            return None
        moved = store.update_lease(
            lease.id,
            expect=(LEASE_ACTIVE, LEASE_HELD),
            state=LEASE_SAVING,
            hold_until=0,
            detail="",
        )
        if moved is None:
            return None
        store.start_suspension(lease.id, lease.pool_id, box_id, lease.runner_id)
        store.enqueue_work(lease.runner_id, lease.id, ACTION_LEASE_SUSPEND, {"lease_id": lease.id})
        self.leases.queue.notify(lease.runner_id)
        self.ctx.audit(actor, "lease.suspend", lease.id, sandbox=box_id)
        return moved

    def on_report(self, lease: RunnerLease, ok: bool, detail: str) -> None:
        """The runner stopped the lease's agents, or could not."""
        store = self.ctx.store
        row = store.suspension(lease.id)
        if row is None or row.state != QUIETING:
            return
        if not ok:
            self.give_up(lease, detail)
        elif not row.wanted and self.leases.copy_if_on(lease):
            store.move_suspension(lease.id, (QUIETING,), COPYING)
        else:
            self._pause(lease.id)

    def on_copied(self, lease: RunnerLease, snapshot_id: str, detail: str) -> bool:
        """The runner stored ``snapshot_id`` of the lease being suspended, or could not
        (``""``); False when it was not being suspended."""
        store = self.ctx.store
        row = store.suspension(lease.id)
        if row is None or row.state not in (COPYING, PAUSING):
            return False
        if snapshot_id:
            store.update_lease(lease.id, snapshot_id=snapshot_id)
            snapshots.remove_for_lease(self.ctx, lease.id, keep=snapshot_id)
        else:
            self._not_copied(lease, detail)
        self._pause(lease.id)
        return True

    def _not_copied(self, lease: RunnerLease, why: str) -> None:
        self.leases.stop_saving(lease)
        self.ctx.store.bump_counter("pcs_snapshot_failures_total", lease.pool_id, "save")
        logger.warning("lease %s: suspended without a new snapshot (%s)", lease.id, why)

    def _pause(self, lease_id: str) -> None:
        """Nothing is left to do in the sandbox: have the loop pause it."""
        if self.ctx.store.move_suspension(lease_id, (QUIETING, COPYING), PAUSING):
            self._wake_loop()

    def _saved_since_used(self, lease: RunnerLease) -> bool:
        """Whether the lease's snapshot holds its folder as it is now."""
        saved = self.ctx.store.snapshot(lease.snapshot_id) if lease.snapshot_id else None
        return (
            saved is not None
            and snapshots.ready(self.ctx, saved.id)
            and saved.created_at >= lease.last_active_at
        )

    def give_up(self, lease: RunnerLease, detail: str) -> None:
        """The sandbox cannot be suspended: what an expired hold does without it.

        A chat already waiting to come back goes on in the sandbox it is in.
        """
        from kiro_crew.kirocrew_server.pools.leases import END_HOLD_EXPIRED

        store = self.ctx.store
        row = store.suspension(lease.id)
        if row is None or row.state not in (QUIETING, PAUSING):
            return
        logger.warning("lease %s: its sandbox was not suspended (%s)", lease.id, detail)
        if row.wanted:
            if self._start_again(lease, row):
                store.move_suspension(lease.id, (QUIETING, PAUSING), AWAKE)
            return
        store.delete_suspension(lease.id)
        if self._saved_since_used(lease):
            self.leases.leave_to_snapshot(lease)
            return
        held = store.update_lease(lease.id, expect=(LEASE_SAVING,), state=LEASE_HELD)
        if held is None:
            return
        if not self.leases.save_if_on(held):
            self.leases.finish(held, END_HOLD_EXPIRED, "leases")

    def _start_again(self, lease: RunnerLease, row: Suspension) -> bool:
        """Have the runner, awake in its sandbox, serve the lease's folder again."""
        from kiro_crew.kirocrew_server.pools.leases import ACTION_LEASE_START

        store = self.ctx.store
        starting = store.update_lease(
            lease.id,
            expect=(LEASE_SAVING, LEASE_STARTING),
            state=LEASE_STARTING,
            last_active_at=self.ctx.clock(),
        )
        if starting is None:
            return False
        payload = {"lease_id": lease.id, "kind": lease.kind, "owner": lease.owner_id}
        store.enqueue_work(row.runner_id, lease.id, ACTION_LEASE_START, payload)
        self.leases.queue.notify(row.runner_id)
        return True

    def _parked(self, row: Suspension, settings: CloudSettings) -> None:
        """The provider paused the sandbox: park its lease, or bring it back if wanted."""
        store = self.ctx.store
        now = self.ctx.clock()
        parked = store.update_lease(
            row.lease_id,
            expect=(LEASE_SAVING,),
            state=LEASE_PARKED,
            runner_id="",
            parked_until=now + settings.suspend_days * DAY_SECONDS,
            hold_until=0,
            detail="",
        )
        current = store.suspension(row.lease_id)
        if parked is None or current is None:
            # It ended meanwhile, which deleted the row: the loop kills the sandbox.
            return
        store.move_suspension(row.lease_id, (PAUSING,), SUSPENDED)
        if current.wanted:
            self.resume(parked, "leases")
            return
        self._evict(parked, settings.suspend_per_person)

    def _evict(self, newest: RunnerLease, keep: int) -> None:
        """Let the owner's longest suspended sandboxes in the pool past ``keep`` go."""
        store = self.ctx.store
        mine = [
            lease
            for row in store.suspensions(newest.pool_id)
            if row.state == SUSPENDED
            and (lease := store.runner_lease(row.lease_id)) is not None
            and lease.owner_id == newest.owner_id
            and lease.id != newest.id
        ]
        for lease in mine[: max(0, len(mine) + 1 - keep)]:
            self.let_go(lease, END_SUSPEND_LIMIT)

    def let_go(self, lease: RunnerLease, reason: str) -> None:
        """Give up a parked lease's sandbox, which the loop kills: the lease goes on parked
        on its snapshot, or ends for ``reason`` without one."""
        if self.leases.without_sandbox(lease, "", wanted=False):
            self.ctx.store.delete_suspension(lease.id)
            self._wake_loop()
        else:
            self.leases.finish(lease, reason, "leases")

    # -- resuming --------------------------------------------------------------------------
    def want(self, lease: RunnerLease) -> bool:
        """A lease still being suspended is asked for: it comes back once that is done.

        Its folder is not waited for: it stays in the sandbox, whose loop pauses it now.
        """
        store = self.ctx.store
        wanted = bool(store.want_suspension(lease.id))
        if store.move_suspension(lease.id, (COPYING,), PAUSING):
            self.leases.stop_saving(lease)
        if wanted:
            self._wake_loop()
        return wanted

    def resume(self, lease: RunnerLease, actor: Member | str) -> Optional[RunnerLease]:
        """Ask for a parked lease's sandbox back; ``None`` when it is parked on none."""
        from kiro_crew.kirocrew_server.pools.leases import LeaseError, admits, pool_settings

        store = self.ctx.store
        row = store.suspension(lease.id)
        if row is None or row.state != SUSPENDED:
            return None
        owner, pool = store.member(lease.owner_id), store.pool(lease.pool_id)
        if owner is None or pool is None or not admits(store, pool, pool_settings(pool), owner):
            raise LeaseError(
                403, "not_member", "This chat's owner may no longer use the pool it runs on."
            )
        starting = store.update_lease(
            lease.id,
            expect=(LEASE_PARKED,),
            state=LEASE_STARTING,
            runner_id=row.runner_id,
            parked_until=0,
            last_active_at=self.ctx.clock(),
            detail="",
        )
        if starting is None:
            return store.runner_lease(lease.id) or lease
        store.move_suspension(lease.id, (SUSPENDED,), RESUMING)
        self.ctx.audit(actor, "lease.resume", lease.id, sandbox=row.sandbox_id)
        self._wake_loop()
        return starting

    def on_started(self, lease_id: str) -> None:
        """The runner serves the lease again."""
        self.ctx.store.move_suspension(lease_id, (WAKING,), AWAKE)

    def start_failed(self, lease: RunnerLease, detail: str) -> bool:
        """The runner could not serve the lease in the sandbox it came back in: suspend
        that again, with its files; ``False`` when it was not coming back."""
        row = self.held_back(lease.id)
        settings = self.settings(lease.pool_id)
        if row is None or row.state != WAKING or settings is None:
            return False
        self._park_again(row, settings, f"The sandbox did not come back yet: {detail}"[:300])
        return True

    def lost(self, sandbox_id: str, pool_id: str) -> None:
        """``sandbox_id`` is gone for good: so is what was suspended in it."""
        for row in self.ctx.store.suspensions(pool_id):
            if row.sandbox_id == sandbox_id:
                self._fail(row, GONE_DETAIL)

    def _fail(self, row: Suspension, detail: str) -> None:
        store = self.ctx.store
        lease = store.runner_lease(row.lease_id)
        store.delete_suspension(row.lease_id)
        if lease is None or not lease.live or row.state == AWAKE:
            # An awake one's runner went with it, which the sweep sees to.
            return
        wanted = row.wanted or row.state in (RESUMING, WAKING)
        if self.leases.without_sandbox(lease, SAVED_DETAIL, wanted=wanted):
            return
        self.leases.finish(
            store.update_lease(lease.id, detail=detail) or lease,
            END_SANDBOX_GONE,
            "leases",
            failed=True,
        )

    def _wake_loop(self) -> None:
        from kiro_crew.kirocrew_server.pools.cloud_runners import EXTRA_KEY

        loop = self.ctx.extras.get(EXTRA_KEY)
        if loop is not None:
            loop.wake()

    # -- the cloud loop's half ---------------------------------------------------------------
    def before_lifetime(
        self, pool_id: str, boxes: Iterable[Sandbox], lifetime_seconds: float
    ) -> None:
        """Suspend the chats whose sandbox is about to reach its lifetime.

        The lifetime bounds how long a sandbox runs, so it starts over when one is
        brought back, and a chat in use then keeps its files.
        """
        if self.settings(pool_id) is None:
            return
        store = self.ctx.store
        now = self.ctx.clock()
        ending = {
            box.id
            for box in boxes
            if now >= box.started_at + lifetime_seconds - LIFETIME_MARGIN_SECONDS
        }
        if not ending:
            return
        for lease in store.runner_leases(
            pool_id=pool_id, states=(LEASE_ACTIVE, LEASE_HELD), limit=10000
        ):
            if self.sandbox_of(lease) in ending:
                self.begin(lease, "leases")

    async def step(
        self,
        provider: SuspendProvider,
        pool_id: str,
        settings: CloudSettings,
        boxes: Iterable[Sandbox],
        most: int,
    ) -> str:
        """Take each suspension of the pool one step on; the last provider error, or ``""``.

        ``most`` is how many sandboxes the pool may run (0 for no limit).
        """
        listed = {box.id: box for box in boxes}
        running = sum(1 for box in listed.values() if not box.paused)
        problem = ""
        rows = [r for r in self.ctx.store.suspensions(pool_id) if r.state != AWAKE]
        # Someone waits on the ones coming back.
        for row in sorted(rows, key=lambda r: r.state != RESUMING):
            box = listed.get(row.sandbox_id)
            missing = False
            if box is None:
                missing = self.absences.absent(row.sandbox_id, self.ctx.clock())
            else:
                self.absences.present(row.sandbox_id)
            # A connect that failed here may have brought it back all the same.
            up = box is not None and not box.paused
            try:
                if missing and await is_gone(provider, row.sandbox_id):
                    self._fail(row, GONE_DETAIL)
                    continue
                if row.state == RESUMING and most and running >= most and not up:
                    self._wait_for_room(row, settings, most)
                    continue
                if await self._advance(provider, row, settings, box) and not up:
                    running += 1
            except _PROVIDER_ERRORS as exc:
                if row.state == RESUMING and not up:
                    # It may be coming up: another let in now could be one too many.
                    running += 1
                problem = str(exc) or "the provider did not answer"
                self._overdue(row, settings, problem)
        return problem

    def _wait_for_room(self, row: Suspension, settings: CloudSettings, most: int) -> None:
        """The pool runs all the sandboxes it may: the chat waits for one to stop, for a while."""
        why = f"This pool is running all the sandboxes it may ({most})."
        if self.ctx.clock() - row.changed_at > FULL_WAIT_SECONDS:
            detail = f"{why} This chat's files are kept: try again once another chat has ended."
            self._park_again(row, settings, detail)
            return
        self.ctx.store.update_lease(
            row.lease_id, expect=(LEASE_STARTING,), detail=f"{why} Waiting for one to stop."
        )

    def unreached(self, pool_id: str, settings: CloudSettings, why: str) -> None:
        """The provider could not be asked on this pass.

        A chat waiting to come back is parked again in time all the same: left at that
        step, the sweep would take its silent runner for lost and end it. So is one on
        its way to sleep, whose sandbox may be paused already: the first pass that
        reaches the provider pauses it if it was not, or finds it gone.
        """
        for row in self.ctx.store.suspensions(pool_id):
            if row.state in (COPYING, RESUMING, WAKING):
                self._overdue(row, settings, why)
            elif row.state == PAUSING and self.ctx.clock() - row.changed_at > PROVIDER_SECONDS:
                self._parked(row, settings)

    async def _advance(
        self,
        provider: SuspendProvider,
        row: Suspension,
        settings: CloudSettings,
        box: Optional[Sandbox],
    ) -> bool:
        """One suspension's next provider call; whether it brought its sandbox back."""
        store = self.ctx.store
        now = self.ctx.clock()
        if row.state in (QUIETING, COPYING, WAKING):
            if box is not None and not box.paused:
                await _keep_alive(provider, box, now)
            self._overdue(row, settings, "the runner did not answer")
        elif row.state == PAUSING:
            if box is None or not box.paused:
                await provider.pause(row.sandbox_id)
            await self._keep(provider, row, now + settings.suspend_days * DAY_SECONDS)
            self._parked(row, settings)
        elif row.state == SUSPENDED:
            if box is None:
                return False
            if not box.paused:
                if now - row.changed_at <= SETTLE_SECONDS:
                    return False
                await provider.pause(row.sandbox_id)
            lease = store.runner_lease(row.lease_id)
            # The lease may be parked for longer than the provider was told: time the
            # server was off is given back to it, and a failed resume starts it over.
            if lease is not None and lease.parked_until > row.kept_until:
                await self._keep(provider, row, lease.parked_until)
        elif row.state == RESUMING:
            store.keep_suspension(row.lease_id, 0)
            await provider.connect(row.sandbox_id, cloud.KEEPALIVE_SECONDS)
            # A provider may keep the longer window it had while paused.
            await provider.extend(row.sandbox_id, cloud.KEEPALIVE_SECONDS)
            lease = store.runner_lease(row.lease_id)
            if lease is not None and store.suspension(row.lease_id) is not None:
                store.move_suspension(row.lease_id, (RESUMING,), WAKING)
                self._start_again(lease, row)
            return True
        return False

    async def _keep(self, provider: SuspendProvider, row: Suspension, until: float) -> None:
        """Have the provider keep the paused sandbox past ``until``; best effort."""
        now = self.ctx.clock()
        seconds = max(0, int(until - now)) + RETENTION_SLACK_SECONDS
        try:
            await provider.keep_paused(row.sandbox_id, seconds)
        except ProviderError as exc:
            logger.warning("sandbox %s: its time paused was not set (%s)", row.sandbox_id, exc)
            if exc.status in (0, 404, 429) or exc.status >= 500:
                # Asked again on the next pass. A 404 is no refusal: the sandbox was just
                # paused or listed, so what said it is not there was wrong.
                return
        self.ctx.store.keep_suspension(row.lease_id, now + seconds)

    def _overdue(self, row: Suspension, settings: CloudSettings, why: str) -> None:
        """Give up on a step that has taken too long."""
        store = self.ctx.store
        limit = {QUIETING: QUIET_SECONDS, COPYING: COPY_SECONDS}.get(row.state, PROVIDER_SECONDS)
        if self.ctx.clock() - row.changed_at <= limit:
            return
        lease = store.runner_lease(row.lease_id)
        if lease is None:
            store.delete_suspension(row.lease_id)
        elif row.state == COPYING:
            self._not_copied(lease, "it took too long")
            self._pause(lease.id)
        elif row.state in (QUIETING, PAUSING):
            self.give_up(lease, why)
        elif row.state in (RESUMING, WAKING):
            self._park_again(row, settings, f"The sandbox did not come back yet: {why}"[:300])

    def _park_again(self, row: Suspension, settings: CloudSettings, detail: str) -> None:
        """A sandbox that will not come back now keeps its files for another try."""
        store = self.ctx.store
        parked = store.update_lease(
            row.lease_id,
            expect=(LEASE_STARTING,),
            state=LEASE_PARKED,
            runner_id="",
            parked_until=self.ctx.clock() + settings.suspend_days * DAY_SECONDS,
            detail=detail,
        )
        if parked is not None:
            store.move_suspension(row.lease_id, (RESUMING, WAKING), SUSPENDED)


async def is_gone(provider: SuspendProvider, sandbox_id: str) -> bool:
    """Whether the provider says it has no such sandbox; an unanswered question is no."""
    try:
        return not await provider.exists(sandbox_id)
    except _PROVIDER_ERRORS:
        return False


async def _keep_alive(provider: SuspendProvider, box: Sandbox, now: float) -> None:
    if box.end_at - now < cloud.KEEPALIVE_SECONDS / 2:
        await provider.extend(box.id, cloud.KEEPALIVE_SECONDS)


__all__ = [
    "ACTION_LEASE_SUSPEND",
    "END_SANDBOX_GONE",
    "END_SUSPEND_EXPIRED",
    "END_SUSPEND_LIMIT",
    "SuspendProvider",
    "Suspender",
    "is_gone",
]
