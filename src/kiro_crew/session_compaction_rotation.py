"""The rotation compaction method (``soft``) behind ``session.compaction_method``.

``CompactionCoordinator._run_method_ladder`` asks :func:`try_rotation` first: a
configured rotation restarts the session on purpose, so its successor re-seeds from
the dashboard transcript with no model call. :func:`try_rotation` returns ``None``
when ``native`` runs instead (the default method, an idle trigger, or a rotation
that answered ``unavailable`` or ``insufficient``). Every function takes the
coordinator, whose state, deps and owner seams it reads; the coordinator binds
:func:`rotate` as its ``_rotate`` so a patch of it still reaches the ladder. The
arithmetic lives in :mod:`kiro_crew.session_compaction_methods`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.context_assembly.budget import startup_context_chars
from kiro_crew.context_assembly.replay import replay_budget_chars
from kiro_crew.session_compaction_methods import (
    COMPACTION_METHOD_NATIVE,
    OUTCOME_INSUFFICIENT,
    OUTCOME_UNAVAILABLE,
    estimate_tokens,
    method_sufficient,
    project_pct_after,
)

if TYPE_CHECKING:
    from kiro_crew.session_compaction import CompactionCoordinator


async def try_rotation(
    coordinator: CompactionCoordinator, key: str, session: Any, pct: float, *, idle: bool
) -> str | None:
    """The configured rotation's terminal result, or ``None`` when ``native`` runs.

    An *idle* compaction never rotates: a rotation is a restart, and the idle
    trigger takes only the non-destructive branch. A rotation that raises (a
    provider without a window figure, a surface hook that fails) counts as
    ``unavailable`` while *key* still maps to *session*. Once the key maps to
    another session (the successor already started), the exception propagates,
    so ``_compact_session`` reports ``failed`` as it does when the native
    restart raises, and ``native`` never runs on the replaced session.
    """
    logger = coordinator._deps.logger
    # Normalized at load to a known name.
    method = COMPACTION_METHOD_NATIVE if idle else coordinator._owner._cfg.session.compaction_method
    if method == COMPACTION_METHOD_NATIVE:
        return None
    try:
        outcome = await coordinator._rotate(method, key, session, pct)
    except asyncio.CancelledError:
        raise
    except Exception:
        if coordinator._owner._sessions.get(key) is not session:
            logger.warning(
                "Session %s compaction method %s raised after the session was replaced; "
                "not handing to native",
                key,
                method,
            )
            raise
        logger.warning(
            "Session %s compaction method %s raised; handing to native", key, method, exc_info=True
        )
        outcome = OUTCOME_UNAVAILABLE
    logger.info("Session %s compaction method %s: %s", key, method, outcome)
    if outcome in (OUTCOME_UNAVAILABLE, OUTCOME_INSUFFICIENT):
        return None
    return outcome


async def rotate(
    coordinator: CompactionCoordinator, method: str, key: str, session: Any, pct: float
) -> str:
    """Run a rotation with startup I/O off-loop and loop-local projection arithmetic.

    A committed rotation retires any pending native keep record before its first notice.
    Returns ``unavailable`` / ``insufficient`` to hand to ``native``, else
    the terminal result of the walk: ``recycled``; ``busy`` when a turn
    still holds the semaphore (``native`` needs it too, so it could not run
    either); ``absent`` when the key changed owners during the wait;
    ``cancelled`` when a user Stop landed during the hold or restart; or
    ``failed`` when the successor did not start.
    """
    logger = coordinator._deps.logger
    window = session.provider.context_window_tokens()
    if window <= 0:
        # No window figure: nothing to project from, and the successor's
        # replay would size its tail from the reference window blind.
        return OUTCOME_UNAVAILABLE
    probe = coordinator.state.seed_probe
    if probe is None or not probe(key):
        # The successor is re-seeded from the dashboard transcript by its
        # replay, and nothing else re-seeds it -- a cron job, hook, subagent
        # or channel session recycled here would come back with zero turns,
        # and a channel's own fresh-session bootstrap is a model call, which
        # ``soft`` promises not to spend. Answered before projecting, so the
        # log names the real reason (unavailable) rather than a window
        # arithmetic (insufficient) that could never have mattered here.
        return OUTCOME_UNAVAILABLE
    # The tail the successor carries is the replay's own budget for this
    # window: one figure, shared with the replay itself. Startup caps and member
    # metadata may read config or durable state, so resolve both off the loop.
    startup_overhead_chars = await asyncio.to_thread(_startup_overhead_chars, window, key)
    projected = project_rotation(
        window,
        estimate_tokens(replay_budget_chars(window)),
        startup_overhead_chars,
    )
    if not method_sufficient(
        projected,
        threshold_pct=coordinator.effective_autocompact_pct(key),
        min_effect_pct_points=coordinator._deps.compact_min_effect_pct_points,
    ):
        return OUTCOME_INSUFFICIENT

    timeout = coordinator._deps.compact_wait_timeout_secs()
    try:
        await asyncio.wait_for(session.semaphore.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        return "busy"
    # The same guards as ``_compact_in_place`` and ``_recycle_unmanaged``, for
    # the same Stop. Read AFTER the permit is held: a Stop that ended the turn
    # this waited behind is not this rotation's cancel.
    stop_gen = coordinator._stop_generation(key)
    # Named where ``reset`` looks (``_orphan_turn_holder``), so a hard Stop
    # during the hold below records this task as the holder of the permit it
    # hands to a woken claimant.
    session.turn_owner = asyncio.current_task()

    def _stopped() -> bool:
        return coordinator._stop_generation(key) > stop_gen

    try:
        # Held from here through the restart: every notice posted from here (a
        # Stop's during the sub-agent wait, a failed start's, the rotation's own)
        # and the counter name the rotation, so the successor's replay leaves
        # those notices out.
        coordinator.state.rotating[key] = method
        # Every compaction notice takes the key's pending keep record, so a Native
        # attempt's record is retired before this rotation's first notice (the
        # sub-agent wait's). The decisions package is optional, and this seam must
        # not make a committed rotation fail.
        try:
            from kiro_crew.decisions.points.compaction_keep import begin_attempt

            begin_attempt(key)
        except Exception:
            logger.debug("Session %s rotation left the keep record untouched", key, exc_info=True)
        # The key can change owners while this rotation waits; checking under
        # the registry lock keeps stale work from recycling its successor.
        async with coordinator._owner._lock:
            if coordinator._owner._sessions.get(key) is not session:
                return "absent"
        # A rotation ends this process like every other restart, and with it
        # the sub-agents that share it, so it waits for them the same way.
        if not await coordinator._await_cotenants(key, pct, stopped=_stopped, method=method):
            return await coordinator._settle_cancelled(key, pct)
        # The cotenant wait yields, and a reset that is not a Stop (a rewind, a
        # model switch) can replace the session meanwhile. Restarting then would
        # recycle the stale session, post a rotation notice the user never had,
        # and arm this rotation's verdict on a successor it never measured.
        async with coordinator._owner._lock:
            if coordinator._owner._sessions.get(key) is not session:
                return "absent"
        # The restart every other path takes: the successor starts first and
        # inherits the turns queued behind this hold, then the old session is
        # recycled. It is seeded lazily: its first real turn replays the
        # transcript. On a backend with no ``/compact`` the restart is labelled
        # as ``_recycle_unmanaged`` labels it, so a failed start offers none.
        # circular import: ``session_compaction`` imports this module at load.
        from kiro_crew.session_compaction import _compaction_unmanaged_backend

        uncompactable = _compaction_unmanaged_backend(session.provider) is not None
        successors: list[Any] = []
        result = await coordinator._restart_held(
            key,
            session,
            pct,
            uncompactable=uncompactable,
            successor_out=successors,
        )
        if result != "recycled":
            # The successor did not start: the old session keeps its key and
            # its context, and ``_restart_held`` has armed the cooldown.
            return result
        if _stopped():
            # A Stop during the restart reset the new session: nothing this
            # rotation measured may be armed on what replaced it.
            return await coordinator._settle_cancelled(key, pct)
        # The projection judged this rotation BEFORE it ran; the successor
        # has not answered a turn yet, so its real starting usage is read on
        # its first confirmed turn, through the same deferred verdict the
        # native path uses. That reading arms the failure cooldown when the
        # rotation freed too little, as it does for ``native``.
        # Only the session this restart started gets them, and only while it
        # holds the key; ``_restart_held`` released its lease in its last
        # synchronous step, so no successor turn has read them yet.
        successor = successors[0] if successors else None
        if successor is not None and coordinator._owner._sessions.get(key) is successor:
            successor.rotation_replay_window = window
            coordinator.state.pending_verdict[key] = pct
        return "recycled"
    finally:
        coordinator.state.rotating.pop(key, None)
        # Release ONLY a permit this task still owns. A hard Stop during the
        # hold popped the session and handed its permit to a woken claimant;
        # a second release here would raise in that claimant's own release.
        # The Stop's record says so, or, once the successor claim in
        # ``_restart_held`` has adopted that record, the ``turn_owner`` it
        # cleared. The release clears the holder record in the same step, as
        # every other holding does, so ``compaction_waits_for_turn`` never
        # reads a task that has let the permit go.
        if (
            not coordinator._owner.absorb_orphaned_release(key)
            and session.turn_owner is asyncio.current_task()
        ):
            session.semaphore.release()
            session.turn_owner = None


def _startup_overhead_chars(window: int, session_key: str) -> int:
    """Resolve startup caps plus the member envelope; may read config and files."""
    return startup_context_chars(window) + _member_envelope_chars(session_key)


def _member_envelope_chars(session_key: str) -> int:
    """The fixed essentials envelope for a member-owned session, else zero."""
    from kiro_crew.execution_context import read_session_execution

    execution = read_session_execution(session_key)
    if execution is None or not (execution.member_id or execution.selection_kind == "member"):
        return 0
    from kiro_crew.context_assembly.member import essential_envelope_cap

    # The generated-prompt allowance needs the builder's project and template
    # inputs. The coordinator has neither exact input, so the deferred verdict
    # covers that residual.
    return essential_envelope_cap()


def project_rotation(window: int, carried_tokens: int, startup_overhead_chars: int) -> float | None:
    """Pure usage projection from an already-resolved startup overhead."""
    return project_pct_after(
        window_tokens=window,
        carried_tokens=carried_tokens,
        overhead_tokens=estimate_tokens(startup_overhead_chars),
    )
