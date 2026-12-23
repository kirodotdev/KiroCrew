"""Creation-time chat sandbox floors, stored outside agent-writable transcripts.

Records are immutable until the conversation is deleted. Starts restore their
own record and linked sources; a process that cannot meet the floor is refused,
never restarted by this module.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import weakref
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from kiro_crew.memory_stores import UnknownMemoryStore

UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"
SANDBOX_FLOOR_FIXED = "sandbox_floor_fixed"

_FLOORS: dict[str, str] = {}
_STATES: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()
_OPENING: Counter[str] = Counter()
# Every writer is in the one gateway process: ``GatewayLock`` refuses a second
# gateway on the same data home, whatever its port.
_WRITE_LOCK = threading.RLock()
_CACHE_LOCK = threading.RLock()
# One lock per chat, through the disk read, write and mint, so simultaneous SDK opens
# agree which one creates it. Weak, so an idle chat's lock goes with its last holder.
_OPEN_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
logger = logging.getLogger(__name__)


class SandboxFloorRefused(ValueError):
    """An invalid requested floor, or an attempt to change a chat's fixed floor."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ChatBelowSandboxFloor(UnknownMemoryStore):
    """The message cannot use this chat's existing process.

    An ``UnknownMemoryStore``: the start refusal the chat channels show as worded and
    never count as a runtime failure."""

    code = "chat_below_sandbox_floor"

    def __init__(self, floor: str) -> None:
        super().__init__(
            f"This chat needs sandbox level {floor}, but its running session has a looser one, "
            "so the message was not sent. Open a new chat."
        )
        self.floor = floor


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
    """Validate a new chat's requested floor; ``None`` asks for none."""
    if value is None:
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


def check_fixed_floor(saved: str, requested: str) -> None:
    """An existing chat only accepts requests already covered by its saved floor."""
    if strictest(saved, requested) != saved:
        raise SandboxFloorRefused(
            SANDBOX_FLOOR_FIXED,
            f"This chat's sandbox floor is fixed at {saved or 'none'}; "
            f"open a new chat to request sandbox level {requested}.",
        )


def _stem(session_key: str) -> str:
    from kiro_crew.history_files import transcript_stem
    from kiro_crew.messaging.link import canonical_key

    return transcript_stem(canonical_key(session_key))


def _key(session_key: str) -> str:
    """The floor identity: the transcript stem without its letter case.

    On a case-insensitive volume (the macOS and Windows defaults) two spellings name
    one transcript; folded on every volume, as ``live_case_alias_reason`` compares.
    """
    return _stem(session_key).casefold()


def floor_path(session_key: str) -> Path:
    """One record for every spelling of the same session key, separate from its vouch."""
    from kiro_crew._durable_vouch import DURABLE_VOUCH_DIR_NAME
    from kiro_crew.config.paths import data_home

    digest = hashlib.sha256(_key(session_key).encode("utf-8")).hexdigest()
    return data_home() / DURABLE_VOUCH_DIR_NAME / f"{digest}.floor.json"


def read_floor(session_key: str) -> str:
    """Read a durable floor. Only absence means none; any other failure raises OSError."""
    return _read_record(session_key)[1]


def other_spelling(session_key: str) -> bool:
    """Whether the saved record was made for this key in another letter case. Blocking."""
    return _read_record(session_key)[0] not in ("", _stem(session_key))


def saved_in_another_case(log: Any, session_key: str) -> bool:
    """Whether *log* holds a transcript of this key in another letter case. Blocking.

    A folder that exists and cannot be listed raises ``OSError``.
    """
    own, folded = f"{_stem(session_key)}.jsonl", f"{_key(session_key)}.jsonl"
    try:
        names = os.listdir(log._dir)
    except FileNotFoundError:
        return False
    return any(name != own and name.casefold() == folded for name in names)


def _read_record(session_key: str) -> tuple[str, str]:
    """The stem a record was made for, and its floor; two empty strings for no record."""
    try:
        raw = json.loads(floor_path(session_key).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if floor_path(session_key).is_symlink():
            raise OSError(f"Cannot read the sandbox floor for {session_key!r}") from exc
        return "", ""
    except (OSError, ValueError, RecursionError) as exc:
        raise OSError(f"Cannot read the sandbox floor for {session_key!r}") from exc
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("session_key"), str)
        or _key(raw["session_key"]) != _key(session_key)
        or not isinstance(raw.get("floor"), str)
        or not raw["floor"]
        or tier_name(raw["floor"]) != raw["floor"]
    ):
        raise OSError(f"Invalid sandbox floor record for {session_key!r}")
    return raw["session_key"], raw["floor"]


def _cache_floor(key: str, floor: str) -> None:
    with _CACHE_LOCK:
        raised = strictest(_FLOORS.get(key, ""), floor)
        if raised:
            _FLOORS[key] = raised


def warm_saved_floors() -> None:
    """Read valid records before boot restores slots. Blocking; starts recheck bad records."""
    for path in floor_path("").parent.glob("*.floor.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            key = raw.get("session_key") if isinstance(raw, dict) else None
            if not isinstance(key, str) or floor_path(key) != path:
                raise ValueError("sandbox floor key does not match its file")
            # Taken per record: every start waits for this lock.
            with _WRITE_LOCK:
                _cache_floor(_key(key), read_floor(key))
        except (OSError, ValueError, RecursionError):
            logger.warning("Cannot warm sandbox floor %s", path, exc_info=True)


def save_floor(
    session_key: str, floor: str, sources: Iterable[str] = (), *, cache: bool = True
) -> str:
    """Create one absent record, or check the existing immutable record. Blocking.

    Linked sources can seed an absent target, never overwrite one. Cache refresh
    follows a successful read/write, so a refused request changes nothing.
    """
    from kiro_crew import atomic_write, platform_compat

    key = _key(session_key)
    with _WRITE_LOCK:
        saved = read_floor(key)
        if saved:
            check_fixed_floor(saved, floor)
        else:
            saved = strictest(floor, *(read_floor(source) for source in sources))
            if saved:
                path = floor_path(key)
                path.parent.mkdir(parents=True, exist_ok=True)
                platform_compat.restrict_dir_to_owner(path.parent)
                atomic_write.atomic_write(
                    path,
                    json.dumps({"session_key": _stem(session_key), "floor": saved}),
                    fsync=True,
                )
                # The names too: a lost record would read as no floor.
                atomic_write.fsync_dir(path.parent)
                atomic_write.fsync_dir(path.parent.parent)
        if cache:
            _cache_floor(key, saved)
        return saved


def note_floor(session_key: str, floor: str) -> None:
    """Publish a saved or inherited floor without losing another linked source."""
    if session_key and tier_name(floor):
        _cache_floor(_key(session_key), floor)


def floor_for(session_key: str | None) -> str:
    """The cached floor for this process key, without IO or live parent traversal."""
    return _FLOORS.get(_key(session_key), "") if session_key else ""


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


def open_lock(session_key: str) -> asyncio.Lock:
    """The lock every SDK open of this chat takes, and every start's read of its floor."""
    return _OPEN_LOCKS.setdefault(_key(session_key), asyncio.Lock())


@contextmanager
def opening(state: Any, keys: Iterable[str]) -> Iterator[None]:
    """Reserve a creating open's keys through durable write and publication."""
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
    """Read the key and linked records, creating only an absent linked target."""
    if not session_key or session_key.startswith("subagent:"):
        return

    def read(sources: set[str]) -> dict[str, str]:
        with _WRITE_LOCK:
            saved = {key: read_floor(key) for key in sources}
            for key, floor in saved.items():
                _cache_floor(key, floor)
            return saved

    key = _key(session_key)
    try:
        async with open_lock(session_key):
            while True:
                sources = _sources(session_key)
                saved = await asyncio.to_thread(read, sources)
                if _sources(session_key) == sources:
                    break
            # Only the links that exist now count, not those of a slot that left the session.
            inherited = strictest(*saved.values())
            with _CACHE_LOCK:
                if inherited:
                    _FLOORS[key] = inherited
                else:
                    _FLOORS.pop(key, None)
            if inherited and not saved[key]:
                await asyncio.to_thread(save_floor, session_key, "", sources)
    except OSError as exc:
        raise UnknownMemoryStore(f"{exc}; the session was not started") from exc


def inherit_floor(child_key: str, parent_key: str | None) -> None:
    """Snapshot the parent's fixed floor when the child starts."""
    note_floor(child_key, floor_for(parent_key))


def session_tier(mode: str, session_key: str | None) -> str:
    """Raise a factory's requested tier to the session's floor."""
    floor = floor_for(session_key)
    if not floor:
        return mode
    from kiro_crew.sandbox_tiers import _clamp_sandbox_mode_to_floor

    return str(_clamp_sandbox_mode_to_floor(mode, floor))


def applied_tier(runtime: Any) -> str:
    """The live process's recorded tier, or empty when unknown or unreadable."""
    try:
        return tier_name(getattr(runtime, "sandbox_level", ""))
    except Exception:
        return ""


def refuse_below_floor(runtime: Any, session_key: str | None) -> None:
    """Refuse a too-loose process; never restart it or tighten the operator's opt-in.

    A process that asked for the floor passes even with no recorded tier: a host whose
    operator allows unsandboxed runs, or a gateway that itself runs in a looser sandbox.
    ``agent.sandbox: strict`` runs there too; ``status`` reports ``""`` and the app
    decides. It cannot follow a confined process, since ``sandbox_wrap.detect_backend``
    keeps a working backend for the gateway's life.
    """
    from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened

    floor = floor_for(session_key)
    applied = applied_tier(runtime)
    if floor and sandbox_tier_tightened(getattr(runtime, "sandbox_mode", None), floor):
        if not applied or sandbox_tier_tightened(applied, floor):
            raise ChatBelowSandboxFloor(floor)


def slot_floor(slot: Any) -> str:
    """The known floor of the slot and its current session and transcript, without IO."""
    return strictest(*(floor_for(key) for key in _slot_keys(slot)))


def forget_floor(session_key: str, *, live_keys: Iterable[str]) -> None:
    """Drop only a finished sub-agent's unowned in-memory floor."""
    key = _key(session_key)
    if session_key.startswith("subagent:") and all(_key(live) != key for live in live_keys):
        _FLOORS.pop(key, None)


def _unlink_floor(key: str, *, expected: str | None = None) -> None:
    from kiro_crew import atomic_write

    path = floor_path(key)
    with _WRITE_LOCK:
        try:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            else:
                atomic_write.fsync_dir(path.parent)
            with _CACHE_LOCK:
                if expected is None or _FLOORS.get(key) == expected:
                    _FLOORS.pop(key, None)
        except OSError:
            logger.warning("Cannot retire sandbox floor %r", key, exc_info=True)


def discard_open_floor(session_key: str, created: str) -> None:
    """Undo only the unchanged record this creating open wrote. Blocking."""
    with _WRITE_LOCK:
        if read_floor(session_key) == created:
            _unlink_floor(_key(session_key), expected=created)


async def retire_floors(state: Any, session_keys: Iterable[str]) -> None:
    """Retire unowned records off-loop; fence each key until its unlink finishes."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.history_files import transcript_lock_stems

    log = state.conversation_log
    if log is None:
        return

    def unlink(stem: str) -> None:
        # A Slack thread can have a second transcript under its older bare name.
        if any(log.has_log(name) for name in transcript_lock_stems(stem)):
            return
        damaged_and_shared = False
        try:
            other_spelling(stem)
        except OSError:
            # It names no chat, so another spelling's may be its own. Read before the
            # lock, which every start waits for.
            try:
                damaged_and_shared = saved_in_another_case(log, stem)
            except OSError:
                damaged_and_shared = True
        with _WRITE_LOCK:
            try:
                if other_spelling(stem):
                    return
            except OSError:
                if damaged_and_shared:
                    return
            _unlink_floor(_key(stem))

    async def retire() -> None:
        for stem in {_stem(k) for k in session_keys if k}:
            key = _key(stem)
            with log.delete_in_flight_window(stem):
                live = {_key(k) for k in state.sessions.session_keys()} if state.sessions else set()
                for slot in tuple(state._slots.values()):
                    live.update(_slot_keys(slot))
                if key not in live and not _OPENING[key]:
                    await asyncio.to_thread(unlink, stem)

    await run_to_completion(retire())


def slot_sandbox_status(state: Any, session_key: str) -> dict[str, str]:
    """The live process's launch record, with no IO."""
    sessions = getattr(state, "sessions", None)
    provider = sessions.get_provider(session_key) if sessions else None
    level = getattr(provider, "sandbox_level", "")
    return {"sandbox_level": level if isinstance(level, str) else ""}
