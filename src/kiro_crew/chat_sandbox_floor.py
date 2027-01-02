"""Creation-time chat sandbox floors, stored outside agent-writable transcripts.

Records are immutable until the conversation is deleted. Every start reads its
chat's record; a process that cannot meet the floor is refused, never restarted
by this module. A chat with a record is never linked to another session, in either
direction (``link_refused``), so one record covers all of its turns.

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
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.memory_stores import UnknownMemoryStore

UNKNOWN_SANDBOX = "unknown_sandbox"
SANDBOX_LOOSER_THAN_GATEWAY = "sandbox_looser_than_gateway"
SANDBOX_FLOOR_FIXED = "sandbox_floor_fixed"

_FLOORS: dict[str, str] = {}
# Every writer is in the one gateway process: ``GatewayLock`` refuses a second
# gateway on the same data home, whatever its port.
_WRITE_LOCK = threading.RLock()
# One lock per chat in any letter case, through an SDK open's disk read, write and mint,
# a start's read and a deleted chat's retirement. Weak, so an idle chat's lock goes with
# its last holder.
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
        super().__init__(f"Open a new chat to send this. This one needs the {floor} sandbox.")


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

    return transcript_stem(session_key)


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


def present(path: Path) -> bool:
    """Whether *path* names anything, a dangling link included. Blocking.

    Only "not found" is absence; every other error raises ``OSError``. ``lexists``, and from
    Python 3.14 ``Path.exists``, answer ``False`` for a folder that may not be searched. A folder
    that is a dangling link, and on Windows one that is a file, say "not found" too, so
    the nearest name above has to be a real folder.
    """
    try:
        os.lstat(path)
    except FileNotFoundError as exc:
        above = next((folder for folder in path.parents if os.path.lexists(folder)), None)
        if above is not None and not os.path.isdir(above):
            raise OSError(f"Cannot look for {path.name!r}: {above} is not a folder") from exc
        return False
    return True


def has_transcript(log: Any, session_key: str) -> bool:
    """Whether *log* holds this key's own transcript. Blocking; ``OSError`` as :func:`present`."""
    return present(log._dir / f"{_stem(session_key)}.jsonl")


def read_floor(session_key: str) -> str:
    """Read a durable floor. Only absence means none; any other failure raises OSError."""
    return _read_record(session_key)[1]


def has_floor(session_key: str) -> bool:
    """Whether this chat has a floor record; ``True`` when it cannot tell. Blocking."""
    try:
        return present(floor_path(session_key))
    except OSError:
        return True


def link_refused(link: str, *chat_keys: str) -> bool:
    """Whether *link* may not be the session of the chat these keys name.

    True when either side has a floor record: a turn on a linked session runs in that
    session's process, which the chat's own record does not cover. A record that cannot
    be read counts. Raises ``OSError`` when it cannot tell, which stops the caller: an
    ordinary chat must not lose its link to a passing fault.
    """
    keys = {_key(key) for key in chat_keys}
    return keys != {_key(link)} and any(present(floor_path(key)) for key in (*keys, link))


def other_spelling(session_key: str) -> bool:
    """Whether the saved record was made for this key in another letter case. Blocking."""
    return _read_record(session_key)[0] not in ("", _stem(session_key))


def saved_in_another_case(log: Any, session_key: str) -> bool:
    """Whether *log* holds a transcript of this key in another letter case. Blocking.

    A folder that exists and cannot be listed raises ``OSError``.
    """
    own, folded = f"{_stem(session_key)}.jsonl", f"{_key(session_key)}.jsonl"
    names = os.listdir(log._dir) if present(log._dir) else ()
    return any(name != own and name.casefold() == folded for name in names)


def _read_record(session_key: str) -> tuple[str, str]:
    """The stem a record was made for, and its floor; two empty strings for no record."""
    path = floor_path(session_key)
    try:
        if not present(path):
            return "", ""
        raw = json.loads(path.read_text(encoding="utf-8"))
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


def save_floor(session_key: str, floor: str) -> str:
    """Create one absent record, or check the existing immutable record. Blocking.

    Only a creating ``open`` calls it, and caches the floor once its slot is minted.
    """
    from kiro_crew import atomic_write, platform_compat

    key = _key(session_key)
    with _WRITE_LOCK:
        saved = read_floor(key)
        if saved:
            check_fixed_floor(saved, floor)
        else:
            saved = floor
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
        return saved


def note_floor(session_key: str, floor: str) -> None:
    """Cache a saved or inherited floor, never below the one already cached."""
    if session_key and tier_name(floor):
        _FLOORS[_key(session_key)] = strictest(floor_for(session_key), floor)


def floor_for(session_key: str | None) -> str:
    """The cached floor for this process key, without IO or live parent traversal."""
    return _FLOORS.get(_key(session_key), "") if session_key else ""


def open_lock(session_key: str) -> asyncio.Lock:
    """The lock of every SDK open of this chat, start's read and retirement of its floor."""
    return _OPEN_LOCKS.setdefault(_key(session_key), asyncio.Lock())


async def restore_saved_floor(session_key: str) -> None:
    """Read the chat's record for a start, which an unreadable one refuses.

    Not as :class:`ChatBelowSandboxFloor`: the next read may succeed, so the refusal is the
    plain one, whose row keeps the unsent message for Resume.
    """
    if not session_key or session_key.startswith("subagent:"):
        return

    def read() -> str:
        with _WRITE_LOCK:
            return read_floor(session_key)

    try:
        async with open_lock(session_key):
            if runtime_fabric_on():
                from kiro_crew.turn_facts_fabric import ask, saved_floor  # noqa: PLC0415 -- on only

                saved = await ask(saved_floor, session_key)
            else:
                saved = await asyncio.to_thread(read)
            if saved:
                note_floor(session_key, saved)
            else:
                _FLOORS.pop(_key(session_key), None)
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


def forget_floor(session_key: str, *, live_keys: Iterable[str]) -> None:
    """Drop only a finished sub-agent's unowned in-memory floor."""
    key = _key(session_key)
    if session_key.startswith("subagent:") and all(_key(live) != key for live in live_keys):
        _FLOORS.pop(key, None)


def remove_floor(session_key: str) -> None:
    """Remove the chat's record. Blocking, under :func:`open_lock`; a failure keeps it."""
    from kiro_crew import atomic_write

    path = floor_path(session_key)
    with _WRITE_LOCK:
        try:
            if present(path):
                path.unlink()
                atomic_write.fsync_dir(path.parent)
        except OSError:
            logger.warning("Cannot retire sandbox floor %r", session_key, exc_info=True)
            return
        _FLOORS.pop(_key(session_key), None)


async def retire_floor(state: Any, session_key: str) -> None:
    """Remove a deleted chat's record, off-loop, under the chat's open lock."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    log = state.conversation_log
    if log is None:
        return

    def still_saved() -> bool:
        """Whether the chat the record was made for has a transcript.

        Asked by the record's own spelling: where a volume ignores letter case the
        delete of either spelling took that file, and elsewhere it is another chat's."""
        try:
            named = _read_record(session_key)[0]
        except OSError:
            # A damaged record names no chat, so another spelling's may be its own.
            if saved_in_another_case(log, session_key):
                return True
            named = ""
        return has_transcript(log, named or session_key)

    def remove() -> None:
        try:
            if still_saved():
                return
        except OSError:
            logger.warning("Cannot tell whether %r is still saved", session_key, exc_info=True)
            return
        remove_floor(session_key)

    async def retire() -> None:
        # Every spelling's open and start takes this lock, so none runs meanwhile.
        async with open_lock(session_key):
            live = {effective_session_key(slot) for slot in tuple(state._slots.values())}
            if state.sessions:
                live |= set(state.sessions.session_keys())
            if _key(session_key) not in map(_key, live):
                await asyncio.to_thread(remove)

    await run_to_completion(retire())


def slot_sandbox_status(state: Any, session_key: str) -> dict[str, str]:
    """The live process's launch record, with no IO."""
    sessions = getattr(state, "sessions", None)
    provider = sessions.get_provider(session_key) if sessions else None
    level = getattr(provider, "sandbox_level", "")
    return {"sandbox_level": level if isinstance(level, str) else ""}
