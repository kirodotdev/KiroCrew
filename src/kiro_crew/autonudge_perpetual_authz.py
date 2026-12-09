"""The owner's Perpetual switch: grant or revoke one crewmate loop's uncapped run.

Transport-agnostic, like :mod:`kiro_crew.autonudge_authz`: the REST route calls
:func:`authorize_and_set_perpetual` and nothing else writes the grant record
(:mod:`kiro_crew.autonudge_perpetual`). The route is owner-token gated; no agent
tool reaches this function, so a crewmate cannot grant itself the mode, remove its
own limits, or restore itself after the owner turns it off.

The switch applies to the loop the crewmate armed itself and to nothing else. A
structured monitor, a scheduled job, the gateway's default patrol and a loop a
person or an app armed from outside never become Perpetual mode.

ON writes a ``pending`` grant, removes both caps and activates the loop through
:func:`authorize_and_update_nudge` (audited), then commits the grant. A failure at
any step leaves the grant pending, which blocks every wake, and pauses the loop on
a best-effort basis. OFF pauses the loop first, so no new wake starts while work in
flight finishes, and then drops the grant. Neither direction deletes the loop, the
chat or the work record.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from typing import Any, Awaitable, Callable

from kiro_crew import autonudge_perpetual
from kiro_crew.autonudge_authz import authorize_and_update_nudge
from kiro_crew.autonudge_perpetual import is_uncapped
from kiro_crew.autonudge_selfarm import is_recorded_self_arm
from kiro_crew.autonudge_service.model import (
    FINISHED_LOOP_REASONS,
    _positive_number,
    is_structured_monitor_loop,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: Recorded as the loop's ``stopped_reason`` when the owner turns the switch off.
PERPETUAL_OFF_REASON = "owner_perpetual_off"

_NOT_ELIGIBLE = (
    "Perpetual mode applies to a loop this crewmate armed itself. This loop was armed "
    "another way, so it keeps its own limits."
)
_UNAVAILABLE = "Perpetual mode could not be saved. Nothing wakes this crewmate until you try again."
_FINISHED = (
    "This loop has finished its goal, so there is nothing left to keep running. "
    "Perpetual mode applies to a loop that is still working."
)

#: One lock per loop id, held for the whole switch: an ON and an OFF pressed at once
#: must not interleave their update and their grant write. Weak values, so a lock
#: lives only while a press on its loop is in flight.
_SWITCH_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def _switch_lock(loop_id: str) -> asyncio.Lock:
    lock = _SWITCH_LOCKS.get(loop_id)
    if lock is None:
        lock = asyncio.Lock()
        _SWITCH_LOCKS[loop_id] = lock
    return lock


def perpetual_state(loop: Any) -> str:
    """``on``, ``off`` or ``none`` for one loop, as every surface must show it.

    ``none`` means the switch does not apply (not a self-armed prompt loop). ``on``
    needs ALL of: a committed grant on this slot, an active loop, and both caps at
    zero. Anything else, including an unreadable record, reads ``off``.
    """
    slot_key = str(getattr(loop, "slot_key", ""))
    loop_id = str(getattr(loop, "id", ""))
    if is_structured_monitor_loop(loop) or not is_recorded_self_arm(loop_id, slot_key):
        return "none"
    granted = autonudge_perpetual.state_of(loop_id, slot_key) == "on"
    return "on" if granted and bool(getattr(loop, "active", False)) and is_uncapped(loop) else "off"


def perpetual_states_for_slots(loops: dict[str, Any]) -> dict[str, str]:
    """``{slot_key: on|off|none}`` for the loop bound to each slot; file IO, run off the loop.

    *loops* maps each slot to its loop (or ``None``), resolved by the caller on the
    event loop: the service's loop table is not read from a worker thread, where a
    concurrent arm or removal would change it mid-iteration. A slot with no loop
    reads ``none``; one loop whose state cannot be read reads ``off``.
    """
    states: dict[str, str] = {}
    for slot_key, loop in loops.items():
        try:
            states[slot_key] = perpetual_state(loop) if loop is not None else "none"
        except Exception:  # noqa: BLE001 - one bad loop must not fail the whole roster
            logger.warning("perpetual: could not read the state of %s", slot_key, exc_info=True)
            states[slot_key] = "off"
    return states


async def authorize_and_set_perpetual(
    *, svc: Any, loop_id: str, enabled: bool, source: str, caller: str = ""
) -> tuple[Any | None, str | None, int]:
    """Apply the owner's switch; return ``(loop, error, status)`` like the update path."""
    loop_id = (loop_id or "").strip()

    def _audit(outcome: str, err: str = "", *, critical: bool = False) -> None:
        sel().log_tool_invocation(
            session_key=loop_id,
            source=source,
            tool_name="autonudge_perpetual",
            outcome=outcome,
            error=err,
            critical=critical,
            metadata={"loop_id": loop_id, "enabled": bool(enabled), "caller": caller},
        )

    def _deny(reason: str, status: int) -> tuple[None, str, int]:
        try:
            _audit("denied", reason)
        except Exception:  # noqa: BLE001 - a refusal's own audit must not turn it into a 500
            logger.warning("perpetual refusal audit failed", exc_info=True)
        return None, reason, status

    if svc is None:
        return _deny("auto-nudge disabled (KIROCREW_AUTONUDGE is 0/false/no)", 503)
    if not isinstance(enabled, bool):
        return _deny("enabled must be a boolean", 400)
    row = svc.get_by_id(loop_id) if loop_id else None
    if row is None:
        return _deny("loop not found", 404)
    slot_key = str(row.slot_key)
    eligible = await asyncio.to_thread(
        lambda: not is_structured_monitor_loop(row) and is_recorded_self_arm(loop_id, slot_key)
    )
    if not eligible:
        return _deny(_NOT_ELIGIBLE, 409)
    try:
        await asyncio.to_thread(_audit, "invoked", "", critical=True)
    except Exception:  # noqa: BLE001 - fail closed: no audit, no change
        logger.error("perpetual switch denied: SEL audit unavailable", exc_info=True)
        return None, "audit log unavailable; Perpetual mode not changed", 503

    async def _pause(caps: dict[str, int]) -> bool:
        """Pause the loop and put *caps* back on it; whether the pause was applied.

        Every path that leaves Perpetual mode restores a bound, so a later Resume
        never runs a loop with no cap while the switch reads off. A loop that is
        already stopped keeps its stop reason (a finished goal stays finished, a
        spent bound stays named): only its caps change.
        """
        current = svc.get_by_id(loop_id)
        still_active = bool(getattr(current, "active", False))
        _, err, _ = await authorize_and_update_nudge(
            svc=svc,
            loop_id=loop_id,
            active=False if still_active else None,
            max_cycles=caps["max_cycles"],
            max_runtime_secs=caps["max_runtime_secs"],
            stopped_reason=PERPETUAL_OFF_REASON if still_active else None,
            # Taken again on the live row under the service's lock: a Resume that
            # lands between the read above and this write refuses the update (409),
            # so OFF keeps the grant and answers 503 instead of leaving a running loop.
            precondition=lambda live: bool(getattr(live, "active", False)) == still_active,
            source=source,
            caller=caller,
        )
        if err:
            logger.warning("perpetual: could not pause loop %s: %s", loop_id, err)
        return not err

    async with _switch_lock(loop_id):
        return await _apply_switch(
            svc=svc,
            row=row,
            loop_id=loop_id,
            slot_key=slot_key,
            enabled=enabled,
            pause=_pause,
            source=source,
            caller=caller,
        )


async def _apply_switch(
    *,
    svc: Any,
    row: Any,
    loop_id: str,
    slot_key: str,
    enabled: bool,
    pause: Callable[[dict[str, int]], Awaitable[bool]],
    source: str,
    caller: str,
) -> tuple[Any | None, str | None, int]:
    """The switch's transaction, run under :func:`_switch_lock` for its loop."""
    _pause = pause
    # Re-read under the lock: an earlier press on this loop may have changed it.
    row = svc.get_by_id(loop_id) or row
    if not enabled:
        # Pause first and keep the grant until the pause lands: a loop that is still
        # running uncapped must never lose the record that vouches for it.
        try:
            entry = await asyncio.to_thread(autonudge_perpetual.entry_of, loop_id)
        except (OSError, ValueError):
            entry = None  # unreadable: the safe default bound still applies
            if not is_uncapped(row):
                # A capped loop never needed the record; nothing here to turn off.
                return row, None, 200
        else:
            if entry is None or entry.get("slot_key") != slot_key:
                # Not in Perpetual mode: OFF leaves the loop and its own caps alone.
                return row, None, 200
        if not await _pause(autonudge_perpetual.caps_to_restore(entry)):
            return None, _UNAVAILABLE, 503
        try:
            await asyncio.to_thread(autonudge_perpetual.revoke_grant, loop_id)
        except (OSError, ValueError):
            logger.error("perpetual: could not drop the grant for %s", loop_id, exc_info=True)
            return None, _UNAVAILABLE, 503
        current = svc.get_by_id(loop_id)
        return current, None, 200

    if not row.active and str(getattr(row, "stopped_reason", "")) in FINISHED_LOOP_REASONS:
        # A finished goal has nothing left to run, and the service refuses to revive
        # it, so ON changes nothing rather than half-changing it.
        return None, _FINISHED, 409
    # Already on: a repeated press changes nothing, so it must not risk the grant.
    if await asyncio.to_thread(perpetual_state, row) == "on":
        return row, None, 200
    try:
        prior = await asyncio.to_thread(autonudge_perpetual.entry_of, loop_id)
    except (OSError, ValueError):
        logger.error("perpetual: grant record unreadable for %s", loop_id, exc_info=True)
        return None, _UNAVAILABLE, 503
    # The caps the switch removes, saved in the grant so OFF can put them back. A
    # loop that is already uncapped under an earlier grant keeps that grant's caps.
    prior_caps = {
        "max_cycles": int(_positive_number(getattr(row, "max_cycles", 0))),
        "max_runtime_secs": int(_positive_number(getattr(row, "max_runtime_secs", 0))),
    }
    saved = prior.get("caps") if isinstance(prior, dict) else None
    if is_uncapped(row) and isinstance(saved, dict):
        prior_caps = {name: int(_positive_number(saved.get(name))) for name in prior_caps}
    try:
        await asyncio.to_thread(
            lambda: autonudge_perpetual.begin_grant(loop_id, slot_key, caps=prior_caps)
        )
    except (OSError, ValueError):
        logger.error("perpetual: could not record the pending grant for %s", loop_id, exc_info=True)
        return None, _UNAVAILABLE, 503
    loop, error, status = await authorize_and_update_nudge(
        svc=svc,
        loop_id=loop_id,
        max_cycles=0,
        max_runtime_secs=0,
        active=True,
        fresh_run=True,
        source=source,
        caller=caller,
    )
    if error or loop is None:
        # The update was refused and applied nothing, so the loop is as it was: put
        # back the entry this call replaced. If that write fails the entry stays
        # pending, which blocks wakes (fail closed).
        try:
            await asyncio.to_thread(autonudge_perpetual.restore_entry, loop_id, prior)
        except (OSError, ValueError):
            logger.error("perpetual: could not restore the grant for %s", loop_id, exc_info=True)
        return None, error or _UNAVAILABLE, status if error else 503
    restore = autonudge_perpetual.caps_to_restore({"caps": prior_caps})
    if not is_uncapped(loop) or not loop.active:
        await _pause(restore)
        return None, _UNAVAILABLE, 503
    try:
        await asyncio.to_thread(autonudge_perpetual.commit_grant, loop_id, slot_key)
    except (OSError, ValueError, LookupError):
        logger.error("perpetual: could not commit the grant for %s", loop_id, exc_info=True)
        await _pause(restore)
        return None, _UNAVAILABLE, 503
    return loop, None, 200
