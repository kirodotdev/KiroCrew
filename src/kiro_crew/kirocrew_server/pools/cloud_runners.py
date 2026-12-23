"""The loop that starts and stops a cloud sandbox pool's runners (:mod:`.cloud_sandboxes`).

Every :data:`PASS_SECONDS` (or sooner when woken), one server process (the
holder of the ``cloud-sandboxes`` leader lease, so replicas never both start
sandboxes) walks each pool whose cloud setting is on:

1. lists the pool's sandboxes at the provider, by the metadata it starts them
   with (the pool's id and this server's tag, so two servers sharing a key never
   touch each other's);
2. reads the pool's demand and runners, revokes each sandbox enrollment token
   once used, and revokes (token and runner) any runner that enrolled with a
   sandbox's token under another name or whose sandbox is gone, which a provider
   is believed on only once it has said so for a while (``Absences``);
3. applies :func:`~.cloud_sandboxes.plan`: timeout extensions, then kills, then
   starts. One the provider will not extend or stop never holds up the others. A start creates the sandbox, mints its one-use enrollment token and
   runs the runner in it; a runner that fails to start takes its sandbox down.

A chat whose hold ran out has its sandbox suspended rather than killed when the
setting says so: :mod:`.suspend` moves each of those on between steps 1 and 2, and
the plan never sees a sandbox that is asleep or on its way there or back.

A lease asked for as a copy of another's sandbox gets it from :mod:`.cloud_forks`,
which each pass hands the pool to before the plan, and the plan never touches
those copies either.

A pool whose setting is turned off or removed (or the pool deleted) has every
sandbox of its stopped on the next pass, with the key the loop last used. What
each pool's last pass did is :attr:`CloudRunners.status`, which the admin route
shows. Every start and stop is an audit row.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import secrets
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Iterable, Optional, Protocol

import aiohttp

from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools.cloud_e2b import (
    E2BProvider,
    ProviderError,
    pin_key,
    provider_session,
)
from kiro_crew.kirocrew_server.pools.cloud_forks import SandboxForks, not_copies
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import CloudSettings, Sandbox, SandboxRunner
from kiro_crew.kirocrew_server.pools.leadership import Leadership
from kiro_crew.kirocrew_server.pools.leases import (
    ONLINE_SECONDS,
    RUNNER_LOST_SECONDS,
    LeaseService,
    pool_settings,
)
from kiro_crew.kirocrew_server.pools.runner_routes import demand_of
from kiro_crew.kirocrew_server.pools.store_forks import LeaseFork
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PLACED, TOKEN_ENROLL
from kiro_crew.kirocrew_server.pools.store_suspend import (
    RESUMING,
    SUSPENDED,
    SUSPENSION_BUSY,
    WAKING,
)
from kiro_crew.kirocrew_server.pools.suspend import Suspender, is_gone
from kiro_crew.kirocrew_server.secret_box import SecretBoxError
from kiro_crew.kirocrew_server.store import StoreError

logger = logging.getLogger(__name__)

#: Where the service lives in ``ctx.extras``, for the admin routes.
EXTRA_KEY = "pool_cloud_runners"
PASS_SECONDS = 10.0
LEADER_NAME = "cloud-sandboxes"
LEADER_TTL_SECONDS = 60.0
LEAD_RENEW_SECONDS = 20.0
#: The actor sandbox tokens and audit rows name.
ACTOR = "cloud-sandboxes"
_PROVIDER_ERRORS = (ProviderError, aiohttp.ClientError, asyncio.TimeoutError)
#: Recent stops a pool's status keeps.
_STOPS_KEPT = 10
#: The enrollment token's environment variable in the sandbox: ``runner_agent``'s,
#: which this cannot import (the runner side imports the pools API).
ENROLLMENT_TOKEN_ENV = "KIROCREW_SERVER_ENROLLMENT_TOKEN"


class Provider(Protocol):
    async def list(self, metadata: dict[str, str]) -> list[Sandbox]: ...

    async def create(
        self, metadata: dict[str, str], timeout_seconds: int, now: float
    ) -> tuple[Sandbox, str, str]: ...

    async def access(self, sandbox_id: str) -> tuple[str, str]: ...

    async def fork(self, sandbox_id: str, timeout_seconds: int, request_key: str) -> str: ...

    async def extend(self, sandbox_id: str, seconds: int) -> None: ...

    async def kill(self, sandbox_id: str) -> None: ...

    async def pause(self, sandbox_id: str) -> None: ...

    async def keep_paused(self, sandbox_id: str, seconds: int) -> None: ...

    async def connect(self, sandbox_id: str, seconds: int) -> None: ...

    async def exists(self, sandbox_id: str) -> bool: ...

    async def run(
        self, sandbox_id: str, domain: str, access_token: str, command: str, env: dict[str, str]
    ) -> int: ...


ProviderFactory = Callable[[aiohttp.ClientSession, CloudSettings, str], Provider]


def server_tag(public_url: str) -> str:
    """This server's mark on its sandboxes: a short digest of its public address."""
    return hashlib.sha256(public_url.rstrip("/").encode("utf-8")).hexdigest()[:16]


@dataclass
class PoolStatus:
    """What the last pass over one pool found and did."""

    checked_at: float = 0.0
    error: str = ""
    #: Sandboxes whose runner enrolled, and those still starting.
    running: int = 0
    booting: int = 0
    wanted: int = 0
    #: Asleep at the provider, each waiting for its chat.
    suspended: int = 0
    started: int = 0
    stopped: int = 0
    recent_stops: list[dict[str, Any]] = field(default_factory=list)

    def to_public(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at or None,
            "error": self.error or None,
            "running": self.running,
            "booting": self.booting,
            "wanted": self.wanted,
            "suspended": self.suspended,
            "started": self.started,
            "stopped": self.stopped,
            "recent_stops": list(self.recent_stops),
        }


@dataclass(frozen=True)
class _PoolState:
    """The store's side of one pass (read under the store)."""

    desired: int
    others_online: int
    runners: dict[str, SandboxRunner]
    #: Sandboxes holding a live enrollment token: a start handed them the runner.
    handed: frozenset[str]
    labels: tuple[str, ...]
    #: Sandboxes :mod:`.suspend` sees to, by the step each is at.
    asleep: dict[str, str]
    #: The leases on, or waiting for, a copy of another's sandbox.
    forks: tuple[LeaseFork, ...]
    #: How many of those are not asleep.
    copies_wanted: int
    #: Sandboxes the provider did not list, each with the runner it enrolled.
    unlisted: dict[str, str]


async def _attempt(call: Awaitable[Any], problems: list[str]) -> None:
    """One sandbox's provider call; a failure is noted, and the pass goes on."""
    try:
        await call
    except _PROVIDER_ERRORS as exc:
        problems.append(str(exc) or "the provider did not answer")


def _sandbox_of(token_name: str) -> str:
    return token_name[len(cloud.TOKEN_NAME_PREFIX) :]


class CloudRunners:
    """The cloud sandbox loop for one server process; see the module docstring."""

    def __init__(
        self,
        ctx: ServerContext,
        leases: LeaseService,
        factory: Optional[ProviderFactory] = None,
    ) -> None:
        self.ctx = ctx
        self.leases = leases
        self.factory: ProviderFactory = factory or E2BProvider
        self.lead = Leadership(
            ctx,
            LEADER_NAME,
            "cloud-" + secrets.token_hex(6),
            LEADER_TTL_SECONDS,
            on_lapse=ctx.store.give_back_suspension_time,
        )
        self.status: dict[str, PoolStatus] = {}
        #: The setting and key each managed pool last used, to stop its sandboxes once it is off.
        self._known: dict[str, tuple[CloudSettings, str]] = {}
        #: Pools turned off whose sandboxes this process has already stopped.
        self._stopped: set[str] = set()
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        #: Client sessions by :func:`pin_key`: the shared one under ``("", "", "")``.
        self._http: dict[tuple[str, str, str], aiohttp.ClientSession] = {}
        self._closing = False
        self.actor = ACTOR
        self.sleep = asyncio.sleep
        self.forks = SandboxForks(self)

    # -- the loop --------------------------------------------------------------------------
    def wake(self) -> None:
        self._wake.set()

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
        await self.forks.close()
        sessions, self._http = self._http, {}
        for session in sessions.values():
            await session.close()
        store = self.ctx.store
        with contextlib.suppress(Exception):
            await store.call(self.lead.release)

    async def tick(self) -> None:
        """One turn of the loop: a pass, if this process leads."""
        if not await self.ctx.store.call(self.lead.hold):
            return
        leading = asyncio.get_running_loop().create_task(self._stay_leader())
        try:
            await self.pass_once()
        finally:
            leading.cancel()
            await asyncio.gather(leading, return_exceptions=True)

    async def _stay_leader(self) -> None:
        """Keep the lead through a pass that outlasts it: a provider may answer slowly for
        many sandboxes, and a lead that lapsed would let a second server start its own."""
        while True:
            await asyncio.sleep(LEAD_RENEW_SECONDS)
            await self.ctx.store.call(self.lead.hold)

    async def run(self) -> None:
        while not self._closing:
            self._wake.clear()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad pass never ends the loop
                logger.exception("Kiro Crew Server: a cloud sandbox pass failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=PASS_SECONDS)

    def _client(self, settings: CloudSettings) -> aiohttp.ClientSession:
        """The session for ``settings``, shared by the pools whose names connect alike."""
        key = pin_key(settings)
        session = self._http.get(key)
        if session is None or session.closed:
            session = provider_session(settings)
            self._http[key] = session
        return session

    def _tags(self, pool_id: str) -> dict[str, str]:
        return {"kirocrew_pool": pool_id, "kirocrew_server": server_tag(self.ctx.config.public_url)}

    # -- one pass --------------------------------------------------------------------------
    async def pass_once(self) -> None:
        """Walk every cloud pool once; a pool's failure is its status, never the others'."""
        from kiro_crew.kirocrew_server.harness_sign_ins import box_of

        store = self.ctx.store
        rows = await store.call(store.pool_clouds)
        managed: set[str] = set()
        for row in rows:
            if not row.key_sealed:
                continue
            status = self.status.setdefault(row.pool_id, PoolStatus())
            try:
                settings = cloud.parse_settings(row.config)
                key = box_of(self.ctx).open(row.key_sealed, cloud.key_context(row.pool_id))
            except (cloud.CloudError, SecretBoxError) as exc:
                status.error = f"the pool's cloud setting cannot be read: {exc}"
                continue
            if not row.enabled:
                # Turned off: stop what runs once per process (below), even
                # after a restart, then leave the pool alone.
                if row.pool_id not in self._stopped:
                    self._known[row.pool_id] = (settings, key)
                continue
            self._stopped.discard(row.pool_id)
            managed.add(row.pool_id)
            self._known[row.pool_id] = (settings, key)
            try:
                status.error = await self._pool_pass(row.pool_id, settings, key, status)
            except (ProviderError, StoreError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                status.error = str(exc) or "the provider did not answer"
            status.checked_at = self.ctx.clock()
        for pool_id in sorted(set(self._known) - managed):
            settings, key = self._known[pool_id]
            removed = await store.call(store.pool_cloud, pool_id) is None
            reason = cloud.KILL_REMOVED if removed else cloud.KILL_OFF
            try:
                await self._stop_all(pool_id, settings, key, reason)
            except (ProviderError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                self.status.setdefault(pool_id, PoolStatus()).error = str(exc)
                continue
            del self._known[pool_id]
            self._stopped.add(pool_id)
            if removed:
                self.status.pop(pool_id, None)
                self._stopped.discard(pool_id)

    async def _stop_all(self, pool_id: str, settings: CloudSettings, key: str, reason: str) -> None:
        provider = self.factory(self._client(settings), settings, key)
        await self.forks.stop_all(provider, pool_id)
        problems: list[str] = []
        for box in await provider.list(self._tags(pool_id)):
            await _attempt(self.kill(provider, pool_id, box.id, reason), problems)
        if problems:
            raise ProviderError(problems[-1])
        store = self.ctx.store
        for row in await store.call(store.suspensions, pool_id):
            self.suspender.lost(row.sandbox_id, pool_id)
        status = self.status.get(pool_id)
        if status is not None:
            status.running = status.booting = status.wanted = status.suspended = 0

    async def _pool_pass(
        self, pool_id: str, settings: CloudSettings, key: str, status: PoolStatus
    ) -> str:
        """One pool's pass; what the provider would not do for one sandbox, or ``""``."""
        provider = self.factory(self._client(settings), settings, key)
        lifetime = settings.max_lifetime_minutes * 60.0
        store = self.ctx.store
        try:
            boxes = await provider.list(self._tags(pool_id))
        except (ProviderError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            why = str(exc) or "the provider did not answer"
            await store.call(self.suspender.unreached, pool_id, settings, why)
            raise
        pool = await store.call(store.pool, pool_id)
        if pool is None:
            return ""
        most = pool_settings(pool).autoscale.max
        woke = await store.call(self._woke, pool_id)
        boxes = [replace(b, started_at=max(b.started_at, woke.get(b.id, 0.0))) for b in boxes]
        boxes = await store.call(self.forks.among, pool_id, boxes, woke)
        await store.call(self.suspender.before_lifetime, pool_id, boxes, lifetime)
        problems = [await self.suspender.step(provider, pool_id, settings, boxes, most)]
        state = await store.call(self._read, pool_id, {b.id for b in boxes})
        if state is None:
            return problems[0]
        missing = await self._missing(provider, pool_id, boxes, state)
        copies = await self.forks.tend(
            provider,
            pool_id,
            settings,
            boxes,
            state.runners,
            asleep=state.asleep,
            woke=woke,
            problems=problems,
        )
        # The copies are seen to; the rest is about the pool's own sandboxes.
        boxes = not_copies(boxes, state.forks, {*state.runners, *state.handed, *state.asleep})
        now = self.ctx.clock()
        for box in boxes:
            if box.paused and box.id not in state.asleep and box.id not in woke:
                # Its chat ended while it was suspended.
                await _attempt(
                    self.kill(provider, pool_id, box.id, cloud.KILL_LEASE_ENDED), problems
                )
        # A copy coming back is left out: it was never in the demand (``demand_of``).
        copied = {f.sandbox_id for f in state.forks}
        coming = sum(
            1
            for box_id, step in state.asleep.items()
            if step in (RESUMING, WAKING) and box_id not in copied
        )
        planned = cloud.plan(
            sandboxes=[b for b in boxes if not b.paused and b.id not in state.asleep],
            runners=state.runners,
            # A chat coming back brings its own sandbox, and one not listed has its own.
            desired=max(0, state.desired - coming - missing),
            others_online=state.others_online,
            now=now,
            lifetime_seconds=lifetime,
            handed=state.handed,
        )
        status.suspended = sum(1 for step in state.asleep.values() if step == SUSPENDED)
        for box_id, seconds in planned.extend:
            await _attempt(provider.extend(box_id, seconds), problems)
        for box_id, reason in planned.kill:
            await _attempt(self.kill(provider, pool_id, box_id, reason), problems)
        status.running = planned.running - planned.booting + copies
        status.booting = planned.booting
        status.wanted = max(0, state.desired - state.others_online) + state.copies_wanted
        for _ in range(planned.start):
            await self._start(provider, pool_id, state.labels, status)
        return next((p for p in problems if p), "")

    async def _missing(
        self, provider: Provider, pool_id: str, listed: Iterable[Sandbox], state: _PoolState
    ) -> int:
        """Revoke the runners whose sandbox is gone; how many unlisted ones may not be.

        Revoking ends the chat, and its files with it, so a list that leaves a sandbox
        out is not enough: the provider has to keep saying so, and say so of that one.
        """
        for box in listed:
            self.suspender.absences.present(box.id)
        left = 0
        for box_id, runner_id in sorted(state.unlisted.items()):
            if self.suspender.absences.absent(box_id, self.ctx.clock()) and await is_gone(
                provider, box_id
            ):
                await self.ctx.store.call(self._revoke, pool_id, box_id, runner_id)
                state.runners.pop(box_id, None)
            else:
                left += 1
        return left

    def _revoke(self, pool_id: str, box_id: str, runner_id: str) -> None:
        """Revoke the token of a sandbox that is gone and what enrolled with it (under the store)."""
        store = self.ctx.store
        for token in store.pool_tokens(pool_id):
            if token.name == cloud.TOKEN_NAME_PREFIX + box_id:
                store.revoke_pool_token(token.id, runners=True)
        self.ctx.audit(ACTOR, "runner.cloud_revoke", runner_id, pool=pool_id, sandbox=box_id)

    @property
    def suspender(self) -> Suspender:
        """The suspended chats, which the lease service keeps."""
        return self.leases.suspender

    def _woke(self, pool_id: str) -> dict[str, float]:
        """When each sandbox that was suspended once last came back (under the store)."""
        return {
            row.sandbox_id: row.run_since
            for row in self.ctx.store.suspensions(pool_id)
            if row.state not in SUSPENSION_BUSY
        }

    def _read(self, pool_id: str, listed: set[str]) -> Optional[_PoolState]:
        """The pool's demand and sandbox runners; tidies the sandbox tokens (under the store)."""
        store = self.ctx.store
        pool = store.pool(pool_id)
        demand = demand_of(self.ctx, pool_id)
        if pool is None or demand is None:
            return None
        now = self.ctx.clock()
        forks = tuple(store.open_forks(pool_id))
        listed = listed | {f.sandbox_id for f in forks}
        asleep = {
            row.sandbox_id: row.state
            for row in store.suspensions(pool_id)
            if row.state in SUSPENSION_BUSY
        }
        copies = sum(1 for f in forks if asleep.get(f.sandbox_id) != SUSPENDED)
        desired, most = demand.desired_runners, pool_settings(pool).autoscale.max
        if most:
            # The copies are sandboxes of the pool too: together they stay within its maximum.
            desired = min(desired, max(0, most - copies))
        tokens = {
            t.id: t
            for t in store.pool_tokens(pool_id)
            if t.kind == TOKEN_ENROLL and t.name.startswith(cloud.TOKEN_NAME_PREFIX)
        }
        # A sandbox's token enrolls once: revoke it the moment it has.
        for spent in tokens.values():
            if spent.uses and spent.live(now):
                store.revoke_pool_token(spent.id)
        busy = {
            lease.runner_id
            for lease in store.runner_leases(pool_id=pool_id, states=LEASE_PLACED, limit=10000)
        }
        runners: dict[str, SandboxRunner] = {}
        unlisted: dict[str, str] = {}
        others = 0
        for runner in store.runners():
            if runner.pool_id != pool_id:
                continue
            online = runner.status == "active" and now - runner.last_seen_at <= ONLINE_SECONDS
            token = tokens.get(runner.token_id)
            if token is None:
                # Just after a start it may only not have polled yet: starting a
                # sandbox in its place would be stopped again at once.
                online = online or (
                    runner.status == "active"
                    and self.lead.awaits(runner.last_seen_at, ONLINE_SECONDS)
                )
                others += 1 if online else 0
                continue
            box_id = _sandbox_of(token.name)
            if box_id in asleep and runner.name == box_id:
                continue
            if runner.status != "active":
                # Revoked or retired: its sandbox goes on this pass.
                if runner.name == box_id:
                    runners[box_id] = SandboxRunner(
                        active=False, online=False, busy=False, draining=True
                    )
                continue
            if runner.name != box_id:
                store.revoke_pool_token(token.id, runners=True)
                self.ctx.audit(
                    ACTOR, "runner.cloud_revoke", runner.id, pool=pool_id, sandbox=box_id
                )
                continue
            if box_id not in listed:
                unlisted[box_id] = runner.id
            # Stopping the sandbox takes the chat's folder with it, so a busy runner has
            # as long to return as a lost one, and so has any once the server was off.
            online = (
                online
                or (runner.id in busy and now - runner.last_seen_at <= RUNNER_LOST_SECONDS)
                or self.lead.awaits(runner.last_seen_at, RUNNER_LOST_SECONDS)
            )
            runners[box_id] = SandboxRunner(
                active=True, online=online, busy=runner.id in busy, draining=runner.draining
            )
        return _PoolState(
            desired=desired,
            others_online=others,
            runners=runners,
            handed=frozenset(_sandbox_of(t.name) for t in tokens.values() if t.live(now)),
            labels=(),
            asleep=asleep,
            forks=forks,
            copies_wanted=copies,
            unlisted=unlisted,
        )

    async def kill(self, provider: Provider, pool_id: str, box_id: str, reason: str) -> None:
        await provider.kill(box_id)
        store = self.ctx.store
        await store.call(self._forget, pool_id, box_id, reason)
        status = self.status.setdefault(pool_id, PoolStatus())
        status.stopped += 1
        status.recent_stops.insert(0, {"sandbox": box_id, "reason": reason, "at": self.ctx.clock()})
        del status.recent_stops[_STOPS_KEPT:]

    def _forget(self, pool_id: str, box_id: str, reason: str) -> None:
        """Revoke a stopped sandbox's token and the runner it enrolled (under the store)."""
        store = self.ctx.store
        for token in store.pool_tokens(pool_id):
            if token.name == cloud.TOKEN_NAME_PREFIX + box_id:
                store.revoke_pool_token(token.id, runners=True)
        self.suspender.lost(box_id, pool_id)
        self.ctx.audit(ACTOR, "pool.cloud_sandbox_stop", pool_id, sandbox=box_id, reason=reason)

    async def _start(
        self, provider: Provider, pool_id: str, labels: tuple[str, ...], status: PoolStatus
    ) -> None:
        store = self.ctx.store
        now = self.ctx.clock()
        box, domain, access = await provider.create(
            self._tags(pool_id), cloud.KEEPALIVE_SECONDS, now
        )
        try:
            await self.start_runner(provider, pool_id, box.id, domain, access, labels)
        except BaseException:
            with contextlib.suppress(Exception):
                await self.kill(provider, pool_id, box.id, cloud.KILL_NEVER_ENROLLED)
            raise
        await store.call(self.ctx.audit, ACTOR, "pool.cloud_sandbox_start", pool_id, sandbox=box.id)
        status.started += 1
        status.booting += 1

    async def start_runner(
        self,
        provider: Provider,
        pool_id: str,
        box_id: str,
        domain: str,
        access: str,
        labels: tuple[str, ...] = (),
    ) -> None:
        """Mint the sandbox's one enrollment token and run its runner with it."""
        store = self.ctx.store

        def mint() -> str:
            name = cloud.TOKEN_NAME_PREFIX + box_id
            for token in store.pool_tokens(pool_id):
                if token.name == name:
                    store.revoke_pool_token(token.id, runners=True)
            _token, secret = store.create_pool_token(
                pool_id,
                TOKEN_ENROLL,
                name=name,
                labels=(),
                ttl=cloud.TOKEN_TTL_SECONDS,
                created_by=ACTOR,
            )
            return secret

        secret = await store.call(mint)
        command = cloud.runner_command(self.ctx.config.public_url, box_id, labels)
        code = await provider.run(box_id, domain, access, command, {ENROLLMENT_TOKEN_ENV: secret})
        if code == 127:
            raise ProviderError(
                "the template has no kirocrew command; rebuild it from the Dockerfile shown"
            )
        if code != 0:
            raise ProviderError(f"the runner did not start in the sandbox (exit {code})")
