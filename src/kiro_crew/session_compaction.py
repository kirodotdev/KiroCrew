"""Context-compaction policy and execution for :mod:`kiro_crew.session`.

The coordinator depends on a small owner facade instead of importing
``kiro_crew.session``. Session allocation and teardown own the registry, its lock and
the exact-identity ``_recycling`` marker; compaction borrows those seams without
becoming a second session manager.

``_compact_session`` starts the ``compaction.keep`` shadow measurement
(``decisions/points/compaction_keep.py``) before a native arm runs; a rotation that
finishes without handing to native never starts it. The task observes only.

Calls between patchable ``SessionManager`` methods go back through the owner, which
keeps the monkeypatch surface and one authoritative place for lifecycle operations
such as guarded reset and queue retirement.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew import background_compaction_scope
from kiro_crew import session_compaction_kept_session as _kept
from kiro_crew import session_compaction_mark
from kiro_crew import session_compaction_rotation as _rotation
from kiro_crew.agent_sdk import stale_compaction
from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_of
from kiro_crew.messaging.commands import compact_unsupported_backend as _compact_unsupported_backend
from kiro_crew.messaging.queue_drain import entry_channel, wake_other_drains
from kiro_crew.metrics.events import CONTEXT_COMPACTIONS, emit_counter
from kiro_crew.metrics.sessions import (
    END_REASON_RECYCLED,
    record_session_ended,
    record_session_started,
    started_trigger_of,
)
from kiro_crew.session_compaction_kas_budget import (
    TimeoutBackoff,
    arm_timeout_backoff,
    compact_run_budget_secs,
    failed_by_timeout,
    timeout_backoff_declines,
)
from kiro_crew.session_compaction_methods import COMPACTION_METHOD_NATIVE
from kiro_crew.session_idle_compaction import (
    COMPACT_TRIGGER_IDLE,
    IdleCompaction,
    Scheduler,
    provider_prompt_cache_lifetime,
)
from kiro_crew.session_lifecycle import allocation_identity, clear_stop_declined

if TYPE_CHECKING:
    from kiro_crew.providers.base import LLMProvider


#: The session was compacted: its history was summarized and it kept going.
COMPACT_OUTCOME_COMPACTED = "compacted"
#: The session was REPLACED after a compaction it COULD have had failed -- the
#: in-place ``/compact`` timed out or errored, so the provider was recycled instead.
#: A distinct value from ``compacted`` because the two are equally "successful" to a
#: caller that only needs to know the session has headroom again, and telling a user
#: they were compacted when they were replaced is the exact class of untruth this
#: vocabulary exists to prevent.
COMPACT_OUTCOME_RECYCLED = "recycled"
#: The session was replaced because NOTHING could have compacted it: the backend is a
#: member of ``ACP_BACKENDS_CONTEXT_RECYCLE`` and no compaction reaches it from either
#: side. Separate from ``recycled`` because only this one may say the backend cannot
#: compact -- a kiro-cli or opencode session reaches the value above, and claiming a
#: missing capability there would be false about a harness that has it and merely
#: failed once.
COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE = "restarted_uncompactable"
#: The session was compacted in place by ``session.idle_compaction`` while the chat
#: was quiet, before its prompt cache expired. Separate from ``compacted`` so the
#: notice can say why the context meter dropped with no turn running.
COMPACT_OUTCOME_COMPACTED_IDLE = "compacted_idle"
#: A context restart is held -- after a failed compaction, or on a backend that has
#: none: sub-agents still run on this session's process, and restarting it now would
#: end them. Sent with ``success=False``. Both arms send it, so a notice for it names
#: neither cause.
COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS = "waiting_for_subagents"
#: The in-flight compaction was ended by a user Stop, not by the harness. Sent with
#: ``success=False``. A separate value because the failure arm's other destination is
#: a RECYCLE, and a Stop the user pressed must never read as "compaction didn't
#: succeed, so the session was restarted": the session is not recycled on this
#: outcome, the cooldown is armed and the next threshold reading retries.
COMPACT_OUTCOME_CANCELLED = "cancelled"
#: The compaction ran but freed too little and the reading stayed critical, so
#: ``_reset_still_critical`` reset the session with its conversation cleared: the
#: successor's replay is suppressed and its next turn starts without the history.
#: Sent with ``success=True`` (the session has headroom again). Separate from
#: ``compacted`` because no summary is kept, and from ``recycled`` because no
#: excerpt of the transcript is replayed.
COMPACT_OUTCOME_RESET = "reset"

#: Why a compaction started, the ``trigger`` label on ``kirocrew.context.compactions``.
#: ``threshold``: context use crossed the session's auto-compact threshold.
COMPACT_TRIGGER_THRESHOLD = "threshold"
#: ``idle`` (``COMPACT_TRIGGER_IDLE``, from ``session_idle_compaction``):
#: ``session.idle_compaction`` compacted a quiet chat before its backend's prompt
#: cache expired.

#: Fired when *key* enters or leaves the compacting set, with the new membership.
CompactingCallback = Callable[[str, bool], None]


class CompactCallback(Protocol):
    """Surface hook fired once per compaction verdict.

    *outcome* says WHICH arm ran (compacted in place, recycled, or recycled
    because the backend cannot compact at all); *method* names what ran: the
    rotation method (``soft``) or ``native``. The surface needs both because a
    rotation, an in-place summary and a plain recycle reach it through the
    same call with ``success=True``, and the notice it posts has to say which
    one the user now lives with.
    """

    async def __call__(  # noqa: E704
        self,
        key: str,
        pct: float,
        *,
        success: bool,
        outcome: str = COMPACT_OUTCOME_COMPACTED,
        method: str,
    ) -> None: ...


@dataclass(slots=True)
class CompactionState:
    """Mutable state owned exclusively by the compaction boundary."""

    compacting: set[str] = field(default_factory=set)
    #: The task running each in-flight compaction, keyed like ``compacting`` and
    #: kept in step with it by ``_set_compacting``. ``compaction_waits_for_turn``
    #: compares it with ``turn_owner`` to tell the compaction holding the turn
    #: permit from the turn it is still waiting behind.
    compaction_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    #: Keys whose in-flight recycle is happening because NOTHING could compact them,
    #: as opposed to because a compaction failed. Written by ``_recycle_held`` and
    #: consumed by ``_fire_compact_callback`` at the end of the same recycle, so it
    #: holds at most the handful of keys recycling right now.
    uncompactable_recycles: set[str] = field(default_factory=set)
    cooldown_until: dict[str, float] = field(default_factory=dict)
    #: The long hold after a KAS ``/compact`` ran out of time
    #: (``session_compaction_kas_budget``), apart from ``cooldown_until`` so the
    #: 60 s failure cooldown every other path arms keeps its meaning.
    timeout_backoff: dict[str, TimeoutBackoff] = field(default_factory=dict)
    pending_verdict: dict[str, float] = field(default_factory=dict)
    #: Per-session threshold overrides (folded key -> pct). A key absent here
    #: falls back to the default its agent declares, then to the published
    #: global (``cfg.session.autocompact_pct``).
    #: Deliberately independent of ``_sessions`` membership: an override is a
    #: user preference on the conversation, so it survives session resets and
    #: recycles, and is re-seeded from slot persistence after a restart.
    pct_overrides: dict[str, float] = field(default_factory=dict)
    #: The trigger of each in-flight compaction that is not ``threshold``, keyed
    #: like ``compacting`` and cleared with it by ``_set_compacting``. Read by the
    #: arms of ``_compact_session`` and by ``_fire_compact_callback``, so the
    #: trigger reaches them without changing the owner seams they are called through.
    compaction_triggers: dict[str, str] = field(default_factory=dict)
    on_compacted: CompactCallback | None = None
    #: Observer of the ``compacting`` set, so a surface can show a compaction WHILE
    #: it runs rather than only announce its verdict. Synchronous and fail-soft: it
    #: is called from the same tick that commits the membership change.
    on_compacting_changed: CompactingCallback | None = None
    #: Sessions being rotated ON PURPOSE (folded key -> method name), held for
    #: the span of the rotation: from the held permit through the sub-agent wait,
    #: the restart and its ``_recycle_held``. The same recycle primitive serves the native
    #: failure path, so this is what tells the success counter a rotation apart
    #: from a replaced provider, and what makes every notice posted inside the
    #: rotation (a Stop's, a failed start's, its own) name the method.
    rotating: dict[str, str] = field(default_factory=dict)
    #: Whether the surface holds a transcript that re-seeds *key*'s successor
    #: (``SessionManager.set_compaction_seed_probe``). The coordinator owns no
    #: transcript, and the dashboard replay is the only thing that re-seeds a
    #: rotated session, so a rotation asks this before it projects. Synchronous and
    #: cheap (no transcript read); ``False``, or no probe, makes ``soft``
    #: ``unavailable``, so ``native`` runs.
    seed_probe: Callable[[str], bool] | None = None


@dataclass(frozen=True, slots=True)
class CompactionDeps:
    """Runtime seams supplied by ``session.py`` when the coordinator is wired.

    The callable values are intentional.  Existing tests and internal
    companions patch names in ``kiro_crew.session`` after constructing a
    manager, so the owner should inject small forwarding lambdas rather than
    frozen snapshots of those names.  ``get_recorder`` remains part of the
    dependency boundary even though the current compaction path emits no
    metric; it prevents a later metric from re-introducing the metrics/session
    import edge.
    """

    logger: logging.Logger
    is_cc_managed: Callable[[Any], bool]
    get_recorder: Callable[[], Any]
    context_pct_is_unknown: Callable[[LLMProvider], bool]
    unlink_session_queue: Callable[[Any], None]
    compact_wait_timeout_secs: Callable[[], float]
    compact_result_wait_secs: Callable[[float, float], float]
    context_warn_margin_pct: float
    compact_result_wait_margin_secs: float
    compact_failure_cooldown_secs: float
    compact_min_effect_pct_points: float
    post_compact_reset_pct: float
    #: How long a restart waits for sub-agents sharing the process it would kill,
    #: and how often it looks again while it waits.
    cotenant_wait_secs: float = 600.0
    cotenant_poll_secs: float = 2.0
    #: The compaction threshold the agent a live session runs declares, or
    #: ``None`` when it declares none (or there is no live session). Given the
    #: ``_Session`` object, so this boundary needs no config import to answer.
    agent_autocompact_pct: Callable[[Any], float | None] = lambda _session: None
    #: The prompt-cache lifetime, in seconds, of the backend behind a provider,
    #: or ``None`` when Crew cannot know it (``session_idle_compaction``).
    prompt_cache_lifetime_secs: Callable[[Any], float | None] = provider_prompt_cache_lifetime
    #: The idle timers' monotonic clock and scheduler; ``None`` schedules on the
    #: running loop.
    idle_clock: Callable[[], float] = time.monotonic
    idle_schedule: Scheduler | None = None


class _CompactionOwner(Protocol):
    """Structural contract implemented by the ``SessionManager`` facade."""

    _cfg: Any
    _sessions: dict[str, Any]
    _lock: asyncio.Lock
    _recycling: dict[str, Any]
    _session_map: Any
    _background_tasks: set[asyncio.Task[Any]]

    def _fold_key(self, key: str) -> str: ...

    def _idle_held_keys(self) -> frozenset[str]: ...

    def _advance_session_generation(self, key: str) -> int: ...

    def _trigger_compaction(
        self, key: str, reason: str, pct: float, provider: LLMProvider
    ) -> str | None: ...

    def _compaction_gate_decision(
        self, key: str, provider: LLMProvider, pct: float
    ) -> str | None: ...

    async def _compact_session(self, key: str, pct: float) -> str: ...

    async def _compact_in_place(self, key: str, session: Any, pct: float) -> str: ...

    async def _recycle_held(
        self, key: str, session: Any, pct: float, *, uncompactable: bool = False
    ) -> None: ...

    async def _recycle_unmanaged(self, key: str, session: Any, pct: float) -> str: ...

    def _settle_compact_cooldown(
        self, key: str, provider: LLMProvider, pct_before: float
    ) -> bool: ...

    def _judge_compact_effect(self, key: str, pct_before: float, pct_after: float) -> bool: ...

    async def _reset_still_critical(
        self, key: str, pct_before: float, pct_after: float, *, expect: Any | None
    ) -> bool: ...

    async def _fire_compact_callback(
        self, key: str, pct: float, *, success: bool, outcome: str | None = None
    ) -> None: ...

    def mark_needs_reinjection(self, key: str) -> None: ...

    def stop_generation(self, key: str) -> int: ...

    def absorb_orphaned_release(self, key: str) -> bool: ...

    def _lifecycle_boundary(self) -> Any: ...

    async def get_or_create(self, key: str, **kwargs: Any) -> Any: ...

    def release(self, key: str) -> None: ...

    def get_channel(self, key: str) -> str | None: ...

    async def reset(
        self,
        key: str,
        *,
        expect_session: Any | None = None,
        skip_if_busy: bool = False,
        clear_conversation: bool = False,
        ends_conversation: bool = False,
    ) -> bool: ...


def _compaction_unmanaged_backend(provider: LLMProvider) -> str | None:
    """Backend id this provider names as compacted by NOBODY, else None.

    :func:`_compact_unsupported_backend` says Crew may not send ``/compact``; this
    says whether anything else bounds the context. A harness that summarizes on its
    own (``ACP_BACKENDS_HARNESS_MANAGED_COMPACTION``) answers ``None`` here. A
    backend id from BOTH means no compaction anywhere, so skipping its threshold
    would leak.

    Only a non-empty ``str`` counts, so ``object()`` and ``MagicMock`` providers
    cannot pass a truthy attribute off as a claim that nothing compacts.
    """
    backend = getattr(provider, "compaction_unmanaged_backend", None)
    return backend if isinstance(backend, str) and backend else None


def _harness_managed_backend(provider: LLMProvider) -> str | None:
    """Backend id this provider names as compacting on its own initiative.

    The global threshold leaves such a harness alone even when Crew could hand
    it a manual ``/compact``: its own summarization bounds the context. An
    explicit threshold (a per-session override or the agent's declared
    ``autocompact_pct``) asks for that point to move earlier, so there Crew
    compacts a harness that serves ``/compact``
    (:meth:`CompactionCoordinator.crew_compacts_harness_managed`). Same
    ``str`` contract as its siblings.
    """
    backend = getattr(provider, "harness_managed_compaction_backend", None)
    return backend if isinstance(backend, str) and backend else None


def _compaction_harness_managed(provider: LLMProvider) -> bool:
    """True when the harness POSITIVELY claims it bounds its own context.

    The two reasons a decline happens, told apart. A member of
    ``ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`` answers a backend id to
    :func:`_compact_unsupported_backend` and ``None`` to
    :func:`_compaction_unmanaged_backend`, and so does a backend in NO compaction
    set at all -- the two are indistinguishable from those two answers alone,
    which is why this asks the provider its own third question instead of
    inferring from them. A provider that does not answer it is taken as
    harness-managed, matching the ABC default: that is the reading that changes
    no log line.
    """
    claimed = getattr(provider, "compaction_self_managed", None)
    return claimed is not False


def _reports_async_compaction_status(provider: LLMProvider) -> bool:
    """Whether *provider*'s compaction result arrives apart from the ``/compact`` turn.

    Read from the backend's ``compacts_inline`` capability. Of the backends
    with a prompt-cache lifetime (the only ones an idle compaction runs on),
    False is kiro, whose ``_kiro.dev/compaction/status`` the status readers
    count. A backend added to that lifetime table with ``compacts_inline``
    False must report the same way, or its debt is never paid. A provider that
    carries no real capability record answers False, so no debt is recorded.
    """
    if capabilities_of(provider) is UNKNOWN_BACKEND_CAPABILITIES:
        return False
    return capabilities_of(provider).compacts_inline is False


class CompactionCoordinator:
    """Coordinate context compaction while ``SessionManager`` remains facade."""

    def __init__(
        self,
        owner: _CompactionOwner,
        deps: CompactionDeps,
        *,
        state: CompactionState,
    ) -> None:
        self._owner = owner
        self._deps = deps
        self.state = state
        #: The ``session.idle_compaction`` trigger (``session_idle_compaction``).
        self.idle = IdleCompaction(self)

    def check_context_usage(
        self, key: str, provider: LLMProvider, *, defer_compaction: bool = False
    ) -> float:
        """Record usage and fire background compaction at the configured threshold."""
        owner = self._owner
        key = owner._fold_key(key)
        pct = provider.context_usage_pct()

        # The prompt counter also drives the background-session recycle policy.
        session = owner._sessions.get(key)
        if session:
            session.prompt_count += 1
            self._record_floor(key, session, provider, pct)
        self._observe_for_upkeep(key, provider, pct)

        # Only the proactive threshold may yield to an admitted human answer.
        # Keep the critical ceiling, unknown readings, pending verdicts and
        # existing compactions on their ordinary path; native limits stay native.
        if (
            defer_compaction
            and 0 < pct < self._deps.post_compact_reset_pct
            and self.compaction_due_after_turn(key, provider)
        ):
            self._deps.logger.info(
                "Session %s context at %.0f%% -- deferring compaction for human reply", key, pct
            )
            return pct

        # Go through the owner so patches on SessionManager._trigger_compaction
        # keep intercepting the call after this extraction.
        decline = owner._trigger_compaction(key, f"context at {pct:.0f}%", pct, provider)
        self.idle.arm_after_turn(key, provider, pct, decline)

        if decline == "cc_managed":
            if pct > 0:
                self._deps.logger.info("Session %s context at %.0f%% (CC-managed)", key, pct)
        elif decline == "below_threshold":
            warn_at = self.effective_autocompact_pct(key) - self._deps.context_warn_margin_pct
            if warn_at > 0 and pct >= warn_at:
                self._deps.logger.warning("Session %s context at %.0f%%", key, pct)
            elif pct > 0:
                self._deps.logger.info("Session %s context at %.0f%%", key, pct)
        return pct

    def _observe_for_upkeep(self, key: str, provider: LLMProvider, pct: float) -> None:
        """Hand the turn's reading to the pinned-memory upkeep reminder; never raises."""
        try:
            from kiro_crew import pinned_memory_upkeep

            known = pct > 0 and not self._deps.context_pct_is_unknown(provider)
            pinned_memory_upkeep.observe(
                key,
                pct if known else None,
                self.effective_autocompact_pct(key),
                self._deps.context_warn_margin_pct,
            )
        except Exception:
            self._deps.logger.debug("pinned memory upkeep: reading not kept", exc_info=True)

    def _record_floor(self, key: str, session: Any, provider: LLMProvider, pct: float) -> None:
        """Pin a session that started with no history to its first confirmed reading.

        ``floor_pending`` is set on the session whose cold start consumed a
        replay suppression (``SessionManager.consume_replay_suppression``), so
        it started with no conversation.  Its first CONFIRMED reading is the
        floor a fresh session on this key reads before anyone has said
        anything.  Recorded once per provider and never lowered: a reading that
        arrives after telemetry confirms may include turns that ran meanwhile,
        which only over-states the floor -- and an over-stated floor declines a
        reset, never forces one.  The flag lives on the session so it dies with
        it; nothing here outlives the registry entry.  Bookkeeping, not a gate:
        it decides nothing about compaction and lives outside the ladder.
        """
        if not getattr(session, "floor_pending", False):
            return
        if pct <= 0 or self._deps.context_pct_is_unknown(provider):
            return
        session.floor_pending = False
        if getattr(session, "floor_pct", None) is None:
            session.floor_pct = pct
            self._deps.logger.info(
                "Session %s context floor recorded at %.0f%% (fresh session, no history)",
                key,
                pct,
            )

    async def compact_if_needed(self, key: str) -> str:
        """Await a compaction attempt before a between-turn caller proceeds."""
        owner = self._owner
        key = owner._fold_key(key)
        session = owner._sessions.get(key)
        if session is None:
            return "absent"
        provider = session.provider
        pct = provider.context_usage_pct()

        # Both entry points consume the facade seam so a patched gate has the
        # same effect on awaited and fire-and-forget compaction.
        decline = owner._compaction_gate_decision(key, provider, pct)
        if decline is not None:
            return decline
        self._deps.logger.warning("Session %s compacting — context at %.0f%% (awaited)", key, pct)
        # There is deliberately no await between the membership check in the
        # gate and this commit; that is the event-loop dedup handshake.
        self._set_compacting(key, True)
        current = asyncio.current_task()
        if current is not None:
            self.state.compaction_tasks[key] = current
        return await owner._compact_session(key, pct)

    def _is_idle_trigger(self, key: str) -> bool:
        return self.state.compaction_triggers.get(key) == COMPACT_TRIGGER_IDLE

    def set_compact_callback(self, cb: CompactCallback | None) -> None:
        """Register the callback fired after each terminal compact attempt."""
        if self.state.on_compacted is not None and cb is not None:
            self._deps.logger.warning(
                "Compact callback already registered; replacing existing handler"
            )
        self.state.on_compacted = cb

    def set_compacting_callback(self, cb: CompactingCallback | None) -> None:
        """Register the observer of the compacting set (see ``CompactionState``)."""
        self.state.on_compacting_changed = cb

    def is_compacting(self, key: str) -> bool:
        """Whether a compaction is in flight on *key* (folded or not)."""
        return key in self.state.compacting or self._owner._fold_key(key) in self.state.compacting

    def compaction_waits_for_turn(self, key: str) -> bool:
        """Whether *key*'s compaction is still waiting for a turn that holds the session.

        A trigger commits the compaction (``is_compacting``) before its task has
        the turn permit, and the task then waits up to ``compact_wait_timeout_secs``
        for it. Until then the turn holding the permit owns the session, so a Stop
        pressed in that window is aimed at that turn, not at a ``/compact`` turn.
        True only when the permit is held by a live task other than the
        compaction's own. Every other state answers False, including a compaction
        with no recorded task, so the Stop decline keeps its old reach there.

        The holder is read from ``turn_owner``. Each compaction path names itself
        there in the step its acquire returns (the Claude arm of
        ``_compact_session``, ``_recycle_unmanaged``, ``_compact_in_place``,
        ``_rotate``), and every release clears it in the same step
        (``SessionManager.release``, those four paths, ``recycle_background``), so
        the record never names a task that
        let the permit go. In the hand-off from a turn to the parked compaction the
        record names nobody, and a Stop there is declined: the permit is already the
        compaction's.
        """
        folded = self._owner._fold_key(key)
        task = self.state.compaction_tasks.get(folded)
        session = self._owner._sessions.get(folded)
        if task is None or session is None or folded not in self.state.compacting:
            return False
        semaphore = getattr(session, "semaphore", None)
        holder = getattr(session, "turn_owner", None)
        if semaphore is None or not semaphore.locked() or holder is task:
            return False
        return isinstance(holder, asyncio.Task) and not holder.done()

    def _set_compacting(self, key: str, on: bool) -> None:
        """The ONE writer of ``state.compacting``: commit, then tell the observer.

        Membership is committed before the observer runs, so a reader the observer
        wakes (a slot broadcast) sees the same answer ``is_compacting`` gives. The
        observer is a surface concern and may not fail a compaction, so it is
        guarded; a no-op transition (already in, already out) is not reported.
        """
        was = key in self.state.compacting
        if on:
            self.state.compacting.add(key)
        else:
            self.state.compacting.discard(key)
            self.state.compaction_tasks.pop(key, None)
            self.state.compaction_triggers.pop(key, None)
            # The markers this compaction's declines armed die with it, under
            # every spelling of the key a channel may have pressed with: the
            # next compaction, even one starting inside the window, owes its
            # own first refusal rather than inheriting a force from this one.
            clear_stop_declined(key, fold=self._owner._fold_key)
        if was == on:
            return
        cb = self.state.on_compacting_changed
        if cb is None:
            return
        try:
            cb(key, on)
        except Exception:
            self._deps.logger.debug("compacting observer failed for %s", key, exc_info=True)

    def _stop_generation(self, key: str) -> int:
        """The user-Stop counter for *key*; 0 when the owner cannot answer.

        Read before and after a compaction turn: a rise means a Stop landed on
        the session while its ``/compact`` ran, which is the one failure cause
        the failure arm must NOT answer with a recycle. Fail-soft to 0 so an
        owner double without the counter degrades to "no Stop seen".
        """
        probe = getattr(self._owner, "stop_generation", None)
        if not callable(probe):
            return 0
        try:
            return int(probe(key))
        except Exception:
            return 0

    def _record_idle_unresolved_status(self, session: Any) -> bool:
        """Record a terminal debt only for a backend with asynchronous statuses."""
        if not _reports_async_compaction_status(session.provider):
            return False
        return stale_compaction.discard_provider_stale_compaction_status(
            session.provider, within_secs=float(self._deps.compact_wait_timeout_secs())
        )

    async def _settle_idle_failure(self, key: str, pct: float) -> str:
        """The verdict for a failed idle compaction: the cooldown, and nothing else.

        The threshold trigger answers a failed in-place ``/compact`` with a
        restart, because its context is full. An idle chat's context is not, and
        restarting a session the user is not using to recover a compaction they did
        not ask for would only lose its history.
        """
        self._deps.logger.warning(
            "Session %s idle compaction failed at %.0f%% — cooldown, session kept", key, pct
        )
        self.state.cooldown_until[key] = time.monotonic() + self._deps.compact_failure_cooldown_secs
        await self._owner._fire_compact_callback(key, pct, success=False)
        return "failed"

    async def _settle_idle_unconfirmed(
        self, key: str, session: Any, pct: float, reported: str | None, stop_gen: int
    ) -> str | None:
        """The verdict for an idle ``/compact`` that did not report ``completed``.

        Called with the turn permit held. A reported ``failed`` is final and takes
        the cooldown. With no terminal status the harness may still be compacting,
        and a turn given the permit could read the late status and hang, so the
        ``/compact`` is cancelled and its late status drained first, for up to the
        configured compaction budget (``IdleCompaction.quiesce``). A late
        ``failed`` takes the cooldown; a late ``completed`` returns ``None`` so the
        caller settles it as a success. When neither arrives the session is kept
        exactly as it is: the cooldown is armed and the callback reports the idle
        failure, which says nothing was changed. Nothing is torn down or restarted,
        because both lose the conversation the idle path promises to keep: a
        restart on a kiro-cli chat with Tool Search on starts fresh with a bounded
        tail replay instead of resuming natively, and a resume attempted while the
        predecessor process still holds its session lock falls back to a fresh
        session the same way.
        """
        if reported == "failed":
            return await self._settle_idle_failure(key, pct)
        if reported == "completed":
            # The stream already said so and then timed out or raised before it
            # ended: the compaction happened, and a drain would wait for a status
            # the stream consumed. The caller settles it as a success.
            return None
        late = await self.idle.quiesce(key, session)
        # The drain awaits for up to the compaction budget. A force Stop in that
        # window reset the session and started its successor itself, so nothing
        # here may announce anything for the session it replaced.
        if self._stop_generation(key) > stop_gen:
            if late is None:
                self._record_idle_unresolved_status(session)
            return await self._settle_cancelled(key, pct)
        if self._owner._sessions.get(key) is not session:
            return "absent"
        if late == "completed":
            return None
        if late == "failed":
            return await self._settle_idle_failure(key, pct)
        self._deps.logger.warning(
            "Session %s idle compaction left no status at %.0f%% — cooldown, session kept",
            key,
            pct,
        )
        # Its terminal status can still arrive during a later turn. Only a
        # backend that reports through _kiro.dev/compaction/status leaves a
        # terminal for these readers. A normal reader discards that terminal.
        self._record_idle_unresolved_status(session)
        self.state.cooldown_until[key] = time.monotonic() + self._deps.compact_failure_cooldown_secs
        await self._owner._fire_compact_callback(key, pct, success=False)
        return "unconfirmed"

    async def _restart_after_failure(
        self,
        key: str,
        session: Any,
        pct: float,
        started: float,
        result_wait_used: float | None,
        stop_gen: int,
    ) -> str:
        """The threshold answer to a failed in-place ``/compact``: restart, permit held."""
        self._deps.logger.warning(
            "Session %s in-place /compact failed after %.0fs — recycling "
            "(semaphore held; async status wait %s)",
            key,
            time.monotonic() - started,
            "never reached" if result_wait_used is None else f"{result_wait_used:.0f}s",
            exc_info=True,
        )
        if not await self._await_cotenants(
            key, pct, stopped=lambda: self._stop_generation(key) > stop_gen
        ):
            # A force Stop landed during the wait: it reset the parent and
            # respawned its successor itself. This restart is stale, and
            # the sub-agents it would have stopped are the user's live work.
            return await self._settle_cancelled(key, pct)
        return await self._restart_held(key, session, pct)

    async def _settle_cancelled(self, key: str, pct: float) -> str:
        """The verdict for a compaction ended by a user Stop: cooldown, no recycle.

        The session keeps whatever the Stop left of it (a soft stop keeps the
        process; a hard stop already reset it and respawned its successor), and
        the next confirmed threshold reading retries after the cooldown. What
        this arm must not do is what the generic failure arm does: recycle the
        provider and tell the user compaction "didn't succeed".
        """
        self._deps.logger.warning(
            "Session %s compaction ended by a user Stop at %.0f%% — cooldown, no recycle",
            key,
            pct,
        )
        self.state.cooldown_until[key] = time.monotonic() + self._deps.compact_failure_cooldown_secs
        await self._owner._fire_compact_callback(
            key, pct, success=False, outcome=COMPACT_OUTCOME_CANCELLED
        )
        return "cancelled"

    def set_seed_probe(self, fn: Callable[[str], bool] | None) -> None:
        """Install the predicate the rotation method asks first; ``None`` uninstalls it."""
        if self.state.seed_probe is not None and fn is not None:
            self._deps.logger.warning("Compaction seed probe already installed; replacing it")
        self.state.seed_probe = fn

    def mark_needs_reinjection(self, key: str) -> None:
        """Flag the live session to restore skill context on its next turn.

        The flag is kept in the session map too (``session_compaction_mark``),
        so a resume after a restart still restores it.
        """
        folded = self._owner._fold_key(key)
        session = self._owner._sessions.get(folded)
        if session is not None:
            session.needs_context_reinjection = True
            session_compaction_mark.persist(self._owner._session_map, folded)

    async def _persist_reinjection_mark(self, key: str) -> None:
        """Write the session map's copy of a mark the caller armed on its own session.

        For the arms that set the in-memory flag on the session they hold, so a
        replacement registered under *key* is not looked up and armed instead.
        """
        session_map = self._owner._session_map
        session_compaction_mark.persist(session_map, self._owner._fold_key(key))
        await session_compaction_mark.aflush(session_map, key)

    def consume_needs_reinjection(self, key: str) -> bool:
        """Consume the one-shot post-compaction reinjection flag.

        Also True on every prompt while the session's status reader owes an
        abandoned idle compaction's terminal, and once after a reader dropped
        such a ``completed`` (``take_provider_context_reinjection``). That drop
        reaches no session, so the flag alone would miss a native compaction.
        And True once per session record when only the session map's copy
        survived a restart (``session_compaction_mark.take``).
        """
        folded = self._owner._fold_key(key)
        session = self._owner._sessions.get(folded)
        if session is None:
            return False
        owed = stale_compaction.take_provider_context_reinjection(session.provider)
        persisted = session_compaction_mark.take(session, self._owner._session_map, folded)
        if not (session.needs_context_reinjection or owed or persisted):
            return False
        session.needs_context_reinjection = False
        session.compaction_mark_taken = True
        return True

    def note_reinjection_landed(self, key: str) -> None:
        """Clear the session map's copy of the mark once a turn has landed."""
        folded = self._owner._fold_key(key)
        session = self._owner._sessions.get(folded)
        if session is not None:
            session_compaction_mark.settle(session, self._owner._session_map, folded)

    def set_autocompact_pct(self, key: str, pct: float | None) -> None:
        """Set or clear (``None``) this session's compaction-threshold override.

        The value is stored as given — range validation belongs to the facade
        (``SessionManager.set_autocompact_pct``), which owns the loader
        constants; this boundary deliberately stays free of config imports.
        """
        key = self._owner._fold_key(key)
        if pct is None:
            self.state.pct_overrides.pop(key, None)
        else:
            self.state.pct_overrides[key] = pct

    def effective_autocompact_pct(self, key: str) -> float:
        """This session's compaction threshold.

        Precedence, highest first: the session's own override (the slider),
        then the default the session's agent declares, then the global.
        """
        key = self._owner._fold_key(key)
        override = self.state.pct_overrides.get(key)
        if override is not None:
            return override
        agent_pct = self.agent_autocompact_pct(key)
        if agent_pct is not None:
            return agent_pct
        return self._owner._cfg.session.autocompact_pct

    def agent_autocompact_pct(self, key: str) -> float | None:
        """The threshold the agent behind *key*'s live session declares, else ``None``."""
        session = self._owner._sessions.get(self._owner._fold_key(key))
        if session is None:
            return None
        return self._deps.agent_autocompact_pct(session)

    def autocompact_pct_is_explicit(self, key: str) -> bool:
        """Whether *key*'s threshold was chosen for it rather than inherited.

        True for a per-session override (the slider) and for a default the
        session's agent declares; False when the session follows the global
        ``session.autocompact_pct``.
        """
        key = self._owner._fold_key(key)
        return key in self.state.pct_overrides or self.agent_autocompact_pct(key) is not None

    def crew_compacts_harness_managed(self, key: str, provider: LLMProvider) -> bool:
        """Whether Crew compacts a harness-managed backend itself at *key*'s threshold.

        A harness-managed backend (KAS) summarizes on its own, and at the global
        threshold Crew leaves it to do so. An explicit threshold is a request for
        an earlier compaction than the harness would choose, so when the backend
        also serves ``/compact`` and its engine advertised the verb that carries
        it (``harness_compact_verb_advertised``), Crew sends it at that threshold
        through the ordinary in-place path. A backend that cannot be handed
        ``/compact`` has no such path and stays declined. So does an engine that
        did not advertise the verb: the session handle would fail every such
        ``/compact`` at once, and each failure would repeat an "Auto-compact
        failed" notice after every cooldown. Only a literal ``True`` counts, so a
        mocked provider's attribute never reads as advertised.
        """
        return (
            _harness_managed_backend(provider) is not None
            and _compact_unsupported_backend(provider) is None
            and self.autocompact_pct_is_explicit(key)
            and getattr(provider, "harness_compact_verb_advertised", False) is True
        )

    def _compaction_gate_decision(self, key: str, provider: LLMProvider, pct: float) -> str | None:
        """Return the first compaction gate decline, in lifecycle order.

        Pending-verdict settlement is a side effect and therefore precedes
        every declining gate.  A deferred reading may arm damping, but its
        ambiguity must never trigger the destructive critical reset.

        ``compact_unsupported`` is the LAST permanent gate, BELOW the threshold
        check: a backend that cannot serve ``/compact`` still reports its context
        meter, which a decline above the threshold would drop from
        ``check_context_usage``. It declines before ``_compact_session`` is
        scheduled, so no ``compacting`` entry, task or ``session.semaphore``
        acquisition is spent on a compaction that could only end in the 300s strand.
        """
        baseline = self.state.pending_verdict.get(key)
        if baseline is not None and not self._deps.context_pct_is_unknown(provider):
            del self.state.pending_verdict[key]
            # Append-only the session's log (flag-gated, fail-soft); the other half of
            # the emit in ``_settle_compact_cooldown``, for a compaction whose verdict
            # was deferred. ``pct`` is the first CONFIRMED reading after it, so it can
            # exceed ``baseline`` (a later turn's growth) and ``freed_pct`` goes
            # negative; that still records that the compaction happened.
            # Imported here, not at module scope: this module is on the gateway boot
            # path, where a flag-gated subsystem's import must be gated too.
            from kiro_crew.crew_log import emit as crew_log_emit

            crew_log_emit.on_compaction_applied(
                crew_log_emit.session_id_of(provider),
                pct_before=baseline,
                pct_after=pct,
            )
            # Ignore the escalation result here: a deferred reading includes a
            # later turn's growth and is only safe for cooldown damping.
            self._owner._judge_compact_effect(key, baseline, pct)

        if timeout_backoff_declines(self.state.timeout_backoff, key, provider, pct) is None:
            # Run out, outgrown, or armed on a predecessor: it holds nothing now.
            self.state.timeout_backoff.pop(key, None)
        return self._gate_rung(key, provider, pct, log=True)

    def _gate_rung(
        self,
        key: str,
        provider: LLMProvider,
        pct: float,
        *,
        log: bool,
        skip_threshold: bool = False,
    ) -> str | None:
        """The gate's declining rungs, in lifecycle order, with no state change.

        The ONE ladder every question reads: :meth:`_compaction_gate_decision`
        (which settles a pending verdict first, then asks here with ``log=True``),
        :meth:`compaction_due_after_turn` (which asks mid-turn with
        ``log=False``, so a reading taken inside a turn writes no line the real
        check writes again at turn end) and :meth:`reaches_method_ladder` (which
        reads only the permanent rungs).

        *skip_threshold* drops only the ``below_threshold`` rung, for the idle
        trigger (``session_idle_compaction``), whose own minimum context replaces
        it, and for :meth:`reaches_method_ladder`, which asks before any reading.
        Every other rung answers the same.
        """
        if self._deps.is_cc_managed(provider):
            return "cc_managed"
        if not skip_threshold and pct < self.effective_autocompact_pct(key):
            return "below_threshold"
        harness_managed = _harness_managed_backend(provider)
        if harness_managed is not None and background_compaction_scope.applies(
            key, provider, self.effective_autocompact_pct(key)
        ):
            # Background compaction covers this chat: its summary is
            # written in the background and the chat switches between two turns
            # (``dashboard/chat_turn/background_compaction.py``), so neither the
            # threshold nor the idle trigger compacts it here.
            if log:
                self._deps.logger.info(
                    "Session %s context at %.0f%% -- background compaction covers it; "
                    "skipping Crew's threshold compaction",
                    key,
                    pct,
                )
            return "background_compaction"
        if harness_managed is not None and self.crew_compacts_harness_managed(key, provider):
            # An explicit threshold on a harness-managed backend that serves
            # ``/compact``: Crew compacts it here, so this is not a decline and
            # the reading goes on to ``unconfirmed`` / ``in_progress`` /
            # ``cooldown`` like any member backend's. While that compaction runs
            # the session is in ``compacting``, so a reading taken meanwhile,
            # including one after a summarization the harness ran itself, is
            # answered ``in_progress`` and cannot start a second compaction.
            harness_managed = None
        unsupported = _compact_unsupported_backend(provider) or harness_managed
        if unsupported is not None and _compaction_unmanaged_backend(provider) is None:
            # Decline, not recycle, ONLY for a harness that compacts itself. A
            # member of ``ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`` (KAS) summarizes
            # on its own and its ``summarization_completed`` frame calls
            # ``reset_after_compaction()`` (``acp/session_handle_kas.py``), as
            # ``cc_managed`` does for Claude Code; recycling it would destroy a
            # conversation about to shrink on its own.
            #
            # A harness with neither ``/compact`` nor that claim falls through, past
            # ``unconfirmed`` / ``in_progress`` / ``cooldown``, and
            # ``_compact_session`` recycles it: an unconfirmed reading or a second
            # concurrent trigger must not spend a recycle.
            #
            # Logged here at INFO like the sibling rungs; for a declined backend this
            # line replaces the per-turn meter line in ``check_context_usage``.
            if not log:
                pass
            elif _compaction_harness_managed(provider):
                self._deps.logger.info(
                    "Session %s context at %.0f%% -- %s manages compaction itself; "
                    "skipping Crew's /compact dispatch",
                    key,
                    pct,
                    unsupported,
                )
            else:
                # Neither compaction set claims this backend, so nothing here is
                # KNOWN to bound its context. Declining is still the right
                # ACTION -- the alternative ends a conversation, and no harness
                # earns that by never having been classified -- but it is not a
                # standing correct condition the way the branch above is. So it
                # is a WARNING naming the decision that is missing, rather than
                # an INFO sitting beside the rungs that are settled, where the
                # one reading an operator can act on would be invisible.
                self._deps.logger.warning(
                    "Session %s context at %.0f%% -- %s claims neither "
                    "harness-managed compaction nor a context recycle, so nothing "
                    "Crew can see bounds its context; declining rather than "
                    "recycling, and the backend needs a membership in one of the two",
                    key,
                    pct,
                    unsupported,
                )
            return "compact_unsupported"
        if self._deps.context_pct_is_unknown(provider):
            if log:
                self._deps.logger.info(
                    "Session %s context %.0f%% is unconfirmed for this session — "
                    "skipping compaction until telemetry reports",
                    key,
                    pct,
                )
            return "unconfirmed"
        if key in self.state.compacting:
            if log:
                self._deps.logger.info("Session %s compaction already in progress", key)
            return "in_progress"
        cooldown_until = self.state.cooldown_until.get(key, 0.0)
        if cooldown_until > time.monotonic():
            if log:
                self._deps.logger.info(
                    "Session %s compaction skipped — cooldown active for %.0fs more",
                    key,
                    cooldown_until - time.monotonic(),
                )
            return "cooldown"
        backoff_left = timeout_backoff_declines(self.state.timeout_backoff, key, provider, pct)
        if backoff_left is not None:
            if log:
                self._deps.logger.info(
                    "Session %s compaction skipped — the last /compact ran out of time; "
                    "waiting %.0fs more or for the context to grow",
                    key,
                    backoff_left,
                )
            return "cooldown"
        return None

    def compaction_due_after_turn(self, key: str, provider: LLMProvider) -> bool:
        """Whether the end-of-turn check would compact *key* if the turn ended now.

        For a caller still INSIDE the turn (the dashboard's "will compact after
        this turn" notice). It reads the gate's own ladder (:meth:`_gate_rung`) and
        changes nothing, so asking mid-turn cannot change what the real check
        decides at turn end. Two answers are False although the ladder passes:

        * a pending verdict is waiting. The gate settles it first, and that
          settlement can arm a cooldown that declines this very compaction, so
          nothing is promised until it has settled;
        * the backend takes the recycle arm (it cannot be handed ``/compact`` and
          nothing else bounds it). That restarts the session instead of
          compacting it, so "will compact" would be false.
        """
        key = self._owner._fold_key(key)
        if key in self.state.pending_verdict:
            return False
        if self._gate_rung(key, provider, provider.context_usage_pct(), log=False) is not None:
            return False
        return _compact_unsupported_backend(provider) is None and (
            _harness_managed_backend(provider) is None
            or self.crew_compacts_harness_managed(key, provider)
        )

    def reaches_method_ladder(self, key: str, provider: LLMProvider) -> bool:
        """Whether a threshold compaction of *key* would reach :meth:`_run_method_ladder`.

        For a caller that must know before a compaction whether
        ``session.compaction_method`` decides it (a dashboard turn reports a
        rotation only for a session that can rotate). It reads the gate's own
        ladder (:meth:`_gate_rung`) and changes nothing. False when a rung
        declines the session, not one reading: ``cc_managed``;
        ``background_compaction``, which declines a KAS chat background compaction covers;
        or ``compact_unsupported``, which declines for example a harness-managed
        backend (KAS) at the global threshold, because the harness summarizes on
        its own. False too when :meth:`_compact_session` takes its Claude arm,
        which compacts in place.
        A rung that declines one reading (``unconfirmed``, ``in_progress``,
        ``cooldown``) delays the compaction and leaves its path as it is, so it
        answers True.
        """
        key = self._owner._fold_key(key)
        decline = self._gate_rung(key, provider, 0.0, log=False, skip_threshold=True)
        if decline in ("cc_managed", "background_compaction", "compact_unsupported"):
            return False
        return not capabilities_of(provider).keeps_session_across_compaction

    def _trigger_compaction(
        self, key: str, reason: str, pct: float, provider: LLMProvider
    ) -> str | None:
        """Commit and schedule a background compact when all gates allow."""
        owner = self._owner
        decline = owner._compaction_gate_decision(key, provider, pct)
        if decline is not None:
            return decline
        self._deps.logger.warning("Session %s compacting — %s", key, reason)
        # Keep check-and-add synchronous so the awaited trigger cannot commit
        # a second attempt in the same event-loop turn.
        self._set_compacting(key, True)
        task = asyncio.create_task(owner._compact_session(key, pct))
        self.state.compaction_tasks[key] = task
        owner._background_tasks.add(task)
        task.add_done_callback(owner._background_tasks.discard)
        return None

    def _shadow_score_compaction(self, key: str) -> None:
        """Start the ``compaction.keep`` shadow measurement. Never raises, never waits.

        Started before the first branch when no rotation can run, or at the native
        arm after a configured rotation steps aside. Both AUTOMATIC entry points
        reach :meth:`_compact_session` (``check_context_usage`` ->
        ``_trigger_compaction``, and ``compact_if_needed``), and the boundary is
        captured before the chosen native arm changes the transcript. A MANUAL
        ``/compact`` runs as an ordinary turn via
        ``provider.stream_command("/compact")`` and never gets here.

        The transcript boundary is captured HERE, not in the task, because the task
        runs beside the compaction (see ``before`` below). The task is never
        awaited, so it cannot delay, fail or change the compaction.

        Imported inside and guarded as a whole: the decisions package is off until
        the owner consents and this module is on the gateway boot path, so a broken
        point file cannot cost a session its compaction.
        """
        try:
            from kiro_crew.decisions.points.compaction_keep import (
                begin_attempt,
                score_compaction,
            )

            # Minted SYNCHRONOUSLY, before the task exists: the token orders two
            # compactions on one key by the loop turn that started them rather than
            # by which scoring finished first, and it retires whatever the previous
            # attempt left pending. Without it, a scoring that straggled past its own
            # compaction's notice would have its record popped by the NEXT compaction
            # and shown as that one's measurement.
            attempt = begin_attempt(key)
            # The transcript BOUNDARY, read synchronously so it precedes anything the
            # compaction appends. The scoring task reads the transcript itself, and by
            # the time it does, ``provider.compact()`` may already have added rows -- the
            # summary it produced, a recycle notice -- which would then be scored as if
            # they had been there before the compaction they describe. A clock read is
            # free; snapshotting the ROWS here would be a megabyte file read on the event
            # loop, which is the one thing this hook may not do.
            before = datetime.now(timezone.utc).isoformat()
            task = asyncio.create_task(score_compaction(key, attempt, before=before))
            # Tracked on the owner's set, the same place ``_trigger_compaction`` parks
            # its own background task: an untracked task can be garbage-collected
            # mid-await, which turns a shadow measurement into a warning nobody can
            # act on.
            self._owner._background_tasks.add(task)
            task.add_done_callback(self._owner._background_tasks.discard)
        except Exception:
            self._deps.logger.debug(
                "Session %s compaction left unmeasured by the decision seam", key, exc_info=True
            )

    async def _compact_session(self, key: str, pct: float) -> str:
        """Run the backend-specific compaction: Claude in place, everything else through the configured method.

        The trigger is the one recorded in ``compaction_triggers`` before this
        call. An idle compaction takes only the non-destructive branch of each
        arm: it never waits for a held turn permit, never rotates or recycles,
        and never answers a reported failure or a still-critical reading with a
        restart or a reset. A ``/compact`` that reports no status is settled by
        ``_settle_idle_unconfirmed``, which keeps the session.
        """
        owner = self._owner
        idle = self._is_idle_trigger(key)
        rotation_first = (
            not idle and owner._cfg.session.compaction_method != COMPACTION_METHOD_NATIVE
        )
        # With no rotation possible the measurement starts before the first branch;
        # a configured rotation defers it to the native arm the call reaches, and a
        # rotation that runs never starts it.
        if not rotation_first:
            self._shadow_score_compaction(key)
        try:
            session = owner._sessions.get(key)
            if idle and (session is None or session.semaphore.locked()):
                # ``compact_if_idle`` checked both in the step it committed; a
                # change since then is activity, and the idle trigger yields to it.
                return "absent" if session is None else "busy"
            if session and capabilities_of(session.provider).keeps_session_across_compaction:
                if rotation_first:
                    self._shadow_score_compaction(key)
                # The harness keeps the same native session across its compact
                # boundary, so the durable mapping remains untouched.
                claude_session = session

                # Read once before the wait, so a timeout spent parked behind a
                # live turn compares against the session's real count and is a
                # failure, not a cancel; refreshed once the semaphore is held,
                # so a Stop that ended THAT turn is not this compaction's cancel.
                stop_gen = self._stop_generation(key)
                dispatched = False

                async def _run_compact() -> None:
                    nonlocal stop_gen, dispatched
                    # Manual acquire/release, not ``async with``: a hard Stop
                    # that lands on this compaction pops the session and hands
                    # the permit to a woken claimant, and a context manager
                    # would release it a second time under that claimant. Same
                    # ownership record as ``_compact_in_place``'s ``finally``:
                    # this task names itself the holder, ``reset`` orphans it.
                    await claude_session.semaphore.acquire()
                    claude_session.turn_owner = asyncio.current_task()
                    try:
                        stop_gen = self._stop_generation(key)
                        dispatched = True
                        await claude_session.provider.compact()
                        # ``compact()`` returns normally on "Compacting failed" (or a
                        # refusal) and keeps the verdict for ``wait_for_compaction``,
                        # whose queue wait can block when no status came.
                        take = getattr(claude_session.provider, "take_compaction_verdict", None)
                        verdict = take() if callable(take) else None
                        if isinstance(verdict, dict) and verdict.get("type") == "failed":
                            reason = verdict.get("summary") or "no reason given"
                            raise RuntimeError(f"/compact reported failed: {reason}")
                    finally:
                        if not owner.absorb_orphaned_release(key):
                            claude_session.semaphore.release()
                            claude_session.turn_owner = None

                timeout = self._deps.compact_wait_timeout_secs()
                try:
                    # One budget covers both waiting for a live turn and the
                    # compact call itself.
                    await asyncio.wait_for(_run_compact(), timeout=timeout)
                except (Exception, asyncio.TimeoutError) as exc:
                    if self._stop_generation(key) > stop_gen:
                        return await self._settle_cancelled(key, pct)
                    if owner._sessions.get(key) is not claude_session:
                        # The key holds another session than the one this compaction
                        # started on, or none (closed, or replaced by a reset or an agent
                        # switch), during its /compact or while it waited for the
                        # turn's permit. The error belongs to a session the key
                        # does not run, so nothing is reported, counted, cooled
                        # down or marked for the key's next session. Unlike
                        # ``_compact_in_place``, which still restarts a replaced
                        # session, this arm never recycles, so a replaced session
                        # needs nothing from it either.
                        self._deps.logger.debug(
                            "Session %s left during claude /compact — nothing to report", key
                        )
                        return "absent"
                    if isinstance(exc, asyncio.TimeoutError):
                        self._deps.logger.error(
                            "Compact timed out after %.0fs for %s", timeout, key
                        )
                        if dispatched:
                            # Its /compact may be on the wire and still finish,
                            # and the next turn's pre-turn drain drops the late
                            # frames only after that turn's prompt was built.
                            claude_session.needs_context_reinjection = True
                            await self._persist_reinjection_mark(key)
                            # The write yields: a Stop that lands during it ends
                            # this compaction as the guard above does.
                            if self._stop_generation(key) > stop_gen:
                                return await self._settle_cancelled(key, pct)
                    else:
                        self._deps.logger.exception("Compact failed for %s", key)
                    self.state.cooldown_until[key] = (
                        time.monotonic() + self._deps.compact_failure_cooldown_secs
                    )
                    await owner._fire_compact_callback(key, pct, success=False)
                    return "failed"

                # The guarded reset must happen before the callback, whose
                # arbitrary surface I/O could otherwise let a queued turn
                # complete and then be erased by this verdict.
                did_reset = False
                escalate = owner._settle_compact_cooldown(key, claude_session.provider, pct)
                if escalate and not idle:
                    did_reset = await owner._reset_still_critical(
                        key,
                        pct,
                        claude_session.provider.context_usage_pct(),
                        expect=claude_session,
                    )
                self._deps.logger.info("Compacted session %s (context overflow)", key)
                await owner._fire_compact_callback(
                    key, pct, success=True, outcome=COMPACT_OUTCOME_RESET if did_reset else None
                )
                return "reset" if did_reset else "ok"

            if session is None:
                return "absent"
            if idle and _compaction_unmanaged_backend(session.provider) is not None:
                return "unmanaged"
            outcome = await self._run_method_ladder(
                key, session, pct, idle=idle, score_native_fallback=rotation_first
            )
            if (
                outcome == "busy"
                and not idle
                and not stale_compaction.provider_has_unresolved_compaction_status(session.provider)
            ):
                # A held turn is a deferral, not a failure: no recycle,
                # cooldown, or failure callback is allowed here.
                self._deps.logger.warning(
                    "Session %s compaction deferred — turn still active after %.0fs",
                    key,
                    self._deps.compact_wait_timeout_secs(),
                )
            return outcome
        except Exception:
            self._deps.logger.exception("Session compaction/recycle failed for %s", key)
            return "failed"
        finally:
            self._set_compacting(key, False)

    # The method ladder lives with the rotation it asks first
    # (``session_compaction_rotation.run_method_ladder``).
    _run_method_ladder = _rotation.run_method_ladder

    async def _rotate(self, method: str, key: str, session: Any, pct: float) -> str:
        """Run the rotation method (``session_compaction_rotation.rotate``)."""
        return await _rotation.rotate(self, method, key, session, pct)

    async def _recycle_held(
        self, key: str, session: Any, pct: float, *, uncompactable: bool = False
    ) -> None:
        """Recycle an exact session while its turn semaphore remains held.

        The caller owns the semaphore.  Pop-by-identity keeps a racing fresh
        registration alive, while clearing only the resume SID preserves the
        channel/linkage data attached to the mapping.

        ``uncompactable`` says WHY, and only the caller knows: this method is reached
        both from a compaction that FAILED on a backend that can compact, and from a
        backend that cannot compact at all.  The two look identical from here, and a
        surface that received one label for both told a kiro-cli user their backend
        has no compaction.  Threaded to the callback rather than inferred.
        """
        owner = self._owner
        owner._recycling[key] = session
        if uncompactable:
            self.state.uncompactable_recycles.add(key)
        try:
            async with owner._lock:
                popped = None
                if owner._sessions.get(key) is session:
                    popped = owner._sessions.pop(key, None)
                    owner._advance_session_generation(key)
                    # Same tick as the pop. Only this branch records: on the
                    # other one the registry already holds a SUCCESSOR under
                    # this key, whose start must stay its own.
                    await record_session_ended(key, end_reason=END_REASON_RECYCLED)

            await asyncio.to_thread(self._deps.unlink_session_queue, session)
            if owner._sessions.get(key) is not None:
                # A successor already holds this key -- the "entry already
                # replaced" arm, or one that registered under the recycling
                # marker during the unlink above -- and it runs in the same
                # derived work directory. This provider's shutdown must leave
                # that directory to the successor (session_work_dir).
                session.provider.disown_work_dir()
            if popped is None:
                await session.provider.shutdown()
                self._deps.logger.info(
                    "Recycled session %s (context overflow; entry already replaced)", key
                )
            else:
                owner._session_map.clear_sid(key)
                await popped.provider.shutdown()
                self._deps.logger.info("Recycled session %s (context overflow; sid cleared)", key)
            await owner._fire_compact_callback(key, pct, success=True)
        finally:
            if owner._recycling.get(key) is session:
                owner._recycling.pop(key, None)
                # Paired with the ``add`` above, under the same identity guard as
                # the pop: the marker's life is exactly this recycle.  The
                # callback consumes it on the way out, so this discard only ever
                # matters when a teardown step raised BEFORE the callback ran --
                # and without it the stale marker would label the next recycle on
                # this key an uncompactable backend, which on a kiro-cli session
                # claims a missing capability the harness has.
                self.state.uncompactable_recycles.discard(key)

    @staticmethod
    def _live_cotenants(lifecycle: Any, key: str) -> list[str]:
        """Ids of *key*'s runs that are live on a process they share with it.

        The same selection a hard Stop's reset stops (``_select_shared_children``),
        so the two cannot disagree about which runs share the process.
        """
        return [info.id for info in lifecycle._select_shared_children(key)]

    async def _await_cotenants(
        self,
        key: str,
        pct: float,
        *,
        stopped: Callable[[], bool] | None = None,
        method: str = COMPACTION_METHOD_NATIVE,
    ) -> bool:
        """Hold a context restart while sub-agents share the process.

        A failed or unavailable compaction is a pause, not an end. The parent's
        process also hosts its session-sharing sub-agents, so shutting it down ends
        them with no report.
        The restart polls (the manager's per-key completion event is shared, so another
        waiter may release it) for at most ``cotenant_wait_secs``. Past that it stops
        those runs through the shared stop step, which returns once their reaps have
        started; each "stopped" report lands in the conversation after the restart.

        *stopped* is polled on every tick: a user Stop that lands during the wait has
        already reset the parent, and this task's restart is then stale -- cancelling
        the live sub-agents and recycling again would end work the Stop did not ask
        to end. Returns False when the wait ended for that reason, True otherwise.

        *method* names what restarts the session: ``native`` for the restart after a
        failed or impossible compaction, or the rotation method for a planned
        rotation, so the waiting notice and the stopped sub-agents' reason do not
        call a rotation a failure.
        """
        lifecycle = self._owner._lifecycle_boundary()
        # The ``SubagentManager`` registered as the parent-end teardown handler.
        runs = lifecycle._child_teardown
        if runs is None or not self._live_cotenants(lifecycle, key):
            return True
        self._deps.logger.warning("Session %s restart held: sub-agents share its process", key)
        callback = self.state.on_compacted
        if callback is not None:
            try:
                await callback(
                    key,
                    pct,
                    success=False,
                    outcome=COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS,
                    method=method,
                )
            except Exception:
                self._deps.logger.exception("Compact callback failed for %s", key)
        stop_origin = (
            "stopped at a context restart"
            if method == COMPACTION_METHOD_NATIVE
            else f"stopped when an auto-compaction rotated the session ({method})"
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._deps.cotenant_wait_secs
        while self._live_cotenants(lifecycle, key):
            if stopped is not None and stopped():
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                await lifecycle._stop_shared_children(
                    key,
                    lifecycle._select_shared_children(key),
                    origin=stop_origin,
                )
                return True
            await asyncio.sleep(min(remaining, self._deps.cotenant_poll_secs))
        return not (stopped is not None and stopped())

    async def _restart_held(
        self,
        key: str,
        session: Any,
        pct: float,
        *,
        uncompactable: bool = False,
        successor_out: list[Any] | None = None,
    ) -> str:
        """Start the successor first and hand it the held session's queue, then recycle.

        The queued messages land in its real queue, behind its lease until their drain
        is scheduled. If it cannot start, the old session keeps its queue and key.
        Taken even with an empty queue: a message can still queue during the teardown.
        Both restarts come here: a failed compaction and a backend that has none
        (*uncompactable*, threaded to ``_recycle_held`` for the outcome label).
        *successor_out*, when given, receives the successor this call started.
        """
        owner = self._owner
        if owner._sessions.get(key) is not session:
            # Superseded by another teardown: its queue was discarded there.
            await owner._recycle_held(key, session, pct, uncompactable=uncompactable)
            return "recycled"
        owner._recycling[key] = session  # get_or_create builds past a recycling entry
        dropped_sid = owner._session_map.mapped_sid(key)
        owner._session_map.clear_sid(key)  # the overflowed conversation must not resume
        # Before the successor's start record replaces this session's own.
        await record_session_ended(key, end_reason=END_REASON_RECYCLED)
        started = False
        try:
            await owner.get_or_create(
                key,
                **allocation_identity(owner, key, session),
                # The same run goes on in this successor, so it is started as that run's.
                # Any other successor serves the key's next user.
                **({"subagent_run": session.subagent_run} if session.subagent_run else {}),
                speculative=True,
            )
            started = True
        except Exception:
            self._deps.logger.exception("Session %s successor did not start; kept", key)
            self.state.cooldown_until[key] = (
                time.monotonic() + self._deps.compact_failure_cooldown_secs
            )
            # On a backend that cannot compact the notice must not offer ``/compact``.
            await owner._fire_compact_callback(
                key,
                pct,
                success=False,
                outcome=COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE if uncompactable else None,
            )
            # Nothing else drains the kept queue. A woken drain's turn waits for the
            # old lease, which the caller releases.
            self._wake_drains(key)
            return "failed"
        finally:
            if not started:  # failed or cancelled: the old session keeps the key
                if owner._recycling.get(key) is session:
                    owner._recycling.pop(key, None)
                self._keep_resume_sid(key, session, dropped_sid)
                if owner._sessions.get(key) is session:
                    # It lives on, so it keeps the opener its first start recorded.
                    await record_session_started(
                        key, session.provider, trigger=started_trigger_of(key)
                    )
        try:
            successor = owner._sessions.get(key)
            if successor_out is not None and successor is not session:
                successor_out.append(successor)
            live = [e for e in session.queue if e[0] not in session.cancelled]
            if successor is not None and successor is not session:
                for entry in live:
                    session.queue.remove(entry)
                successor.queue.extendleft(reversed(live))
            # The successor holds the key now, so this records no end of its own.
            await owner._recycle_held(key, session, pct, uncompactable=uncompactable)
        finally:
            # Even when the teardown raises, the handed-off queue needs its drain.
            self._wake_drains(key)
            owner.release(key)
        return "recycled"

    def _keep_resume_sid(self, key: str, session: Any, sid: str) -> None:
        """Point *key* back at *session*'s conversation if it still holds the key."""
        if self._owner._sessions.get(key) is not session:
            return  # a racing successor owns the key's resume pointer now
        if session.retire_on_identity_change:
            return  # a retiring session must not re-point the key at itself
        if sid:
            self._owner._session_map.set(
                key,
                sid,
                kas_memory=getattr(session.provider, "kas_memory_mode", ""),
            )

    def _wake_drains(self, key: str) -> None:
        """Wake each channel with a message queued on *key*, read after the release.

        Call it with no await before the lease is released.
        """

        async def _wake() -> None:
            live = self._owner._sessions.get(key)
            channels = [entry_channel(e[2]) for e in getattr(live, "queue", ())]
            if any(channels):
                await wake_other_drains(waker="", session_key=key, channels=channels)

        task = asyncio.ensure_future(_wake())
        self._owner._background_tasks.add(task)
        task.add_done_callback(self._owner._background_tasks.discard)

    async def _recycle_unmanaged(self, key: str, session: Any, pct: float) -> str:
        """Recycle a session no compaction path can reach, turn-exclusive.

        Only members of ``ACP_BACKENDS_CONTEXT_RECYCLE`` reach here (a backend in
        none of the compaction sets is declined at the gate). Their context grows
        until the harness window ends the conversation, so this takes the outcome
        ``_compact_in_place`` reaches on failure without first spending its timeout.

        Turn exclusion is acquired as in ``_compact_in_place``: the restart shuts the
        provider down under any queued turn. A held turn answers ``busy``, a deferral
        with no cooldown and no failure callback. The restart is ``_restart_held``'s,
        so the messages queued behind this session go to its successor.
        """
        timeout = self._deps.compact_wait_timeout_secs()
        try:
            await asyncio.wait_for(session.semaphore.acquire(), timeout=timeout)
        except asyncio.TimeoutError:
            return "busy"
        # The same three guards as ``_compact_in_place``, for the same Stop. Read
        # AFTER the permit is held: a Stop that ended the turn this waited behind
        # is not this recycle's cancel.
        stop_gen = self._stop_generation(key)
        # Named where ``reset`` looks (``_orphan_turn_holder``), so a hard Stop
        # during the wait below records this task as the holder of the permit it
        # hands to a woken claimant.
        session.turn_owner = asyncio.current_task()
        try:
            # The restart ends this process and every sub-agent that shares it.
            if not await self._await_cotenants(
                key, pct, stopped=lambda: self._stop_generation(key) > stop_gen
            ):
                # A Stop landed during the wait. A force Stop has already reset the
                # parent and respawned its successor, so this restart is stale, and
                # the sub-agents it would stop are the user's live work.
                return await self._settle_cancelled(key, pct)
            return await self._restart_held(key, session, pct, uncompactable=True)
        finally:
            # Release ONLY a permit this task still owns. A hard Stop during the
            # wait popped the session and handed its permit to a woken claimant;
            # a second release here would raise in that claimant's own release.
            # The Stop's record says so, or, once the successor claim in
            # ``_restart_held`` has adopted that record, the ``turn_owner`` it cleared.
            if (
                not self._owner.absorb_orphaned_release(key)
                and session.turn_owner is asyncio.current_task()
            ):
                session.semaphore.release()
                session.turn_owner = None

    async def _compact_in_place(self, key: str, session: Any, pct: float) -> str:
        """Run native ``/compact`` while excluding turns on this session.

        Failure recycling intentionally happens before releasing the
        semaphore.  A release/reacquire gap lets a queued turn enter a client
        that is still compacting, consume the late completion event, and hang
        without an end-turn boundary.
        """
        if stale_compaction.provider_has_unresolved_compaction_status(session.provider):
            log = (
                self._deps.logger.warning
                if not self._is_idle_trigger(key)
                and stale_compaction.take_provider_unresolved_warning(session.provider)
                else self._deps.logger.info
            )
            log(
                "Session %s compaction deferred because an earlier compaction status is unresolved",
                key,
            )
            return "busy"
        # One effective budget per compaction: this single snapshot feeds the
        # permit wait below, the outer ``_run`` backstop, and the inner status
        # wait, so a live ``session.compact_wait_secs`` change mid-compaction
        # cannot split one compaction across two deadlines.
        timeout = self._deps.compact_wait_timeout_secs()
        # The compaction itself may run longer than the permit wait: on KAS it gets
        # the engine's own limit plus its session load, so a summary the engine
        # finishes is not cut first and counted as a failure.
        run_budget = compact_run_budget_secs(session.provider, timeout)
        idle = self._is_idle_trigger(key)
        if idle and session.semaphore.locked():
            # An idle compaction never parks ahead of a turn that took the permit.
            return "busy"
        try:
            await asyncio.wait_for(session.semaphore.acquire(), timeout=timeout)
        except asyncio.TimeoutError:
            return "busy"

        started = time.monotonic()
        result_wait_used: float | None = None
        # The terminal status the harness reported, if any; ``None`` on a timeout.
        reported: str | None = None
        own = _kept.OwnCompactTurn(session.provider, self._deps.logger, key)
        # Read AFTER the semaphore is held: a Stop that landed while this waited
        # for the turn ended THAT turn, not this compaction.
        stop_gen = self._stop_generation(key)
        # This task holds the permit now, and says so where ``reset`` looks
        # (``_orphan_turn_holder``): a hard Stop that pops the session records
        # this task as the holder whose permit it handed on, and the ``finally``
        # reads that record back rather than inferring it.
        session.turn_owner = asyncio.current_task()
        try:

            async def _run_compaction() -> None:
                nonlocal result_wait_used, reported
                # Keep this lazy: importing the ACP package eagerly recreates
                # the providers/session cycle avoided by this module boundary.
                from kiro_crew.acp.types import EVENT_COMPACTION_STATUS

                status: str | None = None
                stop_reason = ""
                async for event in own.stream():
                    stop_reason = getattr(event, "stop_reason", "") or stop_reason
                    if event.kind == EVENT_COMPACTION_STATUS and event.text in (
                        "completed",
                        "failed",
                    ):
                        status = event.text
                        # Kept as soon as the harness says it: the stream can
                        # still time out before it ends, and an idle settle must
                        # not then drain for a status it already consumed.
                        reported = status
                if own.refused:
                    return
                if own.cancelled and status is None:
                    status = own.status_after_cancel(stop_reason)
                if status is None:
                    # No special case for an inline harness HERE. This loop
                    # drives the harness through ``stream_command`` rather than
                    # ``provider.compact()``, and the wait below is the method
                    # that answers immediately for a member of
                    # ``ACP_BACKENDS_INLINE_COMPACTION`` -- so both routes to a
                    # compaction settle in ONE place. Teaching this one call
                    # site instead would have left the same strand at every
                    # other site that awaits a compaction.
                    result_wait_used = self._deps.compact_result_wait_secs(
                        time.monotonic() - started, run_budget
                    )
                    result = await session.provider.wait_for_compaction(timeout=result_wait_used)
                    status = result.get("type") if isinstance(result, dict) else None
                if status in ("completed", "failed"):
                    reported = status
                if status != "completed":
                    raise RuntimeError(f"compaction reported {status or 'no result'}")

            # The inner status wait spends the full remainder; margin keeps its
            # graceful no-result diagnostic ahead of the outer backstop.
            run_timeout = run_budget + self._deps.compact_result_wait_margin_secs
            if own.keeps_session:
                await own.run(_run_compaction, run_timeout)
            else:
                await asyncio.wait_for(_run_compaction(), timeout=run_timeout)
        except (Exception, asyncio.TimeoutError):
            if self._stop_generation(key) > stop_gen:
                # A user Stop ended the ``/compact`` turn. That is not the harness
                # failing to compact, and the recycle below must not answer it: a
                # user who presses Stop on what looks like a stalled turn would
                # lose the session's memory to a restart the notice then blames
                # on compaction.
                if idle and reported is None:
                    self._record_idle_unresolved_status(session)
                return await self._settle_cancelled(key, pct)
            if self._owner._sessions.get(key) is None:
                # The session was closed while ``/compact`` ran, and the close
                # took its process down with it: the error here is the harness
                # dying under the teardown, not compaction failing. The teardown
                # that unregistered it owns its shutdown, so there is no failure
                # to report or count, and nothing left to recycle. A recycle
                # would shut the same process down a second time. A key that now
                # holds a DIFFERENT session is not this case: that replacement did
                # not reap the held one, so ``_restart_held`` still must.
                self._deps.logger.debug(
                    "Session %s left during in-place /compact after %.0fs — nothing to recycle",
                    key,
                    time.monotonic() - started,
                )
                return "absent"
            if not idle:
                if reported is None:
                    # No status: the harness can still finish this /compact, and the
                    # next turn's pre-turn drain drops the late frames only after
                    # that turn's prompt was built. Both arms below can keep this
                    # session; a restart that replaces it discards the flag with it,
                    # and its fresh claim drops the persisted copy.
                    session.needs_context_reinjection = True
                    await self._persist_reinjection_mark(key)
                    # The write yields: a Stop that lands during it ends this compaction
                    # as the guard above does, before either arm below acts on it.
                    if self._stop_generation(key) > stop_gen:
                        return await self._settle_cancelled(key, pct)
                harness_managed = _harness_managed_backend(session.provider) is not None
                if (harness_managed or own.keeps_after_failure()) and self._owner._sessions.get(
                    key
                ) is session:
                    # Only while the held session is still registered; a replacement
                    # leaves this process to ``_restart_held`` below, which reaps it.
                    # Crew sends a harness-managed backend ``/compact`` only for an
                    # explicit threshold. Read the capability, not that threshold: a
                    # slider reset meanwhile must not turn this failure into a recycle.
                    # The harness summarizes on its own (KAS refuses the verb while
                    # doing so), so a failed compaction gets the failure cooldown and a
                    # failed verdict, not a recycle that would end the conversation.
                    # An engine without the verb is declined at the gate
                    # (``crew_compacts_harness_managed``) and does not get here.
                    # The same answer for a backend that keeps its session
                    # (``session_compaction_kept_session``).
                    elapsed = time.monotonic() - started
                    timed_out = failed_by_timeout(session.provider, elapsed)
                    self._deps.logger.warning(
                        "Session %s in-place /compact failed after %.0fs on a backend that "
                        "%s — %s, no recycle",
                        key,
                        elapsed,
                        _kept.KEPT_BECAUSE[harness_managed],
                        "ran out of time, long backoff" if timed_out else "cooldown",
                        exc_info=True,
                    )
                    self.state.cooldown_until[key] = (
                        time.monotonic() + self._deps.compact_failure_cooldown_secs
                    )
                    if timed_out:
                        # The next turn end would send the same call on a larger
                        # context and run out the same clock.
                        arm_timeout_backoff(self.state.timeout_backoff, key, session.provider, pct)
                    await self._owner._fire_compact_callback(key, pct, success=False)
                    return "failed"
                return await self._restart_after_failure(
                    key, session, pct, started, result_wait_used, stop_gen
                )
            verdict = await self._settle_idle_unconfirmed(key, session, pct, reported, stop_gen)
            if verdict is not None:
                return verdict
            # A late ``completed`` drained under the permit: it compacted, and the
            # success arm below settles it.
        finally:
            # Release ONLY the permit this task still owns. A hard Stop during this
            # hold makes ``reset`` record this task as the orphaned holder and hand
            # the permit to a woken claimant (``_wake_turn_waiters``); releasing it
            # again would raise ``ValueError`` on that claimant's release.
            # ``locked()`` cannot tell the cases apart, so the ``reset`` record
            # decides, or, once the successor claim in ``_restart_held`` has adopted
            # it, the ``turn_owner`` the reset cleared. The recycle path writes no
            # record and leaves ``turn_owner``, so its release goes through.
            if (
                not self._owner.absorb_orphaned_release(key)
                and session.turn_owner is asyncio.current_task()
            ):
                session.semaphore.release()
                session.turn_owner = None

        if own.refused:
            return await _kept.settle_refused(self, key, session, stop_gen)
        escalate = self._owner._settle_compact_cooldown(key, session.provider, pct)
        self._deps.logger.info(
            "Compacted session %s in place (%s)",
            key,
            "idle before cache expiry" if idle else "context overflow",
        )
        did_reset = False
        if escalate and not idle and not own.keeps_still_critical(pct):
            did_reset = await self._owner._reset_still_critical(
                key, pct, session.provider.context_usage_pct(), expect=session
            )
        await self._owner._fire_compact_callback(
            key, pct, success=True, outcome=COMPACT_OUTCOME_RESET if did_reset else None
        )
        return "reset" if did_reset else "ok"

    def _settle_compact_cooldown(self, key: str, provider: LLMProvider, pct_before: float) -> bool:
        """Settle immediately when trustworthy, otherwise defer one verdict."""
        pct_after = provider.context_usage_pct()
        unknown = self._deps.context_pct_is_unknown(provider)
        if unknown or pct_after >= pct_before:
            self.state.pending_verdict[key] = pct_before
            self._deps.logger.info(
                "Session %s compaction effect not measurable yet "
                "(%.1f%% -> %.1f%%%s) — verdict deferred to the next confirmed reading",
                key,
                pct_before,
                pct_after,
                ", unconfirmed" if unknown else "",
            )
            return False
        self.state.pending_verdict.pop(key, None)
        # Append-only the session's log (flag-gated, fail-soft). This is the
        # immediately-confirmed half; a deferred verdict is recorded by
        # ``_compaction_gate_decision`` when its reading settles, so every
        # compaction reaches the crew log on exactly one of the two paths.
        # Deferred for the boot-path rule; see the note at the other call site.
        from kiro_crew.crew_log import emit as crew_log_emit

        crew_log_emit.on_compaction_applied(
            crew_log_emit.session_id_of(provider),
            pct_before=pct_before,
            pct_after=pct_after,
        )
        return self._owner._judge_compact_effect(key, pct_before, pct_after)

    def _floor_pct(self, key: str) -> float | None:
        """The recorded no-conversation floor of *key*'s live session, if known."""
        session = self._owner._sessions.get(key)
        floor = getattr(session, "floor_pct", None)
        return floor if isinstance(floor, (int, float)) else None

    def _judge_compact_effect(self, key: str, pct_before: float, pct_after: float) -> bool:
        """Arm damping for an ineffective drop and report critical context."""
        freed = pct_before - pct_after
        if freed < self._deps.compact_min_effect_pct_points:
            self.state.cooldown_until[key] = (
                time.monotonic() + self._deps.compact_failure_cooldown_secs
            )
            still_critical = pct_after >= self._deps.post_compact_reset_pct
            verdict = (
                "still critical — escalating to reset" if still_critical else "cooldown applied"
            )
            if still_critical:
                floor = self._floor_pct(key)
                if (
                    floor is not None
                    and pct_after - floor < self._deps.compact_min_effect_pct_points
                ):
                    # A reset replaces the conversation with NOTHING and keeps
                    # everything else, so the most it can free is the distance
                    # down to the floor. When that distance is under the same
                    # bar compaction just failed, the reset would destroy the
                    # conversation and land on a reading that is critical again.
                    # The message reports the two numbers it compared and
                    # nothing it did not measure: the floor is a reading, not a
                    # breakdown of what fills the window.
                    still_critical = False
                    verdict = (
                        f"still critical, but a fresh session on this key already read "
                        f"{floor:.1f}% at its first confirmed reading — a reset is "
                        f"unlikely to free {self._deps.compact_min_effect_pct_points:.1f} "
                        f"points; keeping the conversation and the cooldown"
                    )
            self._deps.logger.warning(
                "Session %s compaction ineffective — context %.1f%% -> %.1f%% "
                "(freed %.1f < %.1f points); %s",
                key,
                pct_before,
                pct_after,
                freed,
                self._deps.compact_min_effect_pct_points,
                verdict,
            )
            return still_critical
        self.state.cooldown_until.pop(key, None)
        self.state.timeout_backoff.pop(key, None)
        return False

    async def _reset_still_critical(
        self, key: str, pct_before: float, pct_after: float, *, expect: Any | None
    ) -> bool:
        """Guardedly reset the exact idle session measured as still critical."""
        owner = self._owner
        self._deps.logger.warning(
            "Session %s still at %.0f%% after compaction (was %.0f%%) — resetting",
            key,
            pct_after,
            pct_before,
        )
        try:
            did_reset = await owner.reset(
                key,
                expect_session=expect,
                skip_if_busy=True,
                clear_conversation=True,
                # ``clear_conversation`` ends the conversation: the successor
                # cold-starts with no history, so a child reporting afterwards would
                # re-open it via ``get_or_create`` seeded with a retired run's output.
                # The auto-compaction retry reset keeps the default instead.
                ends_conversation=True,
            )
        except Exception:
            self._deps.logger.exception("Session %s critical reset failed", key)
            return False
        if not did_reset:
            self._deps.logger.info(
                "Session %s critical reset skipped — %s; the next threshold "
                "crossing re-attempts after the cooldown",
                key,
                (
                    "session replaced since the verdict"
                    if expect is not None and owner._sessions.get(key) is not expect
                    else "turn in flight"
                ),
            )
        return did_reset

    async def _fire_compact_callback(
        self,
        key: str,
        pct: float,
        *,
        success: bool,
        outcome: str | None = None,
    ) -> None:
        """Mark reinjection and invoke the compact callback, swallowing errors.

        *outcome* names the verdict when the caller knows something this method
        cannot derive from the recycling marker: a user-cancelled compaction, the
        still-critical reset, and an uncompactable restart whose successor did not
        start. Left ``None`` on every other path, where the marker decides.

        The counter's ``trigger`` label is the one the in-flight compaction
        recorded, which is ``threshold`` unless it said otherwise.
        """
        trigger = self.state.compaction_triggers.get(key, COMPACT_TRIGGER_THRESHOLD)
        # Counted before the early return below, so surfaces with no callback count.
        # The counter's success is NOT the callback's: ``_recycle_held`` passes
        # success=True (the session has headroom) exactly when an in-place /compact
        # FAILED. The recycling marker, popped only after this call, separates the
        # two; ``test_a_failed_compact_that_recycles_is_not_counted_successful``
        # pins that ordering. A rotation method (``soft``) reaches this funnel
        # through the SAME recycle primitive, on purpose: for it the recycle IS the
        # compaction, so ``rotating`` (set for the whole rotation, which contains
        # the marker's span) restores the success the marker would otherwise
        # demote. It is never set for ``native``, whose series is unchanged.
        recycled = key in self._owner._recycling
        intentional = key in self.state.rotating
        emit_counter(
            CONTEXT_COMPACTIONS,
            {"success": bool(success) and (not recycled or intentional), "trigger": trigger},
        )
        # The callback gets the method's name: the notice it posts is the only
        # place the user learns that the pre-tail history was dropped rather than
        # summarized in place.
        method = self.state.rotating.get(key, COMPACTION_METHOD_NATIVE)
        # The same marker that keeps a recycle out of the success counter also tells
        # the callback WHICH outcome it is reporting. Without it a recycle arrives
        # indistinguishable from a compaction, and the dashboard announced one as the
        # other -- "Auto-compacted at N%." on a session whose history had just been
        # discarded, which is the untruth this whole change set out to remove. A
        # rotation is a recycle here too; ``method`` is what tells the surface it
        # was the intended kind.
        if outcome is not None:
            pass
        elif not recycled:
            outcome = (
                COMPACT_OUTCOME_COMPACTED_IDLE
                if trigger == COMPACT_TRIGGER_IDLE
                else COMPACT_OUTCOME_COMPACTED
            )
        elif key in self.state.uncompactable_recycles:
            # Consumed HERE, at the end of the recycle that set it: the marker's whole
            # life is one recycle, and leaving it behind would mislabel the NEXT one on
            # this key -- which on a kiro-cli session would claim a missing capability
            # the harness has.
            self.state.uncompactable_recycles.discard(key)
            outcome = COMPACT_OUTCOME_RESTARTED_UNCOMPACTABLE
        else:
            outcome = COMPACT_OUTCOME_RECYCLED
        # Recycling destroys this session, so its successor receives startup
        # context normally.  The identity guard also avoids flagging a racing
        # replacement while the old provider is being reaped.
        if success and key not in self._owner._recycling:
            self._owner.mark_needs_reinjection(key)
            await session_compaction_mark.aflush(self._owner._session_map, key)
        callback = self.state.on_compacted
        if callback is None:
            return
        try:
            await callback(key, pct, success=success, outcome=outcome, method=method)
        except Exception:
            self._deps.logger.exception("Compact callback failed for %s", key)
