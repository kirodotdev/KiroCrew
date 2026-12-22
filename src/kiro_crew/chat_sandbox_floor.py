"""A chat's sandbox floor: an app opens its chat at a stricter tier than the gateway's.

``ChatSlotSDK.open(sandbox=...)`` (seam level 104) stamps a floor on a chat. Every session
the chat's key starts requests the stricter of the tier the gateway would start it at
(``agent.sandbox``, raised by ``agent.harness_sandbox``) and the floor, so a floor only ever
tightens. The order is governance's own ``sandbox`` scale (``off < standard < cc < strict``,
``auto`` read as ``standard``), the one ``sandbox.min_level`` clamps on
(``sandbox_tiers``); nothing here re-encodes it, and a governed floor still raises the tier
at the wrap.

A floor the order does not know is refused, and so is one looser than the gateway's
``agent.sandbox`` (:class:`SandboxFloorRefused`). A chat asked for a floor again keeps
the stricter of the two: a floor is raised, never lowered.

The floor sticks to the chat. It rides the slot's metadata line (:data:`META_KEY`) and is
noted here under the session key the chat's turns run on: at birth, at each restore once
the slot's link is read, and whenever a link moves the chat onto another session. A path
that mints a slot by a caller's name reads the name's saved line first
(:func:`saved_line_for_mint`) and restores the newborn from it (:func:`restore_slot_floor`),
so a chat reopened by name keeps its floor; a line that cannot be read mints nothing. The
provider factory reads it here for every start of the key, whoever asks for it: a turn,
an eager spawn, a reset or hard-stop respawn, a compaction restart, a model swap. A live
session spawned looser than the floor is recycled at its next claim, as for a stricter
``agent.sandbox`` (``eviction._sandbox_tightened``); a pooled child, spawned with no key,
is never handed to a key with a floor; a dedicated sub-agent process of the chat takes
the chat's floor (:func:`inherit_floor`) until its run's session is torn down. A later
looser ``agent.sandbox`` leaves the chat at its floor, and a stricter one tightens it as it
tightens every session. Status reads the cached host verdict without probing: permitted
unconfined launches report ``off``, and an unknown verdict reports ``""``.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any

#: The slot attribute and the metadata-line key that carry a chat's floor.
META_KEY = "sandbox_floor"

#: Floor refusal error codes.
UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"

#: Every chat's floor, by session key without its ``dashboard`` layer prefix. Noted under
#: the key a chat's turns run on: at birth, at each restore once its link is read, at each
#: later link, and for a dedicated sub-agent process from its parent's. The provider factory
#: reads it with no file read. An entry is only raised during the chat's lifetime. It is
#: retired, once no live slot or runtime owns its key, by a confirmed permanent deletion, by
#: a sub-agent run's teardown, and by a mint of a name whose earlier chat was never saved.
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
    """Retire an ended session's floor only when none of its key's aliases is still live."""
    key = _key(session_key)
    if all(_key(live) != key for live in live_keys):
        _FLOORS.pop(key, None)


def inherit_floor(child_key: str, parent_key: str | None, root_key: str | None = None) -> None:
    """Give a sub-agent's own session *child_key* the floor of the chat that spawned it.

    *root_key* is the chat its spawn tree started from: a parent that is itself a finished
    sub-agent has already had its entry retired.
    """
    note_floor(child_key, strictest(floor_for(parent_key), floor_for(root_key)))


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


async def saved_line_for_mint(state: Any, name: str, app: str = "") -> dict[str, Any] | None:
    """The metadata line a mint named *name* would reopen: ``{}`` for a new chat.

    ``None`` when a line is there and cannot be read: its floor is unknown, so the caller
    mints no slot rather than run the chat looser. *app* is the slot's owner; only a
    person's slot adopts a channel conversation from its name. The read runs off the loop.
    With no line, an entry left by an earlier chat of the name that closed unsaved is
    dropped here, unless a live slot or runtime owns the key: one noted after this read
    belongs to a newer chat and stays.
    """
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for, effective_session_key
    from kiro_crew.dashboard.state import _normalize_slot_key
    from kiro_crew.messaging.link import is_channel_session_key

    log = getattr(state, "conversation_log", None)
    if log is None:
        return {}
    key = _normalize_slot_key(name)
    if app or not is_channel_session_key(key):
        key = _history_key_for(key)
    try:
        meta, readable = await asyncio.to_thread(log.get_metadata_status, key)
    except Exception:
        logging.getLogger(__name__).warning("Could not read a chat's saved floor", exc_info=True)
        return None
    if not readable:
        return None
    if not meta and floor_for(key):
        slots = [effective_session_key(slot) for slot in state._slots.values()]
        forget_floor(key, live_keys=(*slots, *state.sessions.session_keys()))
    return dict(meta)


def unread_line_refusal() -> Any:
    """The retryable 503 for a named mint whose saved line could not be read."""
    from aiohttp import web

    return web.json_response(
        {
            "error": "Could not read the saved session. Try again.",
            "code": "history_unavailable",
        },
        status=503,
    )


def stamp_newborn(slot: Any, floor: str) -> None:
    """Birth a floor with its slot; the create's owning transaction persists it."""
    if floor:
        restore_slot_floor(slot, {META_KEY: floor})
        slot._dirty = True


async def stamp_slot(state: Any, slot: Any, floor: str, session_key: str) -> None:
    """Raise an existing line before publishing; a line-less chat stays memory-owned."""
    if not floor:
        return
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    log = state.conversation_log
    if log is None:
        stamp_newborn(slot, floor)
        return
    history_key = slot_history_key(slot)
    raised = strictest(slot_floor(slot), floor)
    fields: dict[str, str] = {}
    no_line = False

    def guard(meta: dict) -> bool:
        nonlocal no_line
        if (
            state.get_slot(slot.key) is not slot
            or slot_history_key(slot) != history_key
            or log.delete_in_flight(history_key)
        ):
            return False
        no_line = not meta
        if no_line:
            return False
        fields[META_KEY] = strictest(raised, restored(meta.get(META_KEY)))
        return True

    async def commit() -> None:
        written = await asyncio.to_thread(
            log.update_metadata_if, history_key, fields, guard, require_write=True
        )
        if not written and not no_line:
            raise OSError("Could not save the chat's sandbox floor")
        if state.get_slot(slot.key) is not slot or slot_history_key(slot) != history_key:
            raise OSError("The chat changed while saving its sandbox floor")
        # A concurrent raise may have completed while this write awaited its worker.
        setattr(slot, META_KEY, strictest(slot_floor(slot), fields.get(META_KEY, raised)))
        if no_line:
            slot._dirty = True
        note_floor(session_key, slot_floor(slot))

    # Cancellation cannot strand a committed floor without its in-memory publication.
    await run_to_completion(commit())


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
    """The chat's requested floor and the confinement a new launch would apply (level 104).

    The requested tier is the strictest of the live session's spawn tier, the gateway
    setting and the floor. ``sandbox.cached_applied_sandbox_state`` reads the last known
    verdict without probing or loading config/profiles. ``sandbox_level`` is the tier
    a new launch would be confined at, ``"off"`` when unconfined, or ``""`` when not
    known yet or refused. Answers without blocking.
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
    from kiro_crew.sandbox import cached_applied_sandbox_state

    requested = strictest(live, gateway, floor, floor_for(session_key))
    try:
        applied = cached_applied_sandbox_state(requested)
        level = ""
        if applied is not None:
            level = str(applied["tier"]) if applied["state"] == "enforced" else "off"
            if applied["state"] == "refused":
                level = ""
    except Exception:
        level = ""
    return {"sandbox_floor": floor, "sandbox_level": level}


__all__ = [
    "META_KEY",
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
    "saved_line_for_mint",
    "session_tier",
    "slot_floor",
    "slot_sandbox_status",
    "stamp_newborn",
    "stamp_slot",
    "strictest",
    "tier_name",
    "unread_line_refusal",
]
