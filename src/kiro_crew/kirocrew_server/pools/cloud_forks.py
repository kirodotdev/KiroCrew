"""The cloud loop's copies: a sandbox made from another lease's sandbox, and its end.

A lease asked for with ``fork_from`` (:mod:`.fork_leases`) waits for a copy of
its source's sandbox. Each pass of :class:`~.cloud_runners.CloudRunners` hands
this the pool, and :class:`SandboxForks`

1. makes the oldest missing copy, one at a time per pool and beside the pass,
   since a service that copies disks may take minutes;
2. keeps each copy alive while its lease has it, and stops it once that lease
   ends, its runner is gone, or it is past the pool's lifetime.

Making a copy: the source's processes are stopped (``runner-fork freeze``), the
provider copies it, and they go on (``thaw``; a watchdog in the sandbox does it
when this server does not). The copy starts with everything the source had, so
the first thing run in it (``adopt``) ends every process it came with and
removes the source's runner state, sign-ins and secrets
(:mod:`~kiro_crew.kirocrew_server.sandboxes.fork_prepare`). Only then does it get
an enrollment token of its own and start a runner with it. A copy that cannot be
cleaned is stopped, never used.

Copies are followed by the id the provider answered, never only by the metadata
the pool lists its sandboxes with: not every service gives a copy its source's.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
from typing import TYPE_CHECKING, Any, Container, Iterable, Optional

import aiohttp

from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools import fork_leases
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import CloudSettings, Sandbox, SandboxRunner
from kiro_crew.kirocrew_server.pools.store_forks import (
    FORK_FORKING,
    FORK_READY,
    LEASE_COPIABLE,
    LeaseFork,
)
from kiro_crew.kirocrew_server.pools.store_pools import RunnerLease

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.pools.cloud_runners import CloudRunners, Provider

logger = logging.getLogger(__name__)

#: Times one copy is asked for before its lease fails.
ATTEMPTS = 3
#: Answers that asking again does not change. A 2xx is one that names no copy: another
#: ask could make a second. Once the lease fails, the pool's plan stops what it made, as
#: a sandbox with neither a runner nor a token (:func:`not_copies`).
_FINAL = frozenset({200, 201, 400, 401, 403, 412})
#: The service has no such call, or no such sandbox.
_NO_COPIES = frozenset({404, 405, 501})
#: Answers that may still end in the copy asked for, so the same key is used again.
_SAME_COPY = frozenset({409, 429})
#: Tries to reach a new copy, which a service may answer with before it has booted.
REACH_TRIES = 10
REACH_SECONDS = 3.0
#: How much a provider's clock may be behind this server's when it says a sandbox started.
_CLOCK_SLACK = 60.0
_FAILURES = (ProviderError, aiohttp.ClientError, asyncio.TimeoutError, OSError)

_VERB = "kirocrew server runner-fork"
FREEZE_COMMAND = f"{_VERB} freeze"
THAW_COMMAND = f"{_VERB} thaw"
#: What the shell answers for no ``kirocrew``, and ``kirocrew`` for a verb it lacks.
_TOO_OLD = (127, 2)
KILL_GONE = "sandbox_gone"
ENDED_WHY = "The copy of the sandbox stopped before the chat started on it."
OFF_WHY = "The pool's cloud sandboxes were turned off."


def adopt_command(fork: LeaseFork) -> str:
    # Both are ids this server minted (``ids.LEASE_ID_RE``): nothing to quote.
    return f"{_VERB} adopt --from {fork.source_lease_id} --to {fork.lease_id}"


class CopyFailed(Exception):
    """A copy that trying again cannot make; the message is for the person."""


def verdict(
    fork: LeaseFork,
    lease: Optional[RunnerLease],
    runner: Optional[SandboxRunner],
    *,
    now: float,
    lifetime_seconds: float,
    since: float = 0.0,
) -> str:
    """Why the copy is stopped on this pass, or ``""`` to keep it: pure, like ``plan``.

    ``since`` is when it last came back from being suspended.
    """
    if lease is None or not lease.live:
        return cloud.KILL_LEASE_ENDED
    if now >= max(fork.copied_at, since) + lifetime_seconds:
        return cloud.KILL_LIFETIME
    if fork.state != FORK_READY:
        return ""
    if runner is None:
        late = now - fork.ready_at > cloud.BOOT_GRACE_SECONDS
        return cloud.KILL_NEVER_ENROLLED if late else ""
    if not runner.active:
        return cloud.KILL_REVOKED
    if not runner.online:
        return cloud.KILL_RUNNER_GONE
    if runner.draining and not runner.busy:
        return cloud.KILL_LEASE_ENDED
    return ""


def not_copies(
    boxes: Iterable[Sandbox], forks: Iterable[LeaseFork], known: Iterable[str]
) -> list[Sandbox]:
    """The listed sandboxes the pool's own plan decides about.

    Leaves out the copies, and while one is being made any sandbox that started
    since and is not ``known`` (it holds neither a runner nor a token): a copy
    listed before the provider answered with its id looks like one left over from
    a failed start.
    """
    forks, known = list(forks), set(known)
    copies = {f.sandbox_id for f in forks if f.sandbox_id}
    since = min((f.created_at for f in forks if not f.sandbox_id), default=float("inf"))
    return [
        box
        for box in boxes
        if box.id not in copies and (box.id in known or box.started_at < since - _CLOCK_SLACK)
    ]


class SandboxForks:
    """The copies of every pool one server process runs the cloud loop for."""

    def __init__(self, service: "CloudRunners") -> None:
        self.service = service
        self.ctx = service.ctx
        #: The copy being made in each pool.
        self._making: dict[str, asyncio.Task[None]] = {}
        #: When each copy's provider timeout ends, as last set here.
        self._until: dict[str, float] = {}
        self._absences = cloud.Absences()

    def among(self, pool_id: str, boxes: list[Sandbox], woke: dict[str, float]) -> list[Sandbox]:
        """``boxes`` with each running copy in it once, started when it was copied or
        last came back, whatever the provider lists (runs under the store)."""
        asleep = self.service.suspender.asleep(pool_id)
        copies = {
            f.sandbox_id: max(f.copied_at, woke.get(f.sandbox_id, 0.0))
            for f in self.ctx.store.open_forks(pool_id)
            if f.sandbox_id
        }
        listed = {box.id for box in boxes}
        return [
            *(dataclasses.replace(b, started_at=copies.get(b.id, b.started_at)) for b in boxes),
            *(
                Sandbox(id=box_id, started_at=since, end_at=self._end(box_id, since))
                for box_id, since in copies.items()
                if box_id not in listed and box_id not in asleep
            ),
        ]

    def _end(self, box_id: str, since: float) -> float:
        """When the provider stops a copy it does not list, as far as this server set it."""
        return self._until.get(box_id, since + cloud.KEEPALIVE_SECONDS)

    # -- one pass ------------------------------------------------------------------------
    async def tend(
        self,
        provider: "Provider",
        pool_id: str,
        settings: CloudSettings,
        listed: Iterable[Sandbox],
        runners: dict[str, SandboxRunner],
        *,
        asleep: Container[str],
        woke: dict[str, float],
        problems: list[str],
    ) -> int:
        """Stop, keep and start the pool's copies; how many run now.

        One ``asleep`` is left to :mod:`.suspend` until it is back; ``woke`` says when
        each that was suspended last came back. What the provider refused for one copy
        is added to ``problems``, and the others are still seen to.
        """
        store = self.ctx.store
        ends = {box.id: box.end_at for box in listed}
        lifetime = settings.max_lifetime_minutes * 60.0
        kept = 0
        pending: list[LeaseFork] = []
        for fork in await store.call(store.open_forks, pool_id):
            lease = await store.call(store.runner_lease, fork.lease_id)
            if not fork.sandbox_id:
                if lease is not None and lease.live:
                    pending.append(fork)
                elif not self._busy(pool_id):
                    await store.call(store.fork_done, fork.lease_id)
                continue
            if fork.sandbox_id in asleep:
                self._until.pop(fork.sandbox_id, None)
                continue
            since = max(fork.copied_at, woke.get(fork.sandbox_id, 0.0))
            why = verdict(
                fork,
                lease,
                runners.get(fork.sandbox_id),
                now=self.ctx.clock(),
                lifetime_seconds=lifetime,
                since=since,
            )
            try:
                if not why and fork.state == FORK_FORKING:
                    pending.append(fork)
                elif not why and not await self._keep_alive(provider, fork, ends, since, lifetime):
                    why = KILL_GONE
                if why:
                    if fork.state == FORK_FORKING:
                        # Only the oldest fork's copy is ever being prepared: this one.
                        await self._cancel(pool_id)
                    await self._stop(provider, fork, why, ENDED_WHY)
                else:
                    kept += 1
            except _FAILURES as exc:
                kept += 1  # it runs until the provider says otherwise
                problems.append(str(exc) or "the provider did not answer")
        if pending and not self._busy(pool_id):
            self._making[pool_id] = asyncio.get_running_loop().create_task(
                self._make(provider, pending[0])
            )
        return kept

    async def stop_all(self, provider: "Provider", pool_id: str) -> None:
        """The pool's cloud setting is off or gone: so are its copies."""
        await self._cancel(pool_id)
        store = self.ctx.store
        for fork in await store.call(store.open_forks, pool_id):
            await self._stop(provider, fork, cloud.KILL_OFF, OFF_WHY)

    async def close(self) -> None:
        for pool_id in list(self._making):
            await self._cancel(pool_id)

    def _busy(self, pool_id: str) -> bool:
        task = self._making.get(pool_id)
        return task is not None and not task.done()

    async def _cancel(self, pool_id: str) -> None:
        task = self._making.pop(pool_id, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _keep_alive(
        self,
        provider: "Provider",
        fork: LeaseFork,
        ends: dict[str, float],
        since: float,
        lifetime: float,
    ) -> bool:
        """Extend the copy's provider timeout when it runs low; ``False`` when it is gone."""
        now = self.ctx.clock()
        end = ends.get(fork.sandbox_id, self._end(fork.sandbox_id, since))
        until = min(now + cloud.KEEPALIVE_SECONDS, since + lifetime)
        if end - now >= cloud.KEEPALIVE_SECONDS / 2 or until <= end + 1:
            return True
        try:
            await provider.extend(fork.sandbox_id, max(1, int(until - now)))
        except ProviderError as exc:
            if exc.status != 404:
                raise
            if not self._absences.absent(fork.sandbox_id, now):
                return True
            return await provider.exists(fork.sandbox_id)
        self._absences.present(fork.sandbox_id)
        self._until[fork.sandbox_id] = until
        return True

    async def _stop(self, provider: "Provider", fork: LeaseFork, why: str, detail: str) -> None:
        if fork.sandbox_id:
            await self.service.kill(provider, fork.pool_id, fork.sandbox_id, why)
            self._until.pop(fork.sandbox_id, None)
        await self._give_up(fork, detail)

    async def _give_up(self, fork: LeaseFork, detail: str) -> None:
        await self.ctx.store.call(fork_leases.give_up, self.service.leases, fork, detail)

    # -- making one ----------------------------------------------------------------------
    async def _make(self, provider: "Provider", fork: LeaseFork) -> None:
        """Make ``fork``'s copy and start its runner, or say why its lease gets none."""
        store = self.ctx.store
        try:
            if not fork.sandbox_id:
                copy = await self._copy(provider, fork)
                if not copy:
                    return
                if not await store.call(store.fork_copied, fork.lease_id, copy):
                    await provider.kill(copy)
                    return
                fork = dataclasses.replace(fork, sandbox_id=copy)
            await self._start_runner(provider, fork)
        except CopyFailed as exc:
            await self._failed(provider, fork, str(exc))
        except _FAILURES as exc:
            await self._failed(provider, fork, str(exc) or "the provider did not answer")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the lease must hear of it, and the loop go on
            logger.exception("Kiro Crew Server: copying a sandbox failed")
            await self._failed(provider, fork, "something went wrong on the server")
        finally:
            self.service.wake()

    async def _failed(self, provider: "Provider", fork: LeaseFork, why: str) -> None:
        logger.warning("Kiro Crew Server: no copy for lease %s: %s", fork.lease_id, why)
        with contextlib.suppress(*_FAILURES):
            await self._stop(
                provider, fork, cloud.KILL_NEVER_ENROLLED, f"The sandbox could not be copied: {why}"
            )
            return
        # The provider would not stop it. It has no runner, so it ends at its timeout.
        await self._give_up(fork, f"The sandbox could not be copied: {why}")

    async def _copy(self, provider: "Provider", fork: LeaseFork) -> str:
        """The new copy's id; ``""`` when the next pass tries again."""
        store = self.ctx.store
        source = await store.call(store.runner_lease, fork.source_lease_id)
        if source is None or source.state not in LEASE_COPIABLE:
            raise CopyFailed("the chat it copies stopped running")
        key = fork.request_key
        try:
            domain, access = await provider.access(fork.source_sandbox_id)
            code = await provider.run(fork.source_sandbox_id, domain, access, FREEZE_COMMAND, {})
            if code in _TOO_OLD:
                raise CopyFailed(
                    "the pool's template has a Kiro Crew that cannot copy a sandbox; rebuild it"
                    " from a newer image"
                )
            if code != 0:
                raise ProviderError(f"the sandbox could not be made ready to copy (exit {code})")
            try:
                return await provider.fork(
                    fork.source_sandbox_id, cloud.KEEPALIVE_SECONDS, fork.request_key
                )
            finally:
                with contextlib.suppress(*_FAILURES):
                    await provider.run(fork.source_sandbox_id, domain, access, THAW_COMMAND, {})
        except _FAILURES as exc:
            if isinstance(exc, ProviderError):
                if exc.status in _NO_COPIES:
                    raise CopyFailed(
                        "the pool's sandbox service does not copy sandboxes, or the one to copy"
                        f" is gone ({exc})"
                    ) from exc
                if exc.status in _FINAL:
                    raise
                if exc.status not in _SAME_COPY:
                    # This ask is answered; the same key would only repeat the answer.
                    key = fork_leases.new_request_key(fork.lease_id)
            if await store.call(store.fork_attempt, fork.lease_id, key) >= ATTEMPTS:
                raise
            logger.info("Kiro Crew Server: copying %s again: %s", fork.source_sandbox_id, exc)
            return ""

    async def _start_runner(self, provider: "Provider", fork: LeaseFork) -> None:
        store = self.ctx.store
        if (await store.call(store.fork_runners)).get(fork.lease_id):
            # Another server started it and stopped before it could say so.
            await store.call(store.fork_ready, fork.lease_id)
            return
        code: Optional[int] = None
        problem: Any = None
        for attempt in range(REACH_TRIES):
            if attempt:
                await self.service.sleep(REACH_SECONDS)
            try:
                domain, access = await provider.access(fork.sandbox_id)
                code = await provider.run(fork.sandbox_id, domain, access, adopt_command(fork), {})
                break
            except _FAILURES as exc:
                problem = exc
        if code is None:
            raise CopyFailed(f"the copy did not start ({problem or 'the provider did not answer'})")
        if code != 0:
            raise CopyFailed(f"the copy could not be cleaned (exit {code})")
        await self.service.start_runner(provider, fork.pool_id, fork.sandbox_id, domain, access)
        await store.call(store.fork_ready, fork.lease_id)
        await store.call(
            self.ctx.audit,
            self.service.actor,
            "pool.cloud_sandbox_fork",
            fork.pool_id,
            sandbox=fork.sandbox_id,
            source=fork.source_sandbox_id,
            lease=fork.lease_id,
        )


__all__ = [
    "ATTEMPTS",
    "FREEZE_COMMAND",
    "SandboxForks",
    "THAW_COMMAND",
    "adopt_command",
    "not_copies",
    "verdict",
]
