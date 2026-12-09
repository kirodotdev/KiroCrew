"""Owner grant for Perpetual mode: one crewmate's own loop runs with no caps.

The loop store (``autonudge.json``) is agent-writable, so a loop whose cycle cap
and time cap both read zero proves nothing about who removed them. Perpetual mode
is therefore a record the agent cannot forge, in its own directory that every
sandbox mode mounts read-only and the file-tool gate refuses to write: only gateway
code answering the owner's switch writes it. A sandboxed process may read it; it
holds no secret.

One flat JSON object ``{loop_id: {"slot_key", "state", "ts", "caps"}}``. A grant is made
in two steps so a failure between them leaves the loop quiet, never uncapped and
unowned:

1. ``pending``: written BEFORE the caps are removed. A pending entry blocks every
   wake of its loop (:func:`blocks_wake`), so a crash or a failed commit cannot
   leave a loop running on a half-made grant.
2. ``on``: written AFTER the loop is durably active with both caps at zero.

:func:`state_of` answers ``on`` only for a committed entry on the same slot.
Every reader is TOTAL: a missing, unreadable or malformed record reads as "not
granted", and :func:`blocks_wake` reports ``unreadable`` separately so the caller
can refuse a loop that LOOKS perpetual while the record cannot confirm it.
Writers refuse to rewrite a record they could not open, so one unreadable moment
cannot publish a file that holds only the new entry.

Blocking file IO throughout; async callers offload with ``asyncio.to_thread``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Iterator, Literal

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.paths import data_home
from kiro_crew.owner_only_files import owner_only_opener

logger = logging.getLogger(__name__)

#: The record's directory under the data home: mounted read-only in every sandbox mode
#: (``sandbox_leaves._CREW_READONLY_LEAVES``, pre-created and no-follow in
#: ``sandbox_precreate``) and write-refused at the file-tool gate
#: (``security.paths_lists._WRITE_PROTECTED_HOME_PATHS``).
PERPETUAL_DIR_LEAF = "perpetual-grants"
PERPETUAL_RECORD_NAME = "grants.json"
_LOCK_NAME = PERPETUAL_RECORD_NAME + ".lock"

GrantState = Literal["on", "pending", "off", "unreadable"]

_CAP_FIELDS = ("max_cycles", "max_runtime_secs")


def perpetual_record_path() -> Path:
    """Absolute path of the record, inside its own sealed directory."""
    return data_home() / PERPETUAL_DIR_LEAF / PERPETUAL_RECORD_NAME


@contextlib.contextmanager
def _record_lock() -> Iterator[None]:
    """Exclusive lock spanning one read-modify-write transaction."""
    path = perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.parent / _LOCK_NAME, "a+", encoding="utf-8", opener=owner_only_opener) as fh:
        with platform_compat.file_lock(fh.fileno(), exclusive=True):
            yield


def _read_record() -> dict[str, dict[str, Any]]:
    """Return the entries; ``{}`` when absent. ``OSError``/``ValueError`` when unreadable."""
    try:
        raw = json.loads(read_bytes_with_retry(perpetual_record_path()).decode("utf-8"))
    except FileNotFoundError:
        return {}
    entries = raw.get("loops") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        raise ValueError("perpetual record has the wrong shape")
    return {
        str(loop_id): entry
        for loop_id, entry in entries.items()
        if isinstance(entry, dict) and isinstance(entry.get("slot_key"), str)
    }


def _write_record(entries: dict[str, dict[str, Any]]) -> None:
    path = perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        platform_compat.restrict_dir_to_owner(path.parent)
    atomic_write(
        path,
        json.dumps({"version": 1, "loops": entries}, ensure_ascii=False, sort_keys=True),
        fsync=True,
    )


def begin_grant(loop_id: str, slot_key: str, *, caps: dict[str, int] | None = None) -> None:
    """Write a ``pending`` entry for *loop_id*. Raises ``OSError``/``ValueError`` on failure.

    *caps* are the loop's bounds before the switch removes them
    (``{"max_cycles": ..., "max_runtime_secs": ...}``); turning the switch off puts
    them back (:func:`caps_to_restore`). A record that cannot be read is left
    untouched and the error propagates, so the caller leaves the loop capped.
    """
    entry: dict[str, Any] = {"slot_key": str(slot_key), "state": "pending", "ts": time.time()}
    if caps is not None:
        entry["caps"] = {name: int(caps.get(name, 0) or 0) for name in _CAP_FIELDS}
    with _record_lock():
        entries = _read_record()
        entries[str(loop_id)] = entry
        _write_record(entries)


def commit_grant(loop_id: str, slot_key: str) -> None:
    """Turn the ``pending`` entry of *loop_id* on *slot_key* into ``on``.

    Raises ``OSError``/``ValueError`` when the record cannot be read or written, and
    ``LookupError`` when no pending entry for this slot exists.
    """
    with _record_lock():
        entries = _read_record()
        entry = entries.get(str(loop_id))
        if (
            entry is None
            or entry.get("slot_key") != str(slot_key)
            or entry.get("state") != "pending"
        ):
            raise LookupError(f"no pending perpetual grant for {loop_id}")
        entries[str(loop_id)] = {**entry, "state": "on", "ts": time.time()}
        _write_record(entries)


def entry_of(loop_id: str) -> dict[str, Any] | None:
    """The raw entry of *loop_id*, or ``None``. Raises when the record cannot be read."""
    entry = _read_record().get(str(loop_id))
    return dict(entry) if entry is not None else None


def restore_entry(loop_id: str, entry: dict[str, Any] | None) -> None:
    """Put back the entry :func:`entry_of` read before a change, or drop it for ``None``.

    Raises when the record cannot be read or written.
    """
    with _record_lock():
        entries = _read_record()
        if entry is None:
            entries.pop(str(loop_id), None)
        else:
            entries[str(loop_id)] = entry
        _write_record(entries)


def caps_to_restore(entry: dict[str, Any] | None) -> dict[str, int]:
    """The bounds a loop gets back when the switch turns off.

    The caps the entry saved before ON, when they hold at least one bound.
    Otherwise (no entry, no saved caps, or a loop that had none) the operator's
    runtime ceiling, so a loop leaving Perpetual mode is never left with no cap: a
    later Resume runs it bounded, as every other surface describes it.
    """
    from kiro_crew.autonudge_service.model import _positive_number
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    saved = entry.get("caps") if isinstance(entry, dict) else None
    ceiling = runtime_ceiling_secs()
    if isinstance(saved, dict):
        caps = {name: int(_positive_number(saved.get(name))) for name in _CAP_FIELDS}
        # A ceiling the operator lowered since ON still bounds the restored budget, so
        # the pause that carries it is never refused for asking more than allowed.
        caps["max_runtime_secs"] = min(caps["max_runtime_secs"], ceiling)
        if any(caps.values()):
            return caps
    return {"max_cycles": 0, "max_runtime_secs": ceiling}


def revoke_grant(loop_id: str) -> None:
    """Drop *loop_id*. Raises on a record that cannot be read, so a revoke is never silent."""
    with _record_lock():
        entries = _read_record()
        if str(loop_id) in entries:
            del entries[str(loop_id)]
            _write_record(entries)


def forget_grant(loop_id: str) -> None:
    """Best-effort :func:`revoke_grant` for a loop leaving the store; never raises."""
    try:
        revoke_grant(loop_id)
    except (OSError, ValueError):
        logger.warning("could not revoke perpetual grant for %s", loop_id, exc_info=True)


def state_of(loop_id: str, slot_key: str) -> GrantState:
    """``on`` for a committed grant on this slot, ``pending`` for a half-made one.

    ``unreadable`` when the record cannot be read; ``off`` for everything else,
    including an entry that names another slot.
    """
    try:
        entry = _read_record().get(str(loop_id))
    except (OSError, ValueError):
        logger.warning("perpetual record unreadable; reading as not granted", exc_info=True)
        return "unreadable"
    if entry is None or entry.get("slot_key") != str(slot_key):
        return "off"
    return (
        "pending"
        if entry.get("state") == "pending"
        else ("on" if entry.get("state") == "on" else "off")
    )


def is_uncapped(loop: Any) -> bool:
    """Whether *loop* has neither a cycle cap nor an elapsed-time cap.

    Total, like the service's own bound reads: the loop store is agent-writable, so
    a bound that is not a finite positive number reads as no cap and never raises.
    """
    from kiro_crew.autonudge_service.model import LOOP_BOUND_FIELDS, _positive_number

    return not any(_positive_number(getattr(loop, name, 0)) for name in LOOP_BOUND_FIELDS)


def blocks_wake(loop_id: str, slot_key: str, *, uncapped: bool) -> bool:
    """Whether the fire path must refuse a wake of this loop.

    A pending grant always blocks. An unreadable record blocks a loop that is
    uncapped (both caps zero), because that is the only shape the record could be
    vouching for; a capped loop never needed the record.
    """
    state = state_of(loop_id, slot_key)
    return state == "pending" or (state == "unreadable" and uncapped)
