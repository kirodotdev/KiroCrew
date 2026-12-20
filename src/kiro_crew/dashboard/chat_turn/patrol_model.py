"""A routine patrol turn on ``agent.role_models.patrol``, and its hand-off to the chat's model.

The fire marks a wake it classed as routine patrol (``_patrol_wake``,
:func:`kiro_crew.conductor_patrol_model.routine_patrol_wake`). With the setting
empty nothing here runs a ``set_model``, so the turn is the one main runs.

:func:`apply_patrol_model` moves the live session onto the patrol model before
the prompt, under the same session and pick locks every other model switch holds,
and notes the turn in the gateway's patrol table so a write it may not make is
refused at its route. :func:`settle_patrol_model` runs in the turn's ``finally``:
it puts the chat's own model back and, when a write was refused, queues the same
wake at the head of the queue, which the drain runs next on that model. A pick a
person made during the turn of another model wins: the restore then leaves it.

A restore that did not land keeps its record, and the next turn's
:func:`apply_patrol_model` tries it first, whatever that turn is. While it still
fails, that turn runs under the route check too. A handed-off wake always runs again
once; a rerun that hands off again while the model is still not back is dropped.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from dataclasses import replace as _replace_patrol_swap
from typing import TYPE_CHECKING, Any

from kiro_crew import model_registry
from kiro_crew.agent_sdk.kas_model_catalog import session_lists_auto
from kiro_crew.dashboard.chat_utils import RecoveryPayload
from kiro_crew.dashboard.session_directive_apply import (
    REFUSAL_SELF_WAKE_META_KEY,
    REFUSAL_WAKE_LOOP_ID_META_KEY,
)
from kiro_crew.llm_helpers import (
    pick_epoch_host,
    provider_active_model,
    provider_advertised_ids,
    provider_backend,
    provider_raw_model,
    resolve_substitute_set_model,
    swap_landed_before_cancel,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        SYNTHETIC_RECOVERY_KIND,
        crew_log_emit,
        effective_session_key,
        logger,
        model_is_unusable,
        slot_switch_session_lock,
    )
    from kiro_crew.dashboard.chat_turn.model_fallback import _sync_served_model
    from kiro_crew.dashboard.chat_turn.recovery import _should_suppress_requeue
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _queue_recovery
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: Text that says the session's context was rebuilt this turn. Such a turn reads
#: its goal again, which is planning work, so it keeps the chat's own model.
_CONTEXT_REBUILT_MARKERS = ("REINJECTED AFTER COMPACTION", "SESSION RESUMED")


@dataclass(frozen=True)
class PatrolSwap:
    """The swap a patrol turn made, kept on the slot until the restore lands."""

    primary: str
    candidate: str
    session_key: str
    pick_gen: int
    client_epoch: int
    #: The switch raised or was cancelled part way, so the session may be on the
    #: patrol model while the provider still reports the chat's: the restore then
    #: sends the chat's model whatever the provider reports.
    uncertain: bool = False


def _patrol_eligible(turn: _ChatTurn) -> bool:
    """Whether this turn may run on the patrol model at all."""
    return (
        turn._patrol_wake
        and not turn._agent_started
        and not turn._kas_observe
        and not turn.is_slash
        and not turn.is_new
        and not turn.resumed
        and not turn._turn_provenance_restored
        and not turn._synthetic_recovery_turn
        and not any(marker in (turn.full_message or "") for marker in _CONTEXT_REBUILT_MARKERS)
    )


#: The attribute the session's shared host (``pick_epoch_host``) holds the record
#: under, so every tab driving the same session sees a swap one of them made.
_HOST_SWAP_ATTR = "_patrol_swap"
_UNSHARED = object()


def _swap_of(slot: Any, client: Any) -> PatrolSwap | None:
    """The swap this session owes a restore for, whichever tab made it."""
    # The session's host is the authority once it holds the field: a record there,
    # or ``None`` after a tab restored. A tab's own copy only stands in for a host
    # that could not take the field, so a stale copy never outranks the session.
    shared = getattr(pick_epoch_host(client), _HOST_SWAP_ATTR, _UNSHARED)
    if isinstance(shared, PatrolSwap) or shared is None:
        return shared
    own = getattr(slot, "_patrol_swap", None)
    return own if isinstance(own, PatrolSwap) else None


def _set_swap(slot: Any, client: Any, record: PatrolSwap | None) -> None:
    """Record (or clear) the swap on this tab and on the session's shared host."""
    slot._patrol_swap = record
    try:
        setattr(pick_epoch_host(client), _HOST_SWAP_ATTR, record)
    except Exception:  # a host that takes no attribute keeps the tab's copy only
        logger.debug("patrol model: could not share the swap record", exc_info=True)


def patrol_swap_owed(slot: Any, client: Any) -> bool:
    """Whether the session is (or may be) on the patrol model rather than ``slot.model``.

    The swap never writes ``slot.model``, so a reader that bills the turn reads the
    served model while this holds (``_on_complete`` in turn_stats).
    """
    return _swap_of(slot, client) is not None


def _backend_of(client: Any) -> str:
    """The session's ACP backend id: the ``AcpProvider`` wrapper carries none, its client does."""
    return provider_backend(client) or provider_backend(pick_epoch_host(client))


def _live_model_id(client: Any) -> str:
    """The id the session serves, ``auto`` included, or ``""`` when unknown.

    The provider's own readers filter ``auto`` out; a wrapped session client keeps
    it, so a person's pick of Auto reads as Auto rather than as unknown.
    """
    return (
        provider_active_model(client)
        or provider_raw_model(client)
        or provider_raw_model(getattr(client, "client", None))
    )


def _pin_refused(client: Any, model: str) -> bool:
    """Whether the backend declined *model* without raising (``model_pin_refused``)."""
    refused = getattr(client, "model_pin_refused", "")
    return isinstance(refused, str) and refused.strip().lower() == model.strip().lower()


def _patrol_pick_lock(slot: Any) -> Any:
    lock = getattr(slot, "_model_pick_lock", None)
    return lock if lock is not None else asyncio.Lock()


async def apply_patrol_model(turn: _ChatTurn) -> None:
    """Run this turn on ``agent.role_models.patrol`` when the fire classed it as patrol.

    First puts back a swap an earlier patrol turn could not restore. Then, for an
    eligible turn with the setting on, swaps the live session onto the patrol model,
    witnessed the way the refusal fallback witnesses its swap, and notes the turn in
    the patrol table. Leaves the session alone while a fallback holds it, when the
    advertised list has no spelling of the model, when the switch does not land, and
    when the session is already on it. Never
    fails the turn.
    """
    from kiro_crew import conductor_patrol_model

    slot = turn.slot
    client = turn.client
    leftover = _swap_of(slot, client)
    if leftover is not None and await _restore_patrol_model(
        slot, client, conductor_patrol_model.SOURCE_RESTORE, turn._crew_log_sid
    ):
        leftover = None
    if leftover is not None:
        # Still on the patrol model: an earlier restore failed and this one did too.
        # Whatever this turn is, it runs under the route check, and its settle
        # reruns it on the chat's own model only once the restore lands.
        if not turn._agent_started:
            logger.warning(
                "patrol model: %s is still on %r; this turn runs under the patrol check",
                slot.key,
                leftover.candidate,
            )
            turn._patrol_turn = conductor_patrol_model.begin(
                (slot.key, turn.session_key, leftover.session_key), leftover.candidate
            )
        return
    if not _patrol_eligible(turn):
        return
    model = conductor_patrol_model.configured_model()
    if not model:
        return
    if getattr(slot, "_active_fallback_model", "") or getattr(
        slot, "_refusal_fallback_primary", ""
    ):
        return
    advertised = provider_advertised_ids(client)
    if advertised:
        # The spelling this backend serves (a bare Codex id folds onto its
        # ``<model>[<effort>]`` row); none means the account is not served it.
        from kiro_crew.agent_sdk.drivers.acp import resolve_pin_spelling_on

        served = resolve_pin_spelling_on(model, advertised, _backend_of(client))
        if not served:
            logger.warning(
                "patrol model: %r is not served on %s; keeping its model", model, slot.key
            )
            return
        model = served
    set_model_fn = resolve_substitute_set_model(client)
    if set_model_fn is None:
        return
    switch_key = effective_session_key(slot)
    async with slot_switch_session_lock(switch_key), _patrol_pick_lock(slot):
        primary = provider_active_model(client)
        if not primary:
            # Unpinned: the way back is ``auto``, so swap only when it is served.
            # Auto is a restore target only where the session serves it: its
            # advertised list, or on KAS the select Auto is judged by.
            auto_served = bool(advertised) and not model_is_unusable("auto", advertised)
            if not auto_served and not session_lists_auto(getattr(client, "client", client)):
                return
            primary = "auto"
        if primary.strip().lower() == model.strip().lower():
            return
        record = PatrolSwap(
            primary=primary,
            candidate=model,
            session_key=switch_key,
            pick_gen=int(getattr(slot, "_model_pick_gen", 0) or 0),
            client_epoch=int(getattr(pick_epoch_host(client), "_explicit_pick_epoch", 0) or 0),
        )
        raw_before = provider_raw_model(client)
        guarded_failure = False
        try:
            await set_model_fn(model)
        except asyncio.CancelledError:
            # The applied spelling when the switch visibly landed, so the next turn's
            # restore recognises it; otherwise it may have landed part way.
            landed = swap_landed_before_cancel(client, raw_before)
            _set_swap(
                slot,
                client,
                _replace_patrol_swap(
                    record,
                    candidate=(provider_active_model(client) or model) if landed else model,
                    uncertain=not landed,
                ),
            )
            raise
        except Exception:
            # It may have moved the model before it failed (a Codex pair id writes
            # the model, then the effort), and the provider may not say so. So the
            # turn runs under the route check and the settle sends the chat's model
            # back whatever the provider reports.
            logger.warning(
                "patrol model: set_model(%r) failed on %s; this turn runs under the "
                "patrol check",
                model,
                slot.key,
                exc_info=True,
            )
            _set_swap(slot, client, _replace_patrol_swap(record, uncertain=True))
            guarded_failure = True
        if not guarded_failure:
            raw_after = provider_raw_model(client)
            if _pin_refused(client, model) or (
                raw_before
                and raw_after == raw_before
                and raw_after.strip().lower() != model.lower()
            ):
                logger.info("patrol model: set_model(%r) did not move %s", model, slot.key)
                return
            # Own what the provider reports it applied, which can be another
            # spelling of the id asked for, so the restore recognises its own swap.
            applied = provider_active_model(client) or model
            _set_swap(slot, client, _replace_patrol_swap(record, candidate=applied))
            _sync_served_model(slot, client)
            model = applied
    turn._patrol_turn = conductor_patrol_model.begin(
        (slot.key, turn.session_key, switch_key), model
    )
    crew_log_emit.on_model_selected(
        turn._crew_log_sid,
        model,
        conductor_patrol_model.SOURCE_PATROL,
        turn=turn._crew_log_turn_no,
    )
    logger.info("patrol model: %s runs this patrol turn on %r (from %r)", slot.key, model, primary)


def _picked_patrol_model(slot: Any, client: Any, candidate: str) -> bool:
    """Whether the chat's pin names *candidate*, the id the session applied.

    The picker stores a canonical key and sends the backend's own id
    (``_wire_model_id`` in chat_api.slot_model), so the pin is compared both as
    written and as that backend's id.
    """
    picked = str(getattr(slot, "model", "") or "").strip()
    want = candidate.strip().lower()
    if not picked or not want:
        return False
    if picked.lower() == want:
        return True
    from kiro_crew.agent_sdk.backends import model_registry_namespace

    try:
        namespace = model_registry_namespace(_backend_of(client))
        if namespace == "acp":
            wire = model_registry.to_acp_id(picked)
        else:
            wire = model_registry.to_provider_id(picked, namespace)
    except Exception:  # an untranslatable pin reads as not the patrol model
        logger.debug("patrol model: could not translate the pin", exc_info=True)
        return False
    return str(wire or "").strip().lower() == want


async def _restore_patrol_model(slot: Any, client: Any, source: str, crew_log_sid: str) -> bool:
    """Put the chat's own model back after a patrol swap. True when the record is gone.

    Drops the record without moving the model when the session was rebound, or when
    something else (a person's pick of another model, a fallback) already moved the
    session off the patrol model. A throttle walk that moved it off hands its restore target to the
    chat's own model. Keeps the record when the ``set_model`` fails or does
    nothing, so the next turn tries again.
    """
    record = _swap_of(slot, client)
    if record is None:
        return True
    async with slot_switch_session_lock(record.session_key), _patrol_pick_lock(slot):
        if _swap_of(slot, client) is not record:
            return True
        if effective_session_key(slot) != record.session_key or (
            int(getattr(slot, "_model_pick_gen", 0) or 0) != record.pick_gen
            and _picked_patrol_model(slot, client, record.candidate)
        ):
            # Rebound, or a person has since picked the patrol model itself as the
            # chat's model: there is nothing of ours left to put back.
            _set_swap(slot, client, None)
            return True
        # Moved off: something else switched the session since the swap (a person's
        # pick of another model, a fallback). A pick of the chat's own model, which
        # switches nothing, leaves it on the patrol model, so the restore still runs.
        # The target is the model the swap left, never ``slot.model``: a
        # channel-born session never ran on its pin. shortcut: an engine fallback
        # whose target is the patrol model itself reads as not moved, so the
        # restore sends the chat's model; rare, upgrade if engine fallbacks to it show up.
        # ``auto`` kept, so a session a person put on Auto since the swap reads as
        # moved off, not as unknown.
        current = _live_model_id(client).strip().lower()
        ours = {record.candidate.strip().lower()}
        if record.uncertain:
            # The provider may still report the chat's model after a part-way switch.
            ours.add(record.primary.strip().lower())
        if current and current not in ours:
            walk_from = (getattr(slot, "_fallback_primary_model", "") or "").strip().lower()
            if (
                getattr(slot, "_active_fallback_model", "")
                and walk_from == record.candidate.strip().lower()
            ):
                slot._fallback_primary_model = record.primary
            refusal_from = (getattr(slot, "_refusal_fallback_primary", "") or "").strip().lower()
            if refusal_from == record.candidate.strip().lower():
                # A refusal retry moved off the patrol model: its restore goes to the
                # chat's own model, not back to the patrol model.
                slot._refusal_fallback_primary = record.primary
            _set_swap(slot, client, None)
            return True
        set_model_fn = resolve_substitute_set_model(client)
        if set_model_fn is None:
            _set_swap(slot, client, None)
            return True
        raw_before = provider_raw_model(client)
        try:
            await set_model_fn(record.primary)
        except Exception:
            logger.warning(
                "patrol model: restore to %r failed on %s; the next turn tries again",
                record.primary,
                slot.key,
                exc_info=True,
            )
            return False
        raw_after = provider_raw_model(client)
        if _pin_refused(client, record.primary) or (
            raw_before
            and raw_after == raw_before
            and raw_after.strip().lower() != record.primary.strip().lower()
        ):
            logger.warning(
                "patrol model: restore to %r did not move %s; the next turn tries again",
                record.primary,
                slot.key,
            )
            return False
        _set_swap(slot, client, None)
        _sync_served_model(slot, client)
    if crew_log_sid:
        crew_log_emit.on_model_selected(crew_log_sid, record.primary, source)
    return True


def _wake_provenance(turn: _ChatTurn) -> dict[str, Any] | None:
    """The wake's own provenance for its rerun, so the stale-wake guards still apply.

    A rerun is a recovery, which the drain does not give the self-wake mark. A
    ``monitor_stop`` the rerun makes would then skip the check that keeps a watch a
    person paused. Carried on the live entry the way a re-routed refusal carries it
    (``REFUSAL_SELF_WAKE_META_KEY``); the patrol mark is not carried.
    """
    if not turn._directive_self_wake:
        return None
    meta: dict[str, Any] = {REFUSAL_SELF_WAKE_META_KEY: True}
    if turn._directive_loop_id:
        meta[REFUSAL_WAKE_LOOP_ID_META_KEY] = turn._directive_loop_id
    return meta


async def settle_patrol_model(turn: _ChatTurn) -> asyncio.CancelledError | None:
    """End a patrol turn: restore the chat's model, and queue the wake again on a hand-off.

    Called in ``_run_chat``'s ``finally`` after the turn's crew log closer, so the
    ``model/selected`` entry it writes follows the turn it ran. The rerun goes to the
    head of the queue as a recovery of this turn, which carries no patrol mark, so
    the drain runs it on the chat's own model. A Stop the person pressed drops it.
    Returns a cancellation that arrived during the restore, for the caller to raise
    once the rest of its ``finally`` has run; never raises.
    """
    from kiro_crew import conductor_patrol_model

    record = turn._patrol_turn
    if record is None:
        return None
    turn._patrol_turn = None
    conductor_patrol_model.end(record)
    slot = turn.slot
    source = (
        conductor_patrol_model.SOURCE_HANDOFF
        if record.handoff
        else conductor_patrol_model.SOURCE_RESTORE
    )
    held: asyncio.CancelledError | None = None
    restored = False
    try:
        restored = await _restore_patrol_model(slot, turn.client, source, turn._crew_log_sid)
    except asyncio.CancelledError as exc:
        held = exc
    except Exception:
        logger.warning("patrol model: restore raised on %s", slot.key, exc_info=True)
    if record.handoff:
        # The wake runs again once. A rerun that hands off again while the chat's own
        # model is still not back is not queued a third time: the model would still
        # be the patrol model, and the loop would repeat for as long as it fails.
        rerun = (
            (restored or not turn._synthetic_recovery_turn)
            and not turn._queued_own_recovery
            and not (_should_suppress_requeue(slot) or _stop_pressed(turn))
        )
        if rerun:
            _queue_recovery(
                turn,
                0,
                turn.message,
                kind=SYNTHETIC_RECOVERY_KIND,
                payload=RecoveryPayload.CONTINUATION,
                extra_meta=_wake_provenance(turn),
            )
        if not restored:
            logger.warning(
                "patrol model: %s handed off (%s) and the chat's own model is not back; "
                "the wake %s",
                slot.key,
                record.handoff,
                "runs again under the patrol check" if rerun else "does not run again",
            )
        else:
            logger.info(
                "patrol model: %s handed off (%s); the wake %s",
                slot.key,
                record.handoff,
                "runs again on the chat's own model" if rerun else "was stopped",
            )
    return held
