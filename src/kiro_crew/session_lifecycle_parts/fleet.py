"""Operations over every session at once.

Adopting new config defaults for new sessions (``refresh_defaults``), reloading the
provider factory and retiring every registered session (``reload_provider_factory``),
bringing unfinished native turns to a safe boundary (``drain_active_turns``), and the
bounded shutdown of every session, background runtime and warm provider
(``close_all``, ``drain_all_providers``). A new whole-registry operation goes here.

Instance fields written: none.

Instance fields read: ``_deps``, ``_owner``, ``state``.
"""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any, Collection

from kiro_crew.agent_sdk.start_tries import given_up_engines_ended
from kiro_crew.close_slot import CLOSE_SLOTS
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_record_retirement import never_prompted_session, retire_never_prompted
from kiro_crew.metrics.sessions import (
    END_REASON_RETIRED,
    END_REASON_SHUTDOWN,
    record_sessions_ended,
)
from kiro_crew.session_pool import pool_kiro_agent

if TYPE_CHECKING:
    from kiro_crew.session_lifecycle import SessionLifecycleService, _SessionEntry


def _take_all(queue: asyncio.Queue) -> list[Any]:
    """Every provider queued in *queue*, removed without awaiting."""
    taken: list[Any] = []
    while True:
        try:
            provider, _ = queue.get_nowait()
        except asyncio.QueueEmpty:
            return taken
        taken.append(provider)


async def _discard_taken(owner: Any, taken: list[Any], context: str) -> None:
    """Discard every provider in *taken*; on an interruption, hard-kill the rest.

    They have left the queue, so no later drain or shutdown would find them.
    """
    for index, provider in enumerate(taken):
        try:
            await owner._discard_pool_provider(provider, context)
        except BaseException:
            for remaining in taken[index + 1 :]:
                owner._dispatch_hard_kill(remaining)
            raise


async def refresh_defaults(self: SessionLifecycleService, cfg: Any = None) -> None:
    """Adopt config changes that only affect new sessions.

    ``cfg`` is an already-loaded config -- the config watcher hands in the
    one it just loaded so the apply needs no second read. ``None`` loads
    here, off-loop, for the request-handler callers.
    """
    owner = self._owner
    logger = self._deps.logger
    constants = self._deps.constants()
    async with owner._pool_fill_lock:
        # Loaded OFF the event loop, and INSIDE the fill lock. Both halves
        # are load-bearing:
        #
        # Off-loop, because load_config() stats and reads the file, validates
        # it, and deep-copies the validated dict even on a cache hit. Every
        # caller here is a request handler (a settings write, a crew write, a
        # Slack command), so that work on the loop stalls every other
        # session's turn, and a stall past
        # dashboard.loop_stall_exit_after_secs takes the gateway down.
        #
        # Inside the lock, because going off-loop introduces an await point
        # between READING the config and INSTALLING it. Two overlapping
        # refreshes could then finish their loads out of order and let the
        # older one install last, pinning every new session to stale defaults
        # until the next restart -- silently, which is the failure mode this
        # method exists to prevent. Holding the lock across both makes
        # read-then-install atomic per refresh, and costs only that
        # serialization: the load still never touches the loop.
        if cfg is None:
            cfg = await asyncio.to_thread(self._deps.load_config)
        # Same reason as the load: default_project_dir() reads the config
        # file and stats the workspace directory, so it stays off the loop
        # and outside owner._lock, which every session turn contends for.
        pool_cwd = await asyncio.to_thread(self._deps.default_project_dir)
        # Built before the lock is taken and before either owner attribute
        # is touched: if this raises, ``owner._cfg`` and
        # ``owner._provider_factory`` must still be the previous,
        # consistent pair -- not cfg swapped in with the old factory still
        # live, which is what a watcher retry would otherwise re-enter
        # against.
        provider_factory = self._deps.build_provider_factory(cfg)
        async with owner._lock:
            owner._cfg = cfg
            owner._provider_factory = provider_factory
            owner._factory_cfg = cfg
            # The warm pool's shape is config too: size, agent, cwd and TTL
            # are captured into WarmPoolState at construction, so a refresh
            # that rebuilt the factory but left them alone would keep spawning
            # the OLD pool size and agent, and keep the old TTL. Same clamp as
            # WarmSessionPool._state_from_owner.
            owner._pool_size = min(constants.max_pool, max(0, cfg.session.pool_size))
            owner._pool_agent = pool_kiro_agent(cfg)
            owner._pool_ttl_secs = max(0, cfg.session.pool_ttl_secs)
            owner._pool_cwd = pool_cwd
            # Emptied in this step, before the first discard awaits: a claim
            # takes no lock, so a provider still queued during a shutdown
            # could be claimed under the config just installed.
            drained = _take_all(owner._warm_pool)
            await _discard_taken(owner, drained, "Default changed")
    # The health sweep returns early on an empty pool, so a drained pool
    # must be explicitly restarted with the new factory.
    owner._pool_started = False
    if owner._pool_health_task and not owner._pool_health_task.done():
        owner._pool_health_task.cancel()
        owner._pool_health_task = None
    await owner.start_pool(blocking=False)
    # Background runtimes capture the backend at spawn and must be retired
    # separately from registered providers after a backend switch.
    await owner._retire_stale_backend_bg_runtime()
    logger.info(
        "Session defaults refreshed: model=%s effort=%r (live sessions untouched)",
        cfg.agent.model,
        cfg.agent.reasoning_effort,
    )


#: How often a deferred reset re-reads whether its session's background jobs ended.
_JOB_POLL_SECS = 2.0


def _jobs_hold(session: Any) -> bool:
    """Whether *session* runs a KAS background job or awaits or holds its wake turn.

    Ending the session would stop the job, or drop the turn that reports its result
    (``provider_jobs_held``).
    """
    from kiro_crew.agent_sdk.background_tasks import provider_jobs_held

    return provider_jobs_held(getattr(session, "provider", None))


def _turn_holds(session: Any) -> bool:
    """Whether a turn or a background job holds *session*, so a deferred reset waits for it.

    The turn semaphore is held from admission to the turn's end. An idle chat whose
    KAS background job still runs, or whose job's wake turn is on its way or unread,
    is held too: ending its session ends the job or drops that turn, and the chat
    gets no turn to start it again (``_jobs_hold``). A channel member holds its
    lease for its whole listening life instead (``lifecycle_lease``), so waiting on
    it would never end; such a session is reset at once, as before.
    """
    if session is None or getattr(session, "lifecycle_lease", False):
        return False
    semaphore = getattr(session, "semaphore", None)
    if semaphore is not None and semaphore.locked():
        return True
    return _jobs_hold(session)


async def _reset_after_turn(lifecycle: SessionLifecycleService, key: str, session: Any) -> None:
    """Reset *session* under *key* once no turn and no background job holds it.

    Waits on the turn semaphore, then on the session's background jobs and their
    wake turns (``_jobs_hold``, polled every ``_JOB_POLL_SECS``), then resets with
    ``skip_if_busy`` and a ``refuse_if`` that re-reads ``_jobs_hold`` in the pop's
    lock hold. A turn that took the semaphore first, or a job started in the gap,
    declines that reset, so the loop waits for it too. It ends once the reset lands
    or another path has replaced the session.
    """
    owner = lifecycle._owner
    refuse_if = functools.partial(_jobs_hold, session)
    while owner._sessions.get(key) is session:
        async with session.semaphore:
            pass
        if owner._sessions.get(key) is not session:
            return
        if not _jobs_hold(session):
            try:
                if await owner.reset(
                    key, expect_session=session, skip_if_busy=True, refuse_if=refuse_if
                ):
                    return
            except Exception:
                lifecycle._deps.logger.debug(
                    "Deferred reset of session %s failed", key, exc_info=True
                )
                return
            if not _jobs_hold(session):
                # A turn took the semaphore first: the next pass waits for it.
                continue
        await asyncio.sleep(_JOB_POLL_SECS)


def _defer_reset(lifecycle: SessionLifecycleService, key: str, session: Any) -> None:
    """Reset *session* under *key* once no turn holds it, unless that is already pending."""
    owner = lifecycle._owner
    pending = owner._deferred_resets.get(key)
    if pending is not None and pending[0] is session and not pending[1].done():
        return

    def forget_deferred_reset(done: asyncio.Task[Any], key: str) -> None:
        pending = owner._deferred_resets.get(key)
        if pending is not None and pending[1] is done:
            owner._deferred_resets.pop(key)

    task = asyncio.create_task(_reset_after_turn(lifecycle, key, session))
    owner._deferred_resets[key] = (session, task)
    owner._background_tasks.add(task)
    task.add_done_callback(owner._background_tasks.discard)
    task.add_done_callback(functools.partial(forget_deferred_reset, key=key))


async def reset_after_turns(self: SessionLifecycleService, keys: Collection[str]) -> int:
    """Reset the sessions under *keys*: a busy one when its turn ends, any other at once.

    The per-session half of ``reload_provider_factory(defer_busy=True)``, for a
    change that reaches only some sessions (an MCP server whose launch was swapped
    in the running broker), with the same split: a session a turn or a running
    background job holds is reset when both have ended, and every other one, a channel member holding its
    lifetime lease included (``_turn_holds``), is retired now. Returns how many
    sessions it reset or scheduled. A retired session is out of the registry before
    its shutdown starts, so that shutdown runs as an owned task, made before the next
    await, which a cancel of the caller (a config applier past the watcher's bound, a
    cancelled job) does not stop: nothing else could find the session's process to end
    it.
    """
    owner = self._owner
    now: list[tuple[str, Any]] = []
    count = 0

    async def _shutdown(key: str, sess: Any) -> None:
        try:
            await sess.provider.shutdown()
        except Exception:
            self._deps.logger.debug("Failed to shut down session %s on reset", key, exc_info=True)

    async def _shutdown_all() -> None:
        await asyncio.gather(*(_shutdown(key, sess) for key, sess in now))

    task: asyncio.Task[None] | None = None
    async with owner._lock:
        for key in keys:
            session = owner._sessions.get(key)
            if session is None:
                continue
            count += 1
            if _turn_holds(session):
                _defer_reset(self, key, session)
                continue
            owner._advance_session_generation(key)
            owner._sessions.pop(key, None)
            now.append((key, session))
        if now:
            task = asyncio.create_task(_shutdown_all())
            owner._background_tasks.add(task)
            task.add_done_callback(owner._background_tasks.discard)
        await record_sessions_ended([key for key, _ in now], end_reason=END_REASON_RETIRED)
    if task is not None:
        await asyncio.shield(task)
    return count


async def reload_provider_factory(
    self: SessionLifecycleService, cfg: Any = None, *, defer_busy: bool = False
) -> None:
    """Reload the provider factory and tear down providers from the old one.

    ``cfg`` is the already-loaded config the live applier hands in so the
    switch does no filesystem work on the loop; ``None`` loads it here.

    ``defer_busy`` leaves a session a turn holds (a cron run, a chat reply), or
    whose background job still runs, in place on its old provider and resets it
    when that turn and those jobs end, so a settings change never cuts either. Without it every session is torn down now.
    """
    owner = self._owner
    logger = self._deps.logger
    constants = self._deps.constants()
    if cfg is None:
        cfg = self._deps.load_config()
    stale: list[tuple[str, Any]] = []
    deferred: list[tuple[str, Any]] = []
    async with owner._pool_fill_lock:
        pool_cwd = await asyncio.to_thread(self._deps.default_project_dir)
        async with owner._lock:
            owner._cfg = cfg
            owner._provider_factory = self._deps.build_provider_factory(cfg)
            owner._factory_cfg = cfg
            # The same four pool fields refresh_defaults adopts: a reset
            # handler that loads a disk-edited pool_ttl_secs must not evict
            # the warm pool at the stale TTL until the watcher's next cycle.
            owner._pool_size = min(constants.max_pool, max(0, cfg.session.pool_size))
            owner._pool_agent = pool_kiro_agent(cfg)
            owner._pool_ttl_secs = max(0, cfg.session.pool_ttl_secs)
            owner._pool_cwd = pool_cwd
            await _discard_taken(owner, _take_all(owner._warm_pool), "Stale pool drain")
            # Intentionally clear only the registry: this reload rewrites no
            # session-map or compaction state.
            for item in list(owner._sessions.items()):
                (deferred if defer_busy and _turn_holds(item[1]) else stale).append(item)
            for stale_key, _ in stale:
                owner._advance_session_generation(stale_key)
                owner._sessions.pop(stale_key, None)
            # Same tick as the clear: without an end record, a replacement
            # under a reused key would inherit the old start and report a
            # lifetime spanning two sessions. Recorded as one set, so the
            # awaited unlink cannot be cancelled between two keys and leave
            # the rest behind as fabricated crashes.
            await record_sessions_ended(
                [stale_key for stale_key, _ in stale], end_reason=END_REASON_RETIRED
            )

    # Shutdown stays outside both locks. This path deliberately neither
    # unlinks queues nor releases companion runtimes.
    # Concurrent, as ``reset_sessions`` shuts its drained providers down: each
    # shutdown waits out its runtime's exit, so in series a reset answered only
    # after the sum of them (about 25 s for nine idle chats on one approval).
    async def _shutdown(key: str, sess: Any) -> None:
        try:
            await sess.provider.shutdown()
        except Exception:
            logger.debug(
                "Failed to shut down session %s on provider switch",
                key,
                exc_info=True,
            )

    await asyncio.gather(*(_shutdown(key, sess) for key, sess in stale))

    for key, sess in deferred:
        _defer_reset(self, key, sess)
    owner._pool_started = False
    if owner._pool_health_task and not owner._pool_health_task.done():
        owner._pool_health_task.cancel()
        owner._pool_health_task = None
    await owner.start_pool(blocking=False)
    logger.info(
        "Provider factory reloaded: provider=%s, cleared %d sessions, %d reset after their turn",
        cfg.agent.provider,
        len(stale),
        len(deferred),
    )


async def drain_active_turns(self: SessionLifecycleService, timeout: float | None = None) -> int:
    """Bring unfinished native turns to a safe boundary before teardown."""
    owner = self._owner
    logger = self._deps.logger
    if timeout is None:
        timeout = self._deps.constants().drain_active_turns_timeout_secs
    if timeout <= 0:
        return 0

    async with owner._lock:
        providers = [session.provider for session in owner._sessions.values()]
    # Already-cancelled turns can report inactive before the native done ack;
    # unfinished is the signal that the native lock may still be held. A turn that
    # runs on outside this gateway is not drained; the flag is read as an exact
    # True so only a provider that declares it counts.
    unfinished = [
        provider
        for provider in providers
        if self._deps.provider_has_unfinished_turn(provider)
        and getattr(provider, "turn_survives_disconnect", False) is not True
    ]
    if not unfinished:
        return 0

    logger.info(
        "Draining %d unfinished turn(s) to a safe boundary before teardown (<= %.1fs)",
        len(unfinished),
        timeout,
    )

    async def _drain_one(provider: Any) -> None:
        cancel_fn = getattr(provider, "cancel", None)
        if not callable(cancel_fn):
            return
        try:
            outcome = await cancel_fn(wait_ack_timeout=timeout)
        except Exception:
            logger.debug("drain_active_turns: cancel failed", exc_info=True)
            return
        if outcome == "no_turn" and self._deps.provider_has_unfinished_turn(provider):
            waiter = getattr(provider, "wait_turn_done", None)
            if callable(waiter):
                try:
                    await waiter(timeout=timeout)
                except asyncio.TimeoutError:
                    logger.debug("drain_active_turns: post-cancel wait_turn_done timed out")
                except Exception:
                    logger.debug(
                        "drain_active_turns: wait_turn_done failed",
                        exc_info=True,
                    )

    try:
        await asyncio.wait_for(
            asyncio.gather(
                *[_drain_one(provider) for provider in unfinished],
                return_exceptions=True,
            ),
            # Slightly exceed each cancel budget so its own timeout resolves
            # before the gather is cancelled.
            timeout=timeout + 1.0,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "drain_active_turns: %d turn(s) did not reach a safe boundary within "
            "%.1fs — proceeding to kill (kiro-cli SIGTERM grace still applies)",
            len(unfinished),
            timeout,
        )
    return len(unfinished)


async def close_all(self: SessionLifecycleService, drain_timeout: float | None = None) -> None:
    """Shut down every session after a bounded cooperative turn drain."""
    owner = self._owner
    logger = self._deps.logger
    constants = self._deps.constants()
    # Enter closing under the registry lock before taking the drain
    # snapshot. This prevents a new prompt or provider registration from
    # landing in the multi-second window after that snapshot.
    async with owner._lock:
        owner._closing = True
        owner._update_pause_owned = False
    # Nothing will claim a successor once closing; release anyone waiting
    # behind a replay gap so the shutdown does not strand their task (their
    # claim then meets the closing refusal like any other).
    for gap_key in list(self.state.replay_gaps):
        self._discard_replay_gap(gap_key)

    try:
        await owner.drain_active_turns(timeout=drain_timeout)
    except Exception:
        # CancelledError is intentionally not caught: the caller's outer
        # deadline is the hard restart cap (``restart_session_close``).
        logger.debug("close_all: drain_active_turns failed", exc_info=True)

    if owner._cleanup_task:
        owner._cleanup_task.cancel()
        # Await so the coroutine's finally-block runs while the event loop is
        # still active.  Without this, _cleanup_loop is left suspended at an
        # await point; when it is later garbage-collected Python throws
        # GeneratorExit into it, the finally: runs boot_reclaim.cancel(), and
        # boot_reclaim.cancel() calls Future.__schedule_callbacks() which calls
        # loop.call_soon() on the now-closed loop, raising RuntimeError("Event
        # loop is closed") -- which fires sys.unraisablehook and, if the call
        # stack is deep at GC time, causes RecursionError inside
        # traceback.format_exception and fails the next test's setup.
        # return_exceptions=True absorbs the task's own CancelledError without
        # swallowing a cancellation aimed at close_all itself (CancelledError
        # propagates from gather when the *caller* cancels, not the gathered
        # task).  This keeps close_all cancellable by its caller's deadline. A
        # gathered task that outlives its cancel still holds this await, so a
        # restart waits on close_all as a task it can leave at the deadline.
        await asyncio.gather(owner._cleanup_task, return_exceptions=True)

    # Pool-health and spawn tasks are registered in the same owned-task set.
    for task in list(owner._background_tasks):
        task.cancel()
    if owner._background_tasks:
        await asyncio.gather(*owner._background_tasks, return_exceptions=True)
        owner._background_tasks.clear()

    # Detach both background-runtime holders under their creation lock.
    # Killing the snapshot outside it prevents a wedged process teardown
    # from blocking every later observer of that boundary.
    async with owner._bg_runtime_lock:
        bg_doomed = [
            runtime
            for runtime in (owner._bg_runtime, *owner._draining_bg_runtimes)
            if runtime is not None
        ]
        owner._bg_runtime = None
        owner._draining_bg_runtimes = []
    for bg_runtime in bg_doomed:
        try:
            await bg_runtime.kill(expected=True, reason="graceful shutdown")
        except Exception:
            logger.debug("close_all: _bg runtime kill failed", exc_info=True)
    for key in list(owner._subagent_runtimes):
        try:
            await owner.release_subagent_runtime(key)
        except Exception:
            logger.debug(
                "close_all: subagent runtime cleanup failed for %s",
                key,
                exc_info=True,
            )
    # Parked displaced runtimes are live processes outside the registry;
    # shutdown ends them like every other holder.
    parked_doomed = list(owner._draining_subagent_runtimes)
    owner._draining_subagent_runtimes[:] = []
    for parked in parked_doomed:
        try:
            await parked.kill(expected=True, reason="graceful shutdown")
        except Exception:
            logger.debug("close_all: displaced subagent runtime cleanup failed", exc_info=True)

    # Providers whose engine holds nothing, by identity: their record is deleted
    # once their shutdown below is confirmed (``kas_record_retirement``).
    never_prompted: dict[int, str] = {}
    # Drain queued warm providers. This intentionally does not call the
    # public pool drain helper, whose informational log is not present on
    # the close_all path.
    pool_providers = _take_all(owner._warm_pool)
    for provider in pool_providers:
        # An unclaimed pooled process never ran; no key maps it, so nothing to mark.
        if unused := never_prompted_session(provider):
            never_prompted[id(provider)] = unused

    def _resumable(key: str) -> bool:
        """Whether the next start resumes *key*'s conversation: never the background
        key, and a stateless key only when it is continuable."""
        if key == constants.background_key:
            return False
        stateless = key in constants.stateless_keys or any(
            key.startswith(prefix) for prefix in constants.stateless_prefixes
        )
        return not stateless or owner._is_continuable_key(key)

    async with owner._lock:
        acp_provider_type = self._deps.get_acp_provider_type()
        claude_code_provider_type = self._deps.get_claude_code_provider_type()
        for key, sess in owner._sessions.items():
            # The identity sweep already moved this old-account pointer to
            # discarded_sid. Do not map the live child's sid back at shutdown.
            if sess.retire_on_identity_change:
                continue
            cwd_str = "" if sess.cwd_retracted else sess.provider.cwd
            if isinstance(sess.provider, acp_provider_type):
                sid = sess.provider.client._session_id
                # A replay-pending fresh child is not yet the durable
                # conversation. Allocation retained the prior full-history
                # SID; shutdown must not overwrite it before the replay
                # settlement in chat_runner commits the fresh transcript.
                if sid and not sess.provider_switch_replay and _resumable(key):
                    provider_label = self._deps.provider_label(sess.provider)
                    owner._session_map.set(
                        key,
                        sid,
                        provider=provider_label,
                        cwd=cwd_str,
                        kas_memory=getattr(sess.provider, "kas_memory_mode", ""),
                    )
                if sid and never_prompted_session(sess.provider) == sid:
                    # Before the flush below, the last durable write: the next boot
                    # must not resume an id whose record is deleted after the close.
                    owner._session_map.mark_sid_unlanded(key, sid)
                    never_prompted[id(sess.provider)] = sid
            elif claude_code_provider_type is not None and isinstance(
                sess.provider,
                claude_code_provider_type,
            ):
                sid = sess.provider.session_id
                if sid and _resumable(key):
                    owner._session_map.set(
                        key,
                        sid,
                        provider=constants.provider_label_claude,
                        cwd=cwd_str,
                        kas_memory="",
                    )

        # set() defers disk writes. aclose() is the durability point before
        # restart paths that terminate with os._exit.
        try:
            await owner._session_map.aclose()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("close_all: session map flush failed", exc_info=True)

        sessions = dict(owner._sessions)
        for session_key in sessions:
            owner._advance_session_generation(session_key)
        owner._sessions.clear()
        owner._compact_cooldown_until.clear()
        owner._compact_timeout_backoff.clear()
        self._suppress_replay.clear()
        owner._compact_pending_verdict.clear()
        # Same lock hold as the clear: the whole drained set is accounted for
        # in one call, so the awaited unlink cannot be cancelled between two
        # keys. Per-key awaits would leave every key after the cancellation
        # popped but unrecorded -- and shutdown is precisely the path a
        # cancellation reaches, so that would turn one orderly close into a
        # burst of sessions the next boot reports as crashed.
        await record_sessions_ended(sessions, end_reason=END_REASON_SHUTDOWN)

    if runtime_fabric_on():  # after the records above, which a caller's deadline must not cut
        from kiro_crew import runtime_spare  # noqa: PLC0415 -- on only
        from kiro_crew.runtime_ownership import table  # noqa: PLC0415

        try:
            await runtime_spare.kill_spares(table())  # type: ignore[arg-type]  # on: the fabric's table
        except Exception:
            logger.debug("close_all: warm spare kill failed", exc_info=True)
        from kiro_crew.sandbox_slice_fabric import give_back_at_stop  # noqa: PLC0415

        await give_back_at_stop()

    # Provider shutdown can enqueue multiple blocking process-maintenance
    # jobs, so the fan-out stays bounded. A teardown gives its slot back while it
    # only waits for its engine to exit (``close_slot.wait_outside_slot``).
    close_sem = asyncio.Semaphore(constants.close_all_concurrency)

    async def _close_one(provider: Any) -> None:
        async with close_sem:
            CLOSE_SLOTS.set(close_sem)  # This provider's own task, so its context ends with it.
            try:
                await provider.shutdown()
            except Exception:
                return
            sid = never_prompted.get(id(provider))
            if sid:
                try:
                    await asyncio.to_thread(retire_never_prompted, provider, sid)
                except Exception:
                    logger.debug("close_all: KAS record delete not scheduled", exc_info=True)

    all_providers = [session.provider for session in sessions.values()] + pool_providers
    try:
        await asyncio.wait_for(
            asyncio.gather(
                # No session holds the engine of a start that was given up a moment ago.
                given_up_engines_ended(),
                *[_close_one(provider) for provider in all_providers],
                return_exceptions=True,
            ),
            timeout=5.0,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "Timeout closing %d sessions — orphan cleanup at next startup",
            len(all_providers),
        )
    logger.info("All sessions closed (active=%d)", len(sessions))


async def drain_all_providers(
    self: SessionLifecycleService, *, keep_busy: bool = False
) -> list[Any]:
    """Pop every registered session and return its providers.

    Records an end per popped key even though the one current caller drains
    an already-empty registry (it calls ``reload_provider_factory`` first,
    which clears and records). An unrecorded mass pop here would not lose
    samples, it would manufacture crashes: every crumb left behind is
    reported as ``crashed`` at the next boot.

    ``keep_busy`` leaves in place a session a turn or a background job holds: the
    reload that came first resets it when both end, or it was created by the new
    factory.
    """
    owner = self._owner
    providers: list[Any] = []
    popped: list[_SessionEntry] = []
    async with owner._lock:
        keys = list(owner._sessions.keys())
        ended: list[str] = []
        for key in keys:
            if keep_busy and _turn_holds(owner._sessions.get(key)):
                continue
            session = owner._sessions.pop(key, None)
            owner._advance_session_generation(key)
            if session:
                providers.append(session.provider)
                popped.append(session)
                ended.append(key)
        # One call for the whole set, so a cancellation cannot land between two
        # keys and leave the rest of them behind as fabricated crashes.
        await record_sessions_ended(ended, end_reason=END_REASON_SHUTDOWN)
    # Filesystem unlink stays outside the registry lock.
    for session in popped:
        await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
    return providers
