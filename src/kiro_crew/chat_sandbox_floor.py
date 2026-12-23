"""Raise-only chat sandbox floors, stored outside agent-writable transcripts.

The gateway owns ``vouched-executions/*.floor.json`` independently of execution
vouches. Every session start restores its record and the records of slots that
run on that key. Restore copies a stricter source floor into the target record.
The history delete routes retire unowned records inside their deletion window.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import weakref
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"

_FLOORS: dict[str, str] = {}
_PARENTS: dict[str, str] = {}
_STATES: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()
_OPENING: Counter[str] = Counter()
_OPEN_CLAIMS: dict[str, object] = {}
_WRITE_LOCK = threading.RLock()
_CACHE_LOCK = threading.RLock()
logger = logging.getLogger(__name__)


class SandboxFloorRefused(ValueError):
    """An unknown floor or one looser than the gateway's ``agent.sandbox``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _scale() -> tuple[str, ...]:
    from kiro_crew.platform.governance import _ORDINAL_SCALES

    return tuple(_ORDINAL_SCALES["sandbox"])


def tier_name(mode: object) -> str:
    """A tier name, with ``auto`` read as ``standard``; unknown values read as empty."""
    from kiro_crew.sandbox_tiers import _SANDBOX_MODE_ALIASES

    if not isinstance(mode, str):
        return ""
    name = _SANDBOX_MODE_ALIASES.get(mode, mode)
    return name if name in _scale() else ""


def strictest(*modes: object) -> str:
    """The strictest known tier of *modes*, or empty when none is known."""
    names = [name for name in map(tier_name, modes) if name]
    return max(names, key=_scale().index) if names else ""


def judged_floor(value: object, gateway_mode: str) -> str:
    """Validate an app's request against the gateway; an omitted floor raises nothing."""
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
    from kiro_crew.history_files import transcript_stem
    from kiro_crew.messaging.link import canonical_key

    return transcript_stem(canonical_key(session_key))


def floor_path(session_key: str) -> Path:
    """One record for every spelling of the same session key, separate from its vouch."""
    from kiro_crew._durable_vouch import DURABLE_VOUCH_DIR_NAME
    from kiro_crew.config.paths import data_home

    digest = hashlib.sha256(_key(session_key).encode("utf-8")).hexdigest()
    return data_home() / DURABLE_VOUCH_DIR_NAME / f"{digest}.floor.json"


def read_floor(session_key: str) -> str:
    """Read a durable floor. Only absence means none; any other failure raises OSError."""
    try:
        raw = json.loads(floor_path(session_key).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if floor_path(session_key).is_symlink():
            raise OSError(f"Cannot read the sandbox floor for {session_key!r}") from exc
        return ""
    except (OSError, ValueError, RecursionError) as exc:
        raise OSError(f"Cannot read the sandbox floor for {session_key!r}") from exc
    if (
        not isinstance(raw, dict)
        or raw.get("session_key") != _key(session_key)
        or not isinstance(raw.get("floor"), str)
        or not raw["floor"]
        or tier_name(raw["floor"]) != raw["floor"]
    ):
        raise OSError(f"Invalid sandbox floor record for {session_key!r}")
    return str(raw["floor"])


def _cache_floor(key: str, floor: str) -> None:
    with _CACHE_LOCK:
        raised = strictest(_FLOORS.get(key, ""), floor)
        if raised:
            _FLOORS[key] = raised


def warm_saved_floors() -> None:
    """Read valid records before boot restores slots. Blocking; starts recheck bad records."""
    with _WRITE_LOCK:
        for path in floor_path("").parent.glob("*.floor.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                key = raw.get("session_key") if isinstance(raw, dict) else None
                if not isinstance(key, str) or _key(key) != key or floor_path(key) != path:
                    raise ValueError("sandbox floor key does not match its file")
                _cache_floor(key, read_floor(key))
            except (OSError, ValueError, RecursionError):
                logger.warning("Cannot warm sandbox floor %s", path, exc_info=True)


def save_floor(session_key: str, floor: str, sources: Iterable[str] = ()) -> str:
    """Stage every changed record before publishing and refreshing the cache. Blocking.

    A publish failure keeps stricter records already replaced and caches what disk holds.
    """
    from kiro_crew import atomic_write, platform_compat

    keys = tuple(dict.fromkeys(_key(k) for k in (session_key, *sources) if k))
    with _WRITE_LOCK:
        saved = {key: read_floor(key) for key in keys}
        raised = strictest(floor, *saved.values())
        paths = {key: floor_path(key) for key in keys}
        # The lock serializes these names; a later save also removes crash leftovers.
        staged = {key: path.with_suffix(".json.stage") for key, path in paths.items()}
        try:
            for key, path in paths.items():
                if raised != saved[key]:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    platform_compat.restrict_dir_to_owner(path.parent)
                    atomic_write.atomic_write(
                        staged[key], json.dumps({"session_key": key, "floor": raised}), fsync=True
                    )
            try:
                for key, path in paths.items():
                    if raised != saved[key]:
                        atomic_write.publish_replacement(str(staged[key]), path)
                        atomic_write.fsync_dir(path.parent)
            except OSError:
                for key in keys:
                    _cache_floor(key, read_floor(key))
                raise
            # After the writes, so a floor a link already noted never reads as none meanwhile.
            for key in keys:
                _cache_floor(key, raised)
            with _CACHE_LOCK:
                raised = strictest(raised, *(_FLOORS.get(key, "") for key in keys))
                if raised:
                    _FLOORS.update(dict.fromkeys(keys, raised))
                return raised
        finally:
            for stage in staged.values():
                atomic_write.discard_replacement(str(stage))


def note_floor(session_key: str, floor: str) -> None:
    """Publish a committed or inherited floor without lowering a live one."""
    if session_key and tier_name(floor):
        _cache_floor(_key(session_key), floor)


def floor_for(session_key: str | None) -> str:
    """The strictest floor on the live inheritance chain, without IO."""
    key, floor = _key(session_key) if session_key else "", ""
    seen: set[str] = set()
    while key and key not in seen:
        seen.add(key)
        floor = strictest(floor, _FLOORS.get(key, ""))
        key = _PARENTS.get(key, "")
    return floor


def _slot_keys(slot: Any) -> tuple[str, ...]:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key, slot_history_key

    return tuple(
        map(_key, (f"dashboard:{slot.key}", effective_session_key(slot), slot_history_key(slot)))
    )


def bind_slot(state: Any, slot: Any) -> None:
    """Remember the live slot directory; link changes need no file IO on the loop."""
    _STATES[id(state)] = state
    note_floor(_slot_keys(slot)[1], slot_floor(slot))


def _sources(session_key: str) -> set[str]:
    key = _key(session_key)
    sources = {key}
    for state in list(_STATES.values()):
        for slot in tuple(state._slots.values()):
            keys = _slot_keys(slot)
            if keys[1] == key:
                sources.update(keys)
    return sources


@contextmanager
def opening(state: Any, keys: Iterable[str]) -> Iterator[None]:
    """Reserve an open's keys through durable write and no-yield publication."""
    _STATES[id(state)] = state
    held = {_key(key) for key in keys}
    _OPENING.update(held)
    try:
        yield
    finally:
        for key in held:
            _OPENING[key] -= 1
            if not _OPENING[key]:
                del _OPENING[key]


async def restore_saved_floor(session_key: str) -> None:
    """Refresh the chat's cache from disk and persist a stricter bound source on its key."""
    if not session_key or session_key.startswith("subagent:"):
        return
    from kiro_crew.memory_stores import UnknownMemoryStore

    sources = _sources(session_key)

    def restore() -> None:
        with _WRITE_LOCK:
            saved = {key: read_floor(key) for key in sources}
            for key in sources - {_key(session_key)}:
                _cache_floor(key, saved[key])
            save_floor(session_key, strictest(*saved.values()))

    while True:
        try:
            await asyncio.to_thread(restore)
        except OSError as exc:
            raise UnknownMemoryStore(f"{exc}; the session was not started") from exc
        current = _sources(session_key)
        if current.issubset(sources):
            return
        sources.update(current)


def inherit_floor(child_key: str, parent_key: str | None) -> None:
    """Keep a parent's floor and follow its later raises, in memory only."""
    note_floor(child_key, floor_for(parent_key))
    if child_key.startswith("subagent:") and parent_key:
        child, parent = _key(child_key), _key(parent_key)
        if child != parent:
            _PARENTS[child] = parent


def session_tier(mode: str, session_key: str | None) -> str:
    """Raise a factory's requested tier to the session's floor."""
    floor = floor_for(session_key)
    if not floor:
        return mode
    from kiro_crew.sandbox_tiers import _clamp_sandbox_mode_to_floor

    return str(_clamp_sandbox_mode_to_floor(mode, floor))


def applied_tier(runtime: Any) -> str:
    """The live process's recorded tier, or empty when unknown or unreadable.

    The launch already clamped this record to every applicable floor. Reading
    policy again here would do IO on the loop and rejudge an existing process.
    """
    try:
        return tier_name(getattr(runtime, "sandbox_level", ""))
    except Exception:
        return ""


def applied_tier_meets(runtime: Any, required: str | None) -> bool:
    """Whether the recorded applied tier is known and sufficient."""
    from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened

    applied = applied_tier(runtime)
    return bool(applied) and not sandbox_tier_tightened(applied, required)


def runtime_needs_restart(runtime: Any, required: str | None) -> bool:
    """A looser request needs replacement unless the live process already meets the tier.

    With no sufficient applied record, keep the requested-mode decision. An
    operator allowing an unwrapped spawn must not acquire a new refusal here.
    """
    from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened

    return sandbox_tier_tightened(
        getattr(runtime, "sandbox_mode", None), required
    ) and not applied_tier_meets(runtime, required)


def below_floor(runtime: Any, session_key: str | None) -> bool:
    """Whether the chat's floor requires a restart of this process."""
    floor = floor_for(session_key)
    return bool(floor) and runtime_needs_restart(runtime, floor)


def slot_floor(slot: Any) -> str:
    """The known floor of the slot and its current session and transcript, without IO."""
    return strictest(*(floor_for(key) for key in _slot_keys(slot)))


def forget_floor(session_key: str, *, live_keys: Iterable[str]) -> None:
    """Drop only an unowned sub-agent's in-memory inheritance."""
    key = _key(session_key)
    if session_key.startswith("subagent:") and all(_key(live) != key for live in live_keys):
        floor = floor_for(key)
        parent = _PARENTS.pop(key, "")
        for child, source in tuple(_PARENTS.items()):
            if source == key:
                # A surviving child keeps the floor and follows later ancestor raises.
                note_floor(child, floor)
                _PARENTS[child] = parent
        _FLOORS.pop(key, None)


def _unlink_floor(key: str, *, expected: str | None = None) -> None:
    with _WRITE_LOCK:
        try:
            floor_path(key).unlink(missing_ok=True)
            with _CACHE_LOCK:
                if expected is None or _FLOORS.get(key) == expected:
                    _FLOORS.pop(key, None)
        except OSError:
            logger.warning("Cannot retire sandbox floor %r", key, exc_info=True)


def discard_open_floors(slot: Any, records: dict[str, str], claim: object) -> None:
    """Undo only this refused open's unchanged, unshared writes. Blocking."""
    with _WRITE_LOCK:
        try:
            sources = set(_slot_keys(slot))
            for key in (*sources, *records):
                sources |= _sources(key)
            other_sources = sources - records.keys()
            if any(read_floor(k) for k in other_sources):
                return
            for key, floor in records.items():
                if _OPEN_CLAIMS.get(key) is not claim or read_floor(key) != floor:
                    continue
                with _CACHE_LOCK:
                    if any(_FLOORS.get(k) for k in other_sources):
                        return
                    if _FLOORS.get(key, "") not in {"", floor}:
                        continue
                _unlink_floor(key, expected=floor)
        except OSError:
            logger.warning("Cannot retire sandbox floor for refused open", exc_info=True)


def forget_open_claims(keys: Iterable[str], claim: object) -> None:
    """Release a finished open's claims without discarding another open's. Blocking."""
    with _WRITE_LOCK:
        for key in keys:
            if _OPEN_CLAIMS.get(key) is claim:
                del _OPEN_CLAIMS[key]


async def retire_floors(state: Any, session_keys: Iterable[str]) -> None:
    """Retire unowned records off-loop; fence each key until its unlink finishes."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    log = state.conversation_log
    if log is None:
        return

    async def retire() -> None:
        for key in {_key(k) for k in session_keys if k}:
            # The slot's own key may differ from the route's transcript key.
            with log.delete_in_flight_window(key):
                live = {_key(k) for k in state.sessions.session_keys()} if state.sessions else set()
                for slot in tuple(state._slots.values()):
                    live.update(_slot_keys(slot))
                if key not in live and not _OPENING[key]:
                    await asyncio.to_thread(_unlink_floor, key)

    await run_to_completion(retire())


def slot_sandbox_status(state: Any, session_key: str) -> dict[str, str]:
    """The live process's launch record, with no IO."""
    sessions = getattr(state, "sessions", None)
    provider = sessions.get_provider(session_key) if sessions else None
    level = getattr(provider, "sandbox_level", "")
    return {"sandbox_level": level if isinstance(level, str) else ""}
