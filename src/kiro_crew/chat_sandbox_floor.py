"""A chat's sandbox floor: an app opens its chat at a stricter tier than the gateway's.

``ChatSlotSDK.open(sandbox=...)`` (seam level 105) stamps a floor on a chat. Every session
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
noted here under the session key the chat's turns run on. Every cold start of a key with no
noted floor reads it back from the line (:func:`restore_saved_floor`), so a chat reopened by
any route starts at its floor. A slot rebuilt from its line carries it before any session
starts, for status and saves (``metadata_codec``). The channel surfacer also restores it
from the adopted transcript, since an unbound channel slot runs on a dashboard key. A
link that moves the chat onto another session takes it along (``bind_transcript``). The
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
from collections.abc import Iterable, Mapping
from typing import Any

#: The slot attribute and the metadata-line key that carry a chat's floor.
META_KEY = "sandbox_floor"

#: Floor refusal error codes.
UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"

#: Every chat's floor, by session key without its ``dashboard`` layer prefix. Noted at birth,
#: when a session start or a slot rebuild reads the saved line, at each later link, and for a
#: dedicated sub-agent process from its parent's. The provider factory reads it with no file
#: read. An entry is only raised while its chat lives. It is retired, once no live slot or
#: runtime owns its key, by a confirmed permanent deletion, by a sub-agent run's teardown,
#: and by the mint of a new slot under the name.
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


def forget_unowned_floor(state: Any, session_key: str) -> None:
    """Retire *session_key*'s floor unless a slot or runtime of *state* still owns the key.

    A confirmed permanent deletion calls it, and so does every slot mint: the entry an
    earlier chat of the name left is not the new slot's, and a saved floor comes back from
    the line at the session start. Synchronous, so nothing can take the key in between.
    """
    if not floor_for(session_key):
        return
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    slots = [effective_session_key(slot) for slot in state._slots.values()]
    sessions = state.sessions.session_keys() if state.sessions else ()
    forget_floor(session_key, live_keys=(*slots, *sessions))


def inherit_floor(child_key: str, parent_key: str | None) -> None:
    """Give a sub-agent's own session *child_key* the floor of the chat that spawned it."""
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
    """*slot*'s floor, or ``""``: its own, or the one a session start noted for its key."""
    key = getattr(slot, "key", "")
    noted = floor_for(key) if isinstance(key, str) else ""
    return strictest(getattr(slot, META_KEY, ""), noted)


def _read_saved_floor(session_key: str) -> tuple[str, str]:
    """The floor on *session_key*'s saved line and the line's ``METADATA_LINE_*`` state. Blocking.

    Only this key's line is its own. A channel-shaped dashboard name proves no
    provenance; a builder adopting a channel transcript restores its floor on the slot.
    """
    from kiro_crew.execution_context import _session_record_state

    line, line_state = _session_record_state(session_key)
    return restored(line.get(META_KEY)), line_state


async def restore_saved_floor(session_key: str) -> None:
    """Note the floor saved on *session_key*'s line, before a process starts for the key.

    THE restore point: every cold start of a chat awaits it
    (``session_allocation_parts.get_or_create``), so a chat keeps its floor whichever
    route reopened it. A key with a noted floor costs nothing; any other costs one
    metadata-line read off the event loop. No line, or a line with no floor, notes nothing.

    A line that exists and cannot be read, for now or because it is damaged, raises the
    refusal the start's own record read raises for it (``read_session_execution``): the
    floor it held is unknowable, so nothing starts in the chat's place.
    """
    if not isinstance(session_key, str) or not session_key or floor_for(session_key):
        return
    from kiro_crew.execution_context import _unavailable, _unreadable_reason_for
    from kiro_crew.history_metadata_line import METADATA_LINE_READABLE

    floor, line_state = await asyncio.to_thread(_read_saved_floor, session_key)
    if line_state != METADATA_LINE_READABLE:
        raise _unavailable(_unreadable_reason_for(line_state))
    note_floor(session_key, floor)


def stamp_newborn(slot: Any, floor: str) -> None:
    """Birth a floor with its slot; the create's owning transaction persists it."""
    if floor:
        restore_slot_floor(slot, {META_KEY: floor})
        slot._dirty = True


async def stamp_slot(state: Any, slot: Any, floor: str, session_key: str) -> None:
    """Raise a readable line before publishing; a line-less chat stays memory-owned.

    Readability is judged under the writer's lock, before its corrupt-line repair can
    discard an unknowable floor. A corrupt or transient read refuses without a write.
    """
    if not floor:
        return
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.execution_context import _unreadable_reason_for
    from kiro_crew.history_metadata_line import METADATA_LINE_READABLE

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
        # The writer may pass a synthetic record for damaged bytes. Read fresh under
        # its lock: metadata_line_state takes no writer lock of its own.
        log._meta_cache.pop(history_key, None)
        line_state = log.metadata_line_state(history_key)
        if line_state != METADATA_LINE_READABLE:
            raise OSError(_unreadable_reason_for(line_state))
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
            # A transient read can refuse before guard runs. No write landed; this
            # read only chooses the reason, never authorizes a retry or publication.
            line_state = await asyncio.to_thread(log.metadata_line_state, history_key)
            if line_state != METADATA_LINE_READABLE:
                raise OSError(_unreadable_reason_for(line_state))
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


def slot_requested_tier(state: Any, slot: Any, session_key: str) -> str:
    """The tier this chat requests before the host wrap; ``""`` if not known.

    Use the factory's backend selector and harness floor, over the session manager's
    current config, never a config load. The selector reads held state on the event
    loop. Include the live spawn tier: a running process does not loosen when config
    does. The host verdict separately applies governance and enclosing confinement.
    """
    from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session

    sessions = getattr(state, "sessions", None)
    cfg = getattr(sessions, "_cfg", None)
    if sessions is None or cfg is None:
        return ""
    try:
        gateway = cfg.agent.sandbox
        backend = configured_backend_for_session(session_key, cfg)
        if not isinstance(gateway, str) or not isinstance(backend, str):
            return ""
        requested = session_tier(
            harness_sandbox_mode(backend, gateway, cfg.agent.harness_sandbox), session_key
        )
        provider = sessions.get_provider(session_key)
        live = getattr(provider, "sandbox_mode", None)
        return strictest(requested, slot_floor(slot), live)
    except Exception:
        # Missing config or an unstartable harness is unknown, never the gateway default.
        return ""


def slot_sandbox_status(state: Any, slot: Any, session_key: str) -> dict[str, str]:
    """The chat's requested floor and the confinement a new launch would apply (level 105).

    ``slot_requested_tier`` is also the SDK open's input to the host verdict.
    ``sandbox.cached_applied_sandbox_state`` reads the last known verdict without
    probing or loading config/profiles. ``sandbox_level`` is the tier a new launch
    would be confined at, ``"off"`` when unconfined, or ``""`` when not known yet or
    refused. Answers without blocking.
    """
    from kiro_crew.sandbox import cached_applied_sandbox_state

    floor = strictest(slot_floor(slot), floor_for(session_key))
    requested = slot_requested_tier(state, slot, session_key)
    try:
        applied = cached_applied_sandbox_state(requested) if requested else None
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
    "forget_unowned_floor",
    "inherit_floor",
    "judged_floor",
    "note_floor",
    "restore_saved_floor",
    "restore_slot_floor",
    "restored",
    "session_tier",
    "slot_floor",
    "slot_requested_tier",
    "slot_sandbox_status",
    "stamp_newborn",
    "stamp_slot",
    "strictest",
    "tier_name",
]
