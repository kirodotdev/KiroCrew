"""The idle sweep with the runtime fabric on: ``SessionCleanup._expire_idle`` with hibernation.

With the runtime fabric off ``session_cleanup.SessionCleanup._expire_idle`` is main's
sweep. With it on, its one seam calls :func:`expire_idle` here, a sweep with *self* the
``SessionCleanup`` handed in.
Over main's sweep it adds hibernation (``session_hibernate``: hibernated sessions
expire first, a hibernation defers a session's expiry to the ordinary timeout, the
limit and the activity re-check follow the hibernation limit, a co-tenant that ended
on a shared process counts as activity) and a turn admitted onto a key but not yet
holding its session (``session_idle_clock.turn_waiting``) keeps it, as a held
semaphore does.

Every kill, lease, reap, idle-limit, identity and sign-out rule is the one the moved
function had at the base. A change to main's sweep is carried here by hand;
``test_idle_sweep_fabric_seam.py`` pins main's function so the change is seen.
"""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING

from kiro_crew import session_hibernate as _hibernate
from kiro_crew.session_background_hold import background_hold_secs, hold_expired_reason
from kiro_crew.session_idle_clock import SweepTally as _SweepTally
from kiro_crew.session_idle_clock import idle_limit as _idle_limit
from kiro_crew.session_idle_clock import last_activity as _last_activity
from kiro_crew.session_idle_clock import turn_waiting as _turn_waiting
from kiro_crew.session_parts.policy import BACKGROUND_KEY

if TYPE_CHECKING:
    from kiro_crew.session_cleanup import SessionCleanup, SessionEntry


def _used_since(session: "SessionEntry", used_at: float) -> bool:
    """Whether a claim moved *session*'s ``last_used`` off *used_at*."""
    return session.last_used != used_at


async def expire_idle(self: "SessionCleanup", timeout_secs: int, tally: _SweepTally) -> None:
    now = self._deps.monotonic()
    automated_timeout_secs = self._owner._cfg.session.automated_idle_timeout_secs
    await _hibernate.expire_hibernated(self, now, timeout_secs, automated_timeout_secs)
    # The session object travels with its key: every judgement below is about THAT
    # incarnation, never one that took the key while this sweep was suspended.
    expired: list[tuple[str, bool, SessionEntry]] = []
    scan_stamps: dict[str, float | None] = {}
    #: Candidates only hibernation ends, with the ordinary limit they keep if held.
    early: dict[str, tuple[SessionEntry, int]] = {}
    #: The shared runtimes this sweep ended a tenant of.
    left_runtimes: list[object | None] = []
    total_checked = 0
    persistent_keys = self._deps.idle_kept_keys()
    channel_prefix = self._deps.get_channel_prefix()
    idle_exempt_keys = self._idle_exempt_keys()
    async with self._owner._lock:
        for key, session in self._owner._sessions.items():
            if key in persistent_keys or key.startswith(channel_prefix):
                continue
            total_checked += 1
            if session.semaphore.locked() or _turn_waiting(self._owner, key):
                continue
            full = _idle_limit(session, timeout_secs, automated_timeout_secs)
            limit = _hibernate.limit_for(self, key, session, full, now)
            idle = key not in idle_exempt_keys and now - _last_activity(session, limit) > limit
            orphaned = self._owner_is_gone(key)
            if idle or orphaned:
                expired.append((key, orphaned, session))
                scan_stamps[key] = _hibernate.scan_stamp(session)
                if limit < full and not orphaned:
                    early[key] = (session, full)
        # A key is only worth remembering while the thing it describes still
        # exists, which bounds the record by two finite sets rather than by
        # uptime: the live session map, and the open slots themselves.
        #
        # The second half is load-bearing. A slot publishes its linked key
        # as soon as it opens, which can be BEFORE any turn has created that
        # session, so a prune against the session map alone forgets the
        # record while the slot is still open. The session appears on the
        # first turn, the tab then closes, and nothing marks it as ever
        # having had an owner -- it would sit outside this axis and wait out
        # the idle clock. A key kept only because it is in the live set
        # cannot be reaped while it stays there, since _owner_is_gone
        # requires absence from that same set.
        live_now = self.state.active_dashboard_slots or set()
        self.state.slot_owned_keys &= set(self._owner._sessions) | live_now

    # The holds that read files, off the loop and outside the registry lock. A held
    # session is a candidate only when it is idle past the ordinary limit too.
    held: frozenset[str] = frozenset()
    if early:
        held = await asyncio.to_thread(
            _hibernate.held_on_disk, self, {key: entry for key, (entry, _full) in early.items()}
        )
        expired = [
            (key, orphaned, session)
            for key, orphaned, session in expired
            if key not in held or now - _last_activity(session, early[key][1]) > early[key][1]
        ]

    # the caller writes the summary, so it counts resets, not candidates
    for key, is_orphan, scanned in tally.walk(expired, total_checked):
        # BOTH axes, before the split. A turn already committed to this
        # session must not be reset under it, and the axis that found the
        # session says nothing about that: the idle clock can elect a
        # never-tabbed ``cron:`` parent whose ``last_used`` went stale during
        # a long sub-agent run, exactly while that sub-agent's completion
        # injection is suspended on its store read. Cheap and synchronous.
        if self._injection_pending(key):
            self._deps.logger.info(
                "Idle sweep: %s has a completion injection in flight - left running",
                key,
            )
            continue
        # Also BOTH axes: a free semaphore only proves the parent's OWN turn
        # is over. With session sharing on, sub-agents dispatched by that
        # turn keep running on this session's runtime after it ends, so the
        # semaphore cannot see them and the probe is the only witness. The
        # idle clock reaches this point too, because a long sub-agent run is
        # exactly what lets a parent's ``last_used`` go stale; expiring it
        # here (and firing on_session_expire ahead of the reset) discards
        # the children's work. Fail-closed: a probe that cannot answer keeps
        # the session.
        if await self._has_attached_subagents(key):
            self._deps.logger.info(
                "Idle sweep: %s looks %s but still has sub-agent work - left running",
                key,
                "orphaned" if is_orphan else "idle",
            )
            continue
        # Everything above was concluded BEFORE that await, and the probe
        # reads the task store off-loop, so the loop ran while this sweep
        # was suspended. Re-judge the candidate now, on BOTH axes, before
        # any side effect. ``on_session_expire`` below consolidates the
        # transcript, and a turn that began inside the await has already
        # flushed its user row into it; ``reset`` declining on the busy
        # semaphore afterwards does not undo a consolidation that has
        # already run over an unanswered prompt. Everything from here to
        # ``reset`` is synchronous, so these are the last reads before the
        # act.
        #
        # The counter first: an injection that STARTS inside the await is
        # invisible to the read above, which is the closed-tab case that
        # guard exists for.
        if self._injection_pending(key):
            self._deps.logger.info(
                "Idle sweep: %s began an injection mid-sweep - left running",
                key,
            )
            continue
        # Then the incarnation: a different session under the key is not
        # the one this sweep judged, and its transcript is not the one to
        # consolidate. ``reset`` would decline on the mismatch, but only
        # after the callback had already run. When the key is still absent
        # from the live set, its record described only the departed
        # incarnation's slot claim and must go so the newcomer cannot
        # inherit it. A live key was freshly republished by its reopened
        # slot, so that current claim must survive the stale verdict.
        if self._owner._sessions.get(key) is not scanned:
            live = self.state.active_dashboard_slots
            if is_orphan and (live is None or key not in live):
                self.state.slot_owned_keys.discard(key)
            self._deps.logger.info(
                "Idle sweep: %s changed hands mid-sweep - left running",
                key,
            )
            continue
        # Then the turn: the scan skipped a held semaphore, and a turn that
        # took it during the await is exactly as live.
        if scanned.semaphore.locked() or _turn_waiting(self._owner, key):
            self._deps.logger.info(
                "Idle sweep: %s began a turn mid-sweep - left running",
                key,
            )
            continue
        # Then the harness, on BOTH axes, for the reason the RSS recycle
        # asks it: a free semaphore and no attached sub-agent do not mean
        # the harness stopped working for this session. Work it launched to
        # run after the prompt keeps going with no turn and no tab, which is
        # what makes it look idle to ``last_used`` and abandoned to the
        # orphan axis. Synchronous, like every read from here to ``reset``.
        launch = self._harness_background_launch(scanned)
        hold = background_hold_secs(self._owner._cfg)
        if launch is not None and launch[0] <= hold:
            self._deps.logger.info(
                "Idle sweep: %s looks %s but its harness launched background "
                "work %.0fs ago (%s) - left running",
                key,
                "orphaned" if is_orphan else "idle",
                launch[0],
                launch[1],
            )
            continue
        # Then the clock and the exemption, on the idle axis only. A turn that
        # started AND finished inside the await released the semaphore again but
        # bumped ``last_used`` on its way in, so the session is not idle now, and
        # the idle hold may name the key by now. The orphan axis ignores both and
        # re-asks the live set below.
        full = _idle_limit(scanned, timeout_secs, automated_timeout_secs)
        limit = _hibernate.limit_for(self, key, scanned, full, held=key in held)
        runtime = _hibernate.runtime_of(scanned)
        seen = _hibernate.recheck_activity(
            scanned, limit, scan_stamps.get(key), any(left is runtime for left in left_runtimes)
        )
        if not is_orphan and (
            key in self._idle_exempt_keys() or self._deps.monotonic() - seen <= limit
        ):
            self._deps.logger.info(
                "Idle sweep: %s became active mid-sweep - left running",
                key,
            )
            continue
        if is_orphan:
            # Re-ask against the CURRENT live set, not the one the scan
            # read. Two awaits stand between them: the scan drops the lock,
            # and the probe above reads the task store off-loop. A slot can
            # reopen in either window, and reaping on the stale answer is
            # how a session the user just resumed loses its runtime.
            #
            # Position is the point. This must be the LAST read of the live
            # set before the act, so it sits AFTER the probe and nothing
            # between it and ``reset`` may suspend -- the counter, the
            # turn-active read and the expire callback below are all
            # synchronous. Asking any earlier reopens the window it closes.
            if not self._owner_is_gone(key):
                self._deps.logger.info(
                    "Idle sweep: %s regained its slot before reset - left running",
                    key,
                )
                continue
            self._deps.logger.warning(
                "Expiring orphaned session (slot gone): %s",
                key,
            )
        else:
            self._deps.logger.warning("Expiring idle session: %s", key)
        # Past the hold (inside it the session was kept above), so the
        # launched work may still be running and this expiry may stop it.
        hold_reason = (
            None if launch is None else hold_expired_reason(launch, hold, orphaned=is_orphan)
        )
        if hold_reason is not None:
            self._deps.logger.warning("Idle sweep: %s %s", key, hold_reason)

        # The historical attempt counter increments before the race-safe reset;
        # the hang-resilience counter below is gated on the reset succeeding.
        self._deps.stats_factory().inc_session_cleaned()
        try:
            entry = self._owner._sessions.get(key)
            provider = getattr(entry, "provider", None)
            turn_active = provider is not None and self._deps.provider_has_active_turn(provider)
        except Exception:
            turn_active = False

        # A hibernation ends the resident copy only: the session's expiry (and its
        # consolidation) waits for the ordinary timeout (``session_hibernate``).
        hibernating = not is_orphan and _hibernate.defer_expiry(
            self, key, scanned, full, _last_activity(scanned, full)
        )
        # ``_bg`` has no chat to learn from.
        if self._owner.on_session_expire and not hibernating and key != BACKGROUND_KEY:
            try:
                self._deps.sel_factory().log_api_access(
                    caller="session_manager",
                    operation="consolidate_session_expire",
                    outcome="allowed",
                    source="idle_sweep",
                    resources=key,
                )
                self._owner.on_session_expire(key)
            except Exception:
                self._deps.logger.debug(
                    "on_session_expire (or SEL) failed for %s",
                    key,
                    exc_info=True,
                )

        # Release the record together with the incarnation it describes, but
        # ONLY when the owner is gone. The prune above runs during the scan,
        # before any reset pops a key, so a record that survives an orphan
        # reap outlives its session: a cron fire or task step arriving under
        # the SAME key before the next scan is present at prune time,
        # inherits the record, and is then judged orphaned even though this
        # incarnation never had a tab. Keying by string is what makes that
        # inheritance possible.
        #
        # An IDLE reap is the opposite case and must keep the record. There
        # the slot is typically still open -- that is why the owner-gone
        # test said no -- and the record describes the SLOT's claim, which
        # outlives any one session under it. Releasing it here would leave
        # the slot's next session unrecorded, so closing that tab later
        # would not reap it and it would wait out the idle clock instead.
        #
        # Discard BEFORE the reset rather than after it succeeds. A publish
        # landing inside reset's await re-adds the key, which is the right
        # answer when a slot reopens for it; a discard placed after would
        # erase that fresh record instead. set.discard is synchronous, so
        # it does not reopen the window the re-assert above closes.
        if is_orphan:
            self.state.slot_owned_keys.discard(key)

        # Pin the reset to the incarnation this sweep actually judged, on
        # BOTH paths. Every test above -- idle or orphaned, the probe, the
        # live-set re-assert -- was asked about ``scanned``, and the probe
        # suspends on each axis, so the key may by now hold a DIFFERENT
        # session: a fire under the same cron key, or a tab reopened and a
        # turn taken. ``reset`` revalidates identity under its own lock and
        # declines on a mismatch, so a fresh incarnation keeps its runtime
        # instead of inheriting a verdict about its predecessor. A key-only
        # idle reset would shut down exactly that replacement runtime.
        # ``reset`` suspends on the registry lock, so an injection or a claim
        # (``last_used`` moves) can begin before the pop: both are re-read there.
        #
        # Expiry recycles a PROCESS; the conversation survives on disk and
        # resumes through ``session/load``. So this is not a parent end, and
        # the session's in-flight sub-agent runs are left alone -- they have
        # a conversation to deliver into, and their own run timeout bounds
        # them. That is why the call does not pass ``ends_conversation``.
        used_at = scanned.last_used
        reset_done = await self._owner.reset(
            key,
            expect_session=scanned,
            skip_if_busy=True,
            skip_if_injecting=True,
            refuse_if=functools.partial(_used_since, scanned, used_at),
        )
        if not reset_done:
            # The release above ran BEFORE the reset, so a reset that
            # DECLINED leaves the record stripped from a session that is
            # still registered. Put it back. Without this the key leaves
            # the terminated-owner axis for good: while its tab stays
            # closed it is absent from the live set, carries no
            # ``dashboard:`` prefix, and nothing else re-adds it, so it
            # would hold its runtime and its per-session MCP servers until
            # the idle clock -- the cost this axis exists to cut short, for
            # a session that survived only because it was momentarily busy.
            #
            # Conditioned on ``is_orphan`` because only that path released
            # the record: adding a key here on the idle path could CREATE a
            # record for a session no slot ever claimed, which is exactly
            # what puts a cron fire or task step on this axis wrongly. Also
            # conditioned on the SAME session still holding the key, which
            # covers both reasons a reset declines. Busy: the session the
            # release described is still there, so the claim is still its
            # claim and goes back. Replaced: some other incarnation took the
            # key, and handing IT the record would grant a claim it never
            # made -- the inheritance this release exists to prevent. A
            # publish that re-added the key inside the await is unaffected,
            # since set.add is idempotent; that is the reopened-slot case.
            if is_orphan and self._owner._sessions.get(key) is scanned:
                self.state.slot_owned_keys.add(key)
            self._deps.logger.info(
                "Idle sweep: %s not reset (busy, or the key changed hands) — left running",
                key,
            )
        else:
            if _hibernate.on_shared_process(scanned):
                left_runtimes.append(runtime)
            tally.ended.append(key)
            if hibernating:
                _hibernate.note_left_early(key)
            self._deps.emit_counter(
                self._deps.get_session_idle_expired_event(),
                {"turn_active": turn_active, "orphaned": bool(is_orphan)},
            )
            # Tell the chat, which otherwise resets with no explanation.
            # After ``reset``, so nothing here reopens a pre-reset window.
            if not is_orphan and self._owner.on_idle_expired:
                try:
                    self._owner.on_idle_expired(key)
                except Exception:
                    self._deps.logger.warning(
                        "on_idle_expired callback failed for %s", key, exc_info=True
                    )
            if hold_reason is not None:
                await self._owner._fire_recycle_callback(key, reason=hold_reason)
