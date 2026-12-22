"""A chat's sandbox floor: an app opens its chat at a stricter tier than the gateway's.

``ChatSlotSDK.open(sandbox=...)`` (seam level 104) and ``POST /api/chat/slots`` with a
``sandbox`` field stamp a floor on a chat. Every session the chat's key starts runs at the
stricter of the tier the gateway would start it at (``agent.sandbox``, raised by
``agent.harness_sandbox``) and the floor, so a floor only ever tightens. The order is
governance's own ``sandbox`` scale (``off < standard < cc < strict``, ``auto`` read as
``standard``), the one ``sandbox.min_level`` clamps on (``sandbox_tiers``); nothing here
re-encodes it, and a governed floor still raises the tier at the wrap.

A floor the order does not know is refused, and so is one looser than the gateway's
``agent.sandbox`` (:class:`SandboxFloorRefused`). A chat asked for a floor again keeps
the stricter of the two: a floor is raised, never lowered.

The floor sticks to the chat. It rides the slot's metadata line (:data:`META_KEY`) and is
noted here under the session key the chat's turns run on: at birth, at each restore once
the slot's link is read, and whenever a link moves the chat onto another session. The
provider factory reads it here for every start of the key, whoever asks for it: a turn,
an eager spawn, a reset or hard-stop respawn, a compaction restart, a model swap. A live
session spawned looser than the floor is recycled at its next claim, as for a stricter
``agent.sandbox`` (``eviction._sandbox_tightened``); a pooled child, spawned with no key,
is never handed to a key with a floor; a dedicated sub-agent process of the chat takes
the chat's floor (:func:`inherit_floor`). A later looser ``agent.sandbox`` leaves the
chat at its floor, and a stricter one tightens it as it tightens every session.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any

#: The slot attribute and the metadata-line key that carry a chat's floor.
META_KEY = "sandbox_floor"

#: Floor refusal and persistence error codes.
UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"
SANDBOX_FLOOR_UNPERSISTED = "sandbox_floor_unpersisted"

#: Every chat's floor, by session key without its ``dashboard`` layer prefix. Noted under
#: the key a chat's turns run on: at birth, at each restore once its link is read, at each
#: later link, and for a dedicated sub-agent process from its parent's. The provider factory
#: reads it with no file read. An entry is only raised during the chat's lifetime;
#: confirmed permanent deletion retires it once no live slot or runtime owns its key.
_FLOORS: dict[str, str] = {}


class SandboxFloorRefused(ValueError):
    """A floor the gateway does not know, or one looser than its ``agent.sandbox``.

    *code* is :data:`UNKNOWN_SANDBOX` or :data:`SANDBOX_LOOSER_THAN_GATEWAY`.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _scale() -> tuple[str, ...]:
    """The tiers, loosest first, in governance's own order."""
    from kiro_crew.platform.governance import _ORDINAL_SCALES

    return tuple(_ORDINAL_SCALES["sandbox"])


def tier_name(mode: object) -> str:
    """*mode* as a tier of the order (``auto`` read as ``standard``), or ``""`` when off it."""
    from kiro_crew.sandbox_tiers import _SANDBOX_MODE_ALIASES

    if not isinstance(mode, str):
        return ""
    name = _SANDBOX_MODE_ALIASES.get(mode, mode)
    return name if name in _scale() else ""


def strictest(*modes: object) -> str:
    """The strictest of *modes* as a tier name; ``""`` when none is a tier."""
    scale = _scale()
    names = [name for name in map(tier_name, modes) if name]
    return max(names, key=scale.index) if names else ""


def judged_floor(value: object, gateway_mode: str) -> str:
    """The floor to stamp for the requested *value* on a gateway at *gateway_mode*.

    ``None`` and ``""`` ask for none and return ``""``. Anything else must name a tier of
    the order no looser than *gateway_mode* (the operator's ``agent.sandbox``), or
    :class:`SandboxFloorRefused`; the loosest tier, which raises nothing, returns ``""``.
    """
    if value is None or value == "":
        return ""
    scale = _scale()
    name = tier_name(value)
    if not name:
        raise SandboxFloorRefused(
            UNKNOWN_SANDBOX, f"sandbox must be one of {('auto', *scale)}, not {value!r}"
        )
    gateway = tier_name(gateway_mode)
    if gateway and scale.index(name) < scale.index(gateway):
        raise SandboxFloorRefused(
            SANDBOX_LOOSER_THAN_GATEWAY,
            f"sandbox {value!r} is looser than the gateway's agent.sandbox {gateway_mode!r}: "
            "a chat opens at the gateway's tier or a stricter one",
        )
    return "" if name == scale[0] else name


def _key(session_key: str) -> str:
    from kiro_crew.members import _slot_part

    return _slot_part(session_key)


def note_floor(session_key: str, floor: str) -> None:
    """Record *floor* for *session_key*, keeping the stricter of it and any noted one."""
    if session_key and tier_name(floor):
        key = _key(session_key)
        _FLOORS[key] = strictest(_FLOORS.get(key, ""), floor)


def floor_for(session_key: str | None) -> str:
    """The floor noted for *session_key*, or ``""``."""
    return _FLOORS.get(_key(session_key), "") if session_key else ""


def forget_floor(session_key: str, *, live_keys: Iterable[str]) -> None:
    """Retire a deleted chat's floor only when none of its key's aliases is still live."""
    key = _key(session_key)
    if all(_key(live) != key for live in live_keys):
        _FLOORS.pop(key, None)


def inherit_floor(child_key: str, parent_key: str | None) -> None:
    """Give a sub-agent's own session *child_key* the floor of the chat *parent_key*."""
    note_floor(child_key, floor_for(parent_key))


def session_tier(mode: str, session_key: str | None) -> str:
    """The tier a session of *session_key* starts at: *mode* raised to the key's floor.

    *mode* unchanged when the key has no floor or *mode* already meets it, so a chat
    without one starts exactly as before.
    """
    floor = floor_for(session_key)
    if not floor:
        return mode
    from kiro_crew.sandbox_tiers import _clamp_sandbox_mode_to_floor

    return str(_clamp_sandbox_mode_to_floor(mode, floor))


def slot_floor(slot: Any) -> str:
    """*slot*'s floor, or ``""``."""
    value = getattr(slot, META_KEY, "")
    return value if isinstance(value, str) else ""


async def stamp_slot(state: Any, slot: Any, floor: str, session_key: str) -> None:
    """Persist the raised floor before publishing it; a failed write leaves it untouched."""
    if not floor:
        return
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.slot_persistence import metadata_codec

    log = state.conversation_log
    if log is None:
        raise OSError("Could not save the chat's sandbox floor")
    history_key = slot_history_key(slot)
    raised = strictest(slot_floor(slot), floor)
    # A message-less newborn needs a complete birth line; an existing transcript
    # needs only its floor changed, never its rows or other saved settings.
    fields = metadata_codec.encode(
        slot,
        folds=metadata_codec.SaveFolds(
            memory_mode=slot.memory_mode, created_at=slot.created_at, tab_id=slot._tab_id
        ),
    )

    def guard(meta: dict) -> bool:
        if (
            state.get_slot(slot.key) is not slot
            or slot_history_key(slot) != history_key
            or log.delete_in_flight(history_key)
        ):
            return False
        if meta:
            fields.clear()
        fields[META_KEY] = strictest(raised, restored(meta.get(META_KEY)))
        return True

    async def commit() -> None:
        if not await asyncio.to_thread(
            log.update_metadata_if, history_key, fields, guard, require_write=True
        ):
            raise OSError("Could not save the chat's sandbox floor")
        if state.get_slot(slot.key) is not slot or slot_history_key(slot) != history_key:
            raise OSError("The chat changed while saving its sandbox floor")
        # A concurrent raise may have completed while this write awaited its worker.
        setattr(slot, META_KEY, strictest(slot_floor(slot), fields[META_KEY]))
        note_floor(session_key, slot_floor(slot))

    # Cancellation cannot strand a committed floor without its in-memory publication.
    await run_to_completion(commit())


async def stamp_slot_error(
    state: Any, slot: Any, floor: str, session_key: str
) -> dict[str, str] | None:
    """The create route's error body when a floor cannot be saved, otherwise ``None``."""
    try:
        await stamp_slot(state, slot, floor, session_key)
    except Exception:
        logging.getLogger(__name__).warning(
            "Could not save the chat's sandbox floor", exc_info=True
        )
        return {
            "error": "Could not save the chat's sandbox floor. Try again.",
            "code": SANDBOX_FLOOR_UNPERSISTED,
        }
    return None


def restored(value: object) -> str:
    """The floor a metadata line carries; a value that raises no tier carries none."""
    if not isinstance(value, str) or tier_name(value) != value:
        return ""
    return "" if value == _scale()[0] else value


def restore_slot_floor(slot: Any, meta: Mapping[str, Any]) -> None:
    """Restore a saved floor without lowering a live one, then note it under the final key."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    setattr(slot, META_KEY, strictest(slot_floor(slot), restored(meta.get(META_KEY))))
    note_floor(effective_session_key(slot), slot_floor(slot))


def slot_sandbox_status(state: Any, slot: Any, session_key: str) -> dict[str, str]:
    """``sandbox_floor`` and ``sandbox_level`` of *slot*, read in memory (seam level 104).

    ``sandbox_level`` is the tier the chat's next turn starts at, as a tier name: the
    strictest of its live session's spawn tier (when one is live), the gateway's
    ``agent.sandbox`` and the floor, since a live session looser than the other two is
    recycled at the next claim. A governed ``sandbox.min_level``, and
    ``agent.harness_sandbox`` for an enforced harness, can raise it further at the wrap,
    never lower it. ``""`` only when none of the three reads as a tier.
    """
    sessions = getattr(state, "sessions", None)
    get_provider = getattr(sessions, "get_provider", None)
    provider = get_provider(session_key) if callable(get_provider) else None
    cfg = getattr(sessions, "_cfg", None)
    gateway = getattr(getattr(cfg, "agent", None), "sandbox", None)
    if not isinstance(gateway, str):
        from kiro_crew.sandbox_tiers import _SANDBOX_MODE_FALLBACK

        gateway = _SANDBOX_MODE_FALLBACK
    floor = slot_floor(slot)
    live = getattr(provider, "sandbox_mode", None) if provider is not None else None
    return {
        "sandbox_floor": floor,
        "sandbox_level": strictest(live, gateway, floor, floor_for(session_key)),
    }


__all__ = [
    "META_KEY",
    "SANDBOX_FLOOR_UNPERSISTED",
    "SANDBOX_LOOSER_THAN_GATEWAY",
    "UNKNOWN_SANDBOX",
    "SandboxFloorRefused",
    "floor_for",
    "forget_floor",
    "inherit_floor",
    "judged_floor",
    "note_floor",
    "restore_slot_floor",
    "restored",
    "session_tier",
    "slot_floor",
    "slot_sandbox_status",
    "stamp_slot",
    "stamp_slot_error",
    "strictest",
    "tier_name",
]
