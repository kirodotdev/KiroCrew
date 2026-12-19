"""What a cleanup tick records about the runtimes it reconciles and reaps: the refusals and
failures it notes, the kill budget, and the reap hooks.

Each function here is a ``SessionCleanup`` method: the class binds it by name
(``session_cleanup.py``), so it reads and writes the cleanup's own state on the
instance, and a patch of the method on the class or on an instance reaches every
caller. It logs under ``kiro_crew.session_cleanup``.
"""

from __future__ import annotations

import asyncio


async def _bg_drain_reap_hook(self) -> None:
    # Two passes over the same lock, in this order: reap what already
    # drained, then ask whether the LIVE shared runtime has itself gone idle
    # and stale. The second is not optional housekeeping -- the staleness
    # ceilings are otherwise only evaluated when the runtime is reused, and
    # its pid is shielded from the orphan sweep, so a runtime nobody calls
    # any more is never asked and never reaped (see
    # ``BackgroundSessionRuntime.reap_idle_stale_bg_runtime``).
    if self._owner._draining_bg_runtimes:
        try:
            async with self._owner._bg_runtime_lock:
                await self._owner._reap_drained_bg_runtimes_locked()
        except Exception:
            self._deps.logger.warning(
                "bg_drain_reap hook failed; will retry next tick",
                exc_info=True,
            )
    try:
        if await self._owner._reap_idle_stale_bg_runtime():
            self._deps.logger.info(
                "Periodic sweep: retired the idle stale shared background runtime"
            )
    except Exception:
        self._deps.logger.warning(
            "idle-stale bg runtime sweep failed; will retry next tick",
            exc_info=True,
        )


async def _orphan_mcp_hook(self) -> None:
    try:
        mcp_killed = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.cleanup_orphaned_mcp_servers,
        )
        if mcp_killed:
            self._deps.logger.info(
                "Periodic sweep: cleaned %d orphaned MCP servers",
                mcp_killed,
            )
    except Exception:
        # This sweep treats failures as a silent best-effort
        # miss.  The watchdog must not promote the severity.
        pass


async def _reap_agent_scopes_hook(self) -> None:
    # Reclaim abandoned agent cgroup scopes (Linux/systemd; a no-op
    # elsewhere). The live provider/pool/in-flight PID set is gathered here
    # so a scope containing any live tree is never touched; the reaper reads
    # tracked PIDs from the session_pid files itself. Blocking subprocess
    # work runs on the maintenance pool, exactly like the orphan-MCP sweep.
    try:
        active_pids, safe = self._active_pids()
        if not safe:
            return
        summary = await asyncio.get_running_loop().run_in_executor(
            self._deps.get_maintenance_executor(),
            self._deps.reap_agent_scopes,
            active_pids,
        )
        self.state.scope_reap_failure_warned_at = None
        reclaimed = int(getattr(summary, "reclaimed", 0) or 0)
        if reclaimed:
            self._deps.logger.info(
                "Periodic sweep: reclaimed %d abandoned agent scope(s)",
                reclaimed,
            )
    except Exception:
        # Best-effort, like the orphan-MCP sweep, but not silent: an escape
        # here skips every scope, so it reaches WARNING, rate-limited.
        self._note_scope_reap_failure()


def _reconcile_kill_budget(self) -> int:
    """``session.reconcile_max_kills`` as this tick should act on it.

    The field can only LOWER the arm's shipped budget, never raise it, and at 0
    it leaves the kill arm observing: the arm still publishes the leak reading
    and audits the processes it would have signalled. Read from the owner's
    CURRENT config on every tick, so turning the budget down on a host that
    shares its data home with another install, or putting it back, takes effect
    on the next pass instead of at the next restart.

    Defensive about the type for the reason ``_adopt_idle_policy`` is about the
    RSS ceiling: ``config.json`` is agent-writable, and the value authorizes
    signals. Anything that is not a plain non-negative int reads as zero, which
    is the answer that does not kill.
    """
    raw = getattr(self._owner._cfg.session, "reconcile_max_kills", 0)
    if not isinstance(raw, int) or isinstance(raw, bool):
        return 0
    return max(0, raw)


def _note_reconcile_refusal(self, reason: str) -> None:
    """Report a refused reconcile pass: the reason at debug, the fact at a bounded WARNING.

    A refused pass (``ReconcileReading.supported`` false) reclaims nothing and
    publishes no ``unowned_alive``/``owned_dead`` reading, and it goes on
    refusing for as long as the source it could not read stays unreadable -- a
    corrupt MCP backend pidfile, an incomplete tracked-pid snapshot. Reported
    only at debug (the previous behaviour) that left the reconciler silently
    inert: an operator watching the liveness SLI sees the counts stop and
    nothing above debug says the pass is refusing rather than reading zero.

    So the fact surfaces at WARNING. It must NOT surface once per tick for a
    condition that persists for minutes, so a steady refusal repeats at most
    once per :data:`RECONCILE_REFUSAL_WARN_INTERVAL_SECS`; a CHANGE of reason
    bypasses the floor, because a different unreadable source is a different
    event worth its own line. The exact reason (which source, which error)
    stays at debug every tick for a reader who wants the detail.
    """
    self._deps.logger.debug("runtime reconcile skipped: %s", reason)
    now = self._deps.monotonic()
    last = self.state.reconcile_refusal_warned_at
    if (
        last is not None
        and reason == self.state.reconcile_refusal_reason
        and now - last < self.RECONCILE_REFUSAL_WARN_INTERVAL_SECS
    ):
        return
    self.state.reconcile_refusal_warned_at = now
    self.state.reconcile_refusal_reason = reason
    self._deps.logger.warning(
        "Runtime reconcile refused a pass and is reclaiming nothing and "
        "publishing no counts until its sources read again: %s. This warning "
        "repeats at most once per %.0fs while the condition persists (reason "
        "detail at debug).",
        reason,
        self.RECONCILE_REFUSAL_WARN_INTERVAL_SECS,
    )


def _clear_reconcile_refusal(self) -> None:
    """Log recovery once when a supported pass follows a refused one, then re-arm.

    Without this the first refusal after boot would consume the only WARNING
    the process emits for this condition, and a LATER refusal that arrived
    while the flag was still set (within the re-warn floor) would be silent --
    the original defect back in a subtler form. Clearing on the first supported
    pass says the reconciler is working again and re-arms the warn-once so the
    next outage warns immediately, exactly as ``kiro_readiness`` clears its own
    refusal flag on recovery.
    """
    if self.state.reconcile_refusal_reason is None:
        return
    recovered_from = self.state.reconcile_refusal_reason
    self.state.reconcile_refusal_warned_at = None
    self.state.reconcile_refusal_reason = None
    self._deps.logger.warning(
        "Runtime reconcile is reading its sources again and has resumed "
        "reclaiming and publishing counts (previously refusing: %s)",
        recovered_from,
    )


def _note_dead_runtime(self, pid: int, loop: asyncio.AbstractEventLoop) -> None:
    """Tell whoever still holds *pid* that the process behind it is gone.

    The reconciler retracts the record; this says so to the sessions that were
    using it, which is the difference between a tidy registry and a session
    that learns its runtime died only when its next turn times out. Reuses the
    recycle callback the RSS path already fires, so the notification a user
    sees is the one they already know.

    Called from the reconciler's worker thread, so the callback is SCHEDULED
    on *loop* rather than awaited here: a slow consumer must not hold the
    reconciliation open, and a coroutine cannot be awaited off-loop anyway.
    """
    keys = self._sessions_on_pid(pid)
    if not keys:
        return
    for key in keys:
        self._deps.logger.warning(
            "Runtime reconcile: session %s was on pid %s, which no longer exists",
            key,
            pid,
        )
        try:
            asyncio.run_coroutine_threadsafe(
                self._owner._fire_recycle_callback(key, reason="runtime process is gone"),
                loop,
            )
        except Exception:
            self._deps.logger.debug("Runtime reconcile: could not notify %s", key, exc_info=True)


def _note_scope_reap_failure(self) -> None:
    """Log an agent-scope reap escape: the traceback at debug, the fact at a bounded WARNING."""
    self._deps.logger.debug("agent-scope reap hook failed", exc_info=True)
    now = self._deps.monotonic()
    last = self.state.scope_reap_failure_warned_at
    if last is not None and now - last < self.PROBE_FAILURE_WARN_INTERVAL_SECS:
        return
    self.state.scope_reap_failure_warned_at = now
    self._deps.logger.warning(
        "Agent-scope reap failed, so no abandoned scope was reclaimed this tick "
        "(details at debug; this warning repeats at most once per %.0fs)",
        self.PROBE_FAILURE_WARN_INTERVAL_SECS,
    )


def _note_probe_failure(self, key: str) -> None:
    """Log a work-probe failure: the traceback at debug, the fact at a bounded WARNING."""
    self._deps.logger.debug(
        "Work probe failed for session %s; keeping it",
        key,
        exc_info=True,
    )
    now = self._deps.monotonic()
    last = self.state.probe_failure_warned_at
    if last is not None and now - last < self.PROBE_FAILURE_WARN_INTERVAL_SECS:
        return
    self.state.probe_failure_warned_at = now
    self._deps.logger.warning(
        "Sub-agent work probe failed for session %s; every idle, orphan and "
        "RSS reap is held until it answers again (details at debug; this "
        "warning repeats at most once per %.0fs)",
        key,
        self.PROBE_FAILURE_WARN_INTERVAL_SECS,
    )


def _active_pids(self) -> tuple[set[int], bool]:
    """Every pid something in this gateway still needs. Shields all three sweeps.

    The lease table is deliberately NOT a fifth source here, and the reason is
    about position rather than completeness. This set is gathered before the
    candidate scan and an event-loop hop before any signal, so a claim taken
    inside that window is missing from it however many sources it has -- and
    a cold-starting session's claim lands in exactly that window. The lease is
    therefore consulted where it can be authoritative: per pid, at the last
    read before the kill, in :meth:`_kill_authorized`, which every sweep's
    kill phase passes through.
    """
    active_pids, safe = self._deps.collect_active_pids(self._owner._sessions)
    active_pids.update(self._owner._pool_pids())
    active_pids.update(self._owner._in_flight_pids())
    active_pids.update(self._owner._companion_runtime_pids())
    return active_pids, safe


def _owner_is_gone(self, key: str) -> bool:
    """Whether *key*'s owning dashboard slot existed and is now closed.

    Two populations answer yes, to deliberately different questions. A
    ``dashboard:`` key is owned by a slot by construction, so the live set
    alone settles it; that is the long-standing behaviour and is unchanged.
    Any OTHER key is owned by a slot only if one claimed it -- a
    channel-born slot contributes its channel key, a linked slot its
    ``linked_session_key`` -- so it must have appeared in a published live
    set before its absence from that set means anything. Without that
    record, absence is equally true of a cron fire, a task step or a hook
    that is running right now and never had a tab.

    False while no live set has been published at all, so a build with no
    dashboard never reaps on this axis.
    """
    live = self.state.active_dashboard_slots
    if live is None or key in live:
        return False
    return key.startswith("dashboard:") or key in self.state.slot_owned_keys
