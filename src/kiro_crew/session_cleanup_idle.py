"""The idle sweep's policy: which sessions it may expire, the attached sub-agents and pending
injections that keep a session, and the dashboard slots it spares.

Each function here is a ``SessionCleanup`` method: the class binds it by name
(``session_cleanup.py``), so it reads and writes the cleanup's own state on the
instance, and a patch of the method on the class or on an instance reaches every
caller. It logs under ``kiro_crew.session_cleanup``.
"""

from __future__ import annotations

from collections.abc import Awaitable

from kiro_crew.messaging.link import is_channel_session_key


async def _expire_idle_hook(self) -> None:
    if not self.state.idle_sweep_enabled:
        return
    try:
        await self._owner._expire_idle(self.state.idle_timeout)
    except Exception:
        self._deps.logger.exception("Cleanup loop: _expire_idle crashed; continuing")


def _injection_pending(self, key: str) -> bool:
    """Fail-closed read of "is a completion injection in flight for *key*?".

    Synchronous by contract, which is what lets it be asked in the last
    breath before ``reset`` without reopening the window it closes. An
    unreadable counter is an unknown turn, not the absence of one, so it
    keeps the session.
    """
    try:
        return bool(self._deps.has_pending_injection(key))
    except Exception:
        self._deps.logger.debug(
            "Injection probe failed for session %s; keeping it",
            key,
            exc_info=True,
        )
        return True


async def _has_attached_subagents(self, key: str) -> bool:
    """Fail-closed wrapper around the injected work probes.

    A probe that raises is a probe that cannot see the children, not a
    session with none; recycling on that answer is exactly the hazard the
    guard exists to prevent, so an error keeps the session.

    An AWAITABLE answer is awaited: the dashboard's probe reads the task
    store off the loop, and a sync probe (a double, a build with no queue)
    answers straight away.

    A PENDING COMPLETION INJECTION also counts as attached work, and is
    asked FIRST because it costs no await. The gateway increments that
    counter before awaiting the injected turn's store read, so in the window
    before ``get_or_create`` the session holds no semaphore, has no running
    child (the delivering sub-agent is already ``done``) and, with its tab
    closed, no in-flight delivery either. Every signal this guard otherwise
    reads is absent while a turn is committed to that session, and the reset
    discards the very runtime the injection is about to write into.

    That read happens BEFORE the probe below suspends, so it cannot see an
    injection that starts inside the await. It is therefore not sufficient on
    its own: a caller that resets after awaiting this wrapper re-asks
    ``_injection_pending`` immediately before the act. Every such caller does
    -- the idle sweep on both its axes and the RSS recycle.

    Fail-closed has a cost: a probe that RAISES system-wide keeps EVERY
    candidate on every path, so the idle sweep, the orphan axis and the RSS
    recycle all stop reaping until it recovers. That must be visible above
    debug, but not once per candidate per tick, so the warning is bounded
    to one per ``PROBE_FAILURE_WARN_INTERVAL_SECS`` across all keys and each
    failure keeps its traceback at debug. The warning covers only an
    exception that escapes the probe: an unreadable task store does not
    raise here, because ``subagents_attached_async`` absorbs it one layer
    down and answers "attached" (``taskq_bridge.UNKNOWN_PENDING``), so that
    cause reaches the sweep as an ordinary attached verdict and its
    per-key "still has sub-agent work" line, not as this warning.
    """
    try:
        if self._injection_pending(key):
            return True
        answer = self._deps.has_attached_subagents(key)
        if isinstance(answer, Awaitable):
            answer = await answer
        return bool(answer)
    except Exception:
        self._note_probe_failure(key)
        return True


def _adopt_idle_policy(self) -> float:
    """Re-derive the idle-sweep policy from the owner's CURRENT config.

    Returns the tick interval. Called at loop start and again before every
    sleep, so a ``session.timeout_secs`` or ``session.watchdog_rss_max_mb``
    write reaches the loop on its next tick from any writer -- the values
    are never frozen into the state for the loop's lifetime. The clamps are
    the loader's: a timeout in (0, 60) becomes 60, a negative or non-int RSS
    ceiling disables the check. Transitions are logged once, on change,
    so a steady config costs the loop nothing but two attribute reads.

    The returned interval is capped at :data:`MAX_TICK_INTERVAL_SECS`: the
    tick also drives the housekeeping sweeps, which must not slow down
    because an operator asked for long-lived sessions. See that constant for
    why the cap is the same 300 s the disabled path already used.
    """
    cfg = self._owner._cfg
    timeout = cfg.session.timeout_secs
    if not isinstance(timeout, int) or isinstance(timeout, bool):
        timeout = 0
    rss_cfg = getattr(cfg.session, "watchdog_rss_max_mb", 0)
    rss_max = max(0, rss_cfg) if isinstance(rss_cfg, int) and not isinstance(rss_cfg, bool) else 0
    changed = (timeout, rss_max) != self.state.idle_policy_source
    self.state.idle_policy_source = (timeout, rss_max)

    if 0 < timeout < 60:
        if changed:
            self._deps.logger.warning(
                "session.timeout_secs=%d is below minimum 60; clamping to 60",
                timeout,
            )
        timeout = 60
    idle_sweep_enabled = timeout > 0
    if not idle_sweep_enabled and changed:
        self._deps.logger.info(
            "Idle session sweep disabled (session.timeout_secs=%d); "
            "MCP/PID sweeps still run at default cadence",
            timeout,
        )
    self.state.idle_sweep_enabled = idle_sweep_enabled
    self.state.idle_timeout = timeout

    if rss_max != self.state.rss_max_mb:
        self._deps.logger.info(
            "session.watchdog_rss_max_mb now %d (was %d)", rss_max, self.state.rss_max_mb
        )
        self.state.rss_max_mb = rss_max

    return float(
        min(max(timeout // 6, 60), self.MAX_TICK_INTERVAL_SECS)
        if idle_sweep_enabled
        else self.MAX_TICK_INTERVAL_SECS
    )


def set_active_dashboard_slots(self, slot_keys: set[str]) -> None:
    """Adopt the dashboard's open-slot set as the live-owner authority.

    Publishing also RECORDS the keys as slot-owned, which is what later lets
    the sweep tell a session whose owner is gone from one that never had an
    owner. Recorded on publish rather than at session creation because this
    is the one call that already knows the answer.
    """
    live = set(slot_keys)
    self.state.active_dashboard_slots = live
    # Record slot-owned keys ONLY. A channel conversation is owned by its
    # channel, not by the tab that views it: a dashboard slot opened on a
    # Slack thread publishes the THREAD's own key, so dismissing that tab
    # says nothing about whether the thread is finished. Recording those
    # keys would put a live conversation on the terminated-owner axis and
    # tear its runtime down mid-thread. The sweep already skips
    # ``channel:``-prefixed keys for this reason; the other channel
    # namespaces (``slack:`` and its siblings) do not carry that prefix,
    # so the exclusion has to be spelled here as well.
    self.state.slot_owned_keys |= {k for k in live if not is_channel_session_key(k)}
    # Bound the record HERE as well as in the sweep, because the sweep is
    # not guaranteed to run: ``session.timeout_secs=0`` sets
    # ``idle_sweep_enabled`` false, and the prune lives inside the sweep, so
    # the record would then grow with every key ever published and nothing
    # would ever shrink it. Same expression as the sweep's prune -- a key is
    # worth remembering only while it has a live session or an open slot --
    # which makes the two idempotent rather than two policies. Reading the
    # session map unlocked is sound here: this method is synchronous and
    # every caller reaches it on the event loop, so no await can interleave.
    self.state.slot_owned_keys &= set(self._owner._sessions) | live


def _idle_exempt_keys(self) -> frozenset[str]:
    """The keys ``session.idle_exempt_keys`` lists and the idle hold names, off the idle clock.

    Read at every sweep, so a config write applies at the next one. Only the
    idle axis asks: a listed session whose slot has closed is still reaped as
    orphaned, and the RSS recycle never consults the list.
    """
    return frozenset(self._owner._cfg.session.idle_exempt_keys) | self._deps.idle_held_keys()
