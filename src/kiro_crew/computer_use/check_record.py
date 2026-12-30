"""The desktop check's record: which desktops passed the built-in driver's check.

The owner's Run check on the built-in Linux and macOS drivers (the setup ``verify``
action) reads one permitted window's tree and measures one capture
(:mod:`desktop_check`).
This module keeps what came of it, so that setup's ``ready`` can mean a passed check
for this desktop on this version of Kiro Crew.

There is one entry per desktop and version. The desktop is an identity the platform
supplies as ``(name, value)`` pairs (on Linux the session route, the X server's
vendor, the display, the uid, the Wayland socket, the compositor's program name and
the desktop's name; on macOS the install that runs the check: whether the desktop
app hosts it, the interpreter's real path, the macOS major version and the app macOS
holds responsible for it, as a kind and a path; Windows supplies none and runs no
check). An entry whose identity has other fields than the platform names now, such
as a macOS entry recorded before the holder was part of it, never matches.
The version is Kiro Crew's own, so an upgrade asks for the check again. The map is
bounded: past :data:`MAX_ENTRIES` the oldest entry is dropped. An entry recorded
before its check ended says so (``waiting``: the macOS check's bound passed, or a
click found it still running), so setup can tell a check that waits on macOS from
one that failed. A failed entry keeps that an earlier check of the same desktop passed
(``once``): a repeat with no window open takes no pictures from the desktop agent
(:func:`ever_passed`).

The record is one JSON file, :data:`RECORD_FILE`, in the directory the caller names:
setup passes :func:`leaf_dir`, the data home's :data:`LEAF`. That leaf is READONLY
inside the agent's sandbox, so the agent can read the record and cannot write a pass.
Setup's ``reset`` removes the file (:func:`forget`). The file is written atomically (a temp file, then a replace)
and read through :func:`~kiro_crew.bounded_read.bounded_read`. A missing,
unreadable, corrupt or oversized file reads as no record, and so does any entry
that is not well formed.

Platform-free: nothing here reads the desktop.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, retry_read_sharing_window
from kiro_crew.bounded_read import bounded_read

logger = logging.getLogger(__name__)

#: The data-home leaf that holds the record. The sandbox seals it READONLY.
LEAF = "computer-use"
RECORD_FILE = "desktop-check.json"
#: Desktops and versions remembered at once; a new one drops the oldest past this.
MAX_ENTRIES = 8
#: Longest detail kept; a longer one is cut and ends in :data:`CUT_MARK`.
MAX_DETAIL_CHARS = 240
#: Ends a detail cut short, so a reader sees that words are missing.
CUT_MARK = "..."
#: Longest identity name or value, and version, kept.
MAX_FIELD_CHARS = 128
MAX_IDENTITY_FIELDS = 8
#: The largest record read. Every field is capped above, so a full map the gateway
#: wrote stays under it even when each character is one outside the Basic
#: Multilingual Plane, which JSON escapes to a twelve-byte surrogate pair (8 entries
#: of at most 2,416 characters is about 227 KiB); a larger file was not written here
#: and reads as none.
MAX_RECORD_BYTES = 256 * 1024

#: ``(name, value)`` pairs, in the order the platform names them.
Identity = tuple[tuple[str, str], ...]

_ENTRIES = "entries"
_lock = threading.Lock()


@dataclass(frozen=True)
class CheckEntry:
    """One check's outcome for one desktop and version."""

    identity: Identity
    version: str
    passed: bool
    #: Wall-clock seconds when the check finished, for display only.
    at: float
    detail: str
    #: The check had not ended when this was recorded: on macOS it may still wait on a
    #: question macOS shows. Stored only when true, so every other entry reads as before.
    waiting: bool = False
    #: This check failed, and one before it for the same desktop had passed, on any version.
    #: Stored only when true, as above.
    once: bool = False


def _clip(text: str, limit: int) -> str:
    return text[:limit]


def shortened(text: str, limit: int) -> str:
    """*text* when it fits in *limit* characters, else its start ending in :data:`CUT_MARK`."""
    if len(text) <= limit:
        return text
    if limit <= len(CUT_MARK):
        return text[:limit]
    return text[: limit - len(CUT_MARK)].rstrip() + CUT_MARK


def _identity_key(identity: Identity) -> dict[str, str]:
    """*identity* as it is stored and compared: each name and value clipped."""
    return {
        _clip(name, MAX_FIELD_CHARS): _clip(value, MAX_FIELD_CHARS)
        for name, value in identity[:MAX_IDENTITY_FIELDS]
    }


def _parsed(raw: object) -> CheckEntry | None:
    """One stored entry, or ``None`` when any field is missing, mistyped or too long."""
    if not isinstance(raw, dict):
        return None
    identity = raw.get("identity")
    version = raw.get("version")
    passed = raw.get("passed")
    at = raw.get("at")
    detail = raw.get("detail")
    waiting = raw.get("waiting", False)
    once = raw.get("once", False)
    if not isinstance(identity, dict) or not 0 < len(identity) <= MAX_IDENTITY_FIELDS:
        return None
    pairs = tuple(identity.items())
    if not all(
        isinstance(name, str)
        and isinstance(value, str)
        and len(name) <= MAX_FIELD_CHARS
        and len(value) <= MAX_FIELD_CHARS
        for name, value in pairs
    ):
        return None
    if not isinstance(version, str) or not version or len(version) > MAX_FIELD_CHARS:
        return None
    if not isinstance(passed, bool) or not isinstance(detail, str) or not isinstance(waiting, bool):
        return None
    if not isinstance(once, bool):
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    if len(detail) > MAX_DETAIL_CHARS:
        return None
    return CheckEntry(
        identity=pairs,
        version=version,
        passed=passed,
        at=float(at),
        detail=detail,
        waiting=waiting,
        once=once,
    )


def leaf_dir(home: "str | os.PathLike[str]") -> Path:
    """The directory under *home* (the data home) that holds the record."""
    return Path(home) / LEAF


def record_path(directory: Path) -> Path:
    return directory / RECORD_FILE


def _read_capped(path: Path) -> bytes:
    with path.open("rb") as handle:
        return bounded_read(handle, MAX_RECORD_BYTES + 1)


def read_entries(directory: Path) -> tuple[CheckEntry, ...]:
    """Every well-formed entry, oldest first; ``()`` for a file that reads as no record."""
    path = record_path(directory)
    try:
        raw = retry_read_sharing_window(lambda: _read_capped(path), path)
    except FileNotFoundError:
        return ()
    except OSError as exc:
        logger.debug("the desktop check record could not be read (%s)", type(exc).__name__)
        return ()
    if len(raw) > MAX_RECORD_BYTES:
        return ()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: arrays nested past the parser's depth.
        return ()
    stored = data.get(_ENTRIES) if isinstance(data, dict) else None
    if not isinstance(stored, list):
        return ()
    parsed = (_parsed(item) for item in stored[-MAX_ENTRIES:])
    return tuple(entry for entry in parsed if entry is not None)


def _matches(entry: CheckEntry, key: dict[str, str], version: str) -> bool:
    return dict(entry.identity) == key and entry.version == version


def lookup(directory: Path, identity: Identity, version: str) -> CheckEntry | None:
    """The newest entry for *identity* on *version*, or ``None``. Never raises."""
    if not identity or not version:
        return None
    key = _identity_key(identity)
    version = _clip(version, MAX_FIELD_CHARS)
    found = [entry for entry in read_entries(directory) if _matches(entry, key, version)]
    return found[-1] if found else None


def ever_passed(directory: Path, identity: Identity) -> bool:
    """Whether a check for *identity* passed on any version still recorded, whatever a later one
    found. Never raises."""
    key = _identity_key(identity)
    return bool(key) and _passed_once(read_entries(directory), key)


def _passed_once(entries: "tuple[CheckEntry, ...]", key: dict[str, str]) -> bool:
    return any((e.passed or e.once) and dict(e.identity) == key for e in entries)


def _stored(entry: CheckEntry) -> dict[str, Any]:
    stored: dict[str, Any] = {
        "identity": dict(entry.identity),
        "version": entry.version,
        "passed": entry.passed,
        "at": entry.at,
        "detail": entry.detail,
    }
    if entry.waiting:
        stored["waiting"] = True
    if entry.once:
        stored["once"] = True
    return stored


def record(
    directory: Path,
    identity: Identity,
    version: str,
    *,
    passed: bool,
    detail: str,
    at: float,
    waiting: bool = False,
) -> CheckEntry:
    """Store one check's outcome for *identity* on *version* as the newest entry.

    An earlier entry for the same desktop and version is replaced, and the oldest
    entries past :data:`MAX_ENTRIES` are dropped. Raises ``ValueError`` for an empty
    identity or version, and ``OSError`` when the file cannot be written, which
    leaves the previous record in place.
    """
    if not identity or not version:
        raise ValueError("a desktop check record needs an identity and a version")
    key = _identity_key(identity)
    entry = CheckEntry(
        identity=tuple(key.items()),
        version=_clip(version, MAX_FIELD_CHARS),
        passed=passed,
        at=at,
        detail=shortened(" ".join(detail.split()), MAX_DETAIL_CHARS),
        waiting=waiting,
    )
    with _lock:
        before = read_entries(directory)
        if not passed and _passed_once(before, key):
            entry = replace(entry, once=True)
        kept = [e for e in before if not _matches(e, key, entry.version)]
        kept = [*kept, entry][-MAX_ENTRIES:]
        # Unsorted, so an identity reads back in the order the platform names it.
        text = json.dumps({_ENTRIES: [_stored(e) for e in kept]}, indent=2)
        atomic_write(record_path(directory), text + "\n", newline="")
    return entry


def forget(directory: Path) -> bool:
    """Remove the record in *directory*; whether there was one.

    A link at the record's name is removed, never followed. Raises ``OSError`` when
    the file is there and cannot be removed.
    """
    with _lock:
        try:
            record_path(directory).unlink()
        except FileNotFoundError:
            return False
    return True


__all__ = [
    "CUT_MARK",
    "MAX_DETAIL_CHARS",
    "MAX_ENTRIES",
    "MAX_FIELD_CHARS",
    "MAX_RECORD_BYTES",
    "RECORD_FILE",
    "CheckEntry",
    "Identity",
    "LEAF",
    "ever_passed",
    "forget",
    "leaf_dir",
    "lookup",
    "read_entries",
    "record",
    "record_path",
    "shortened",
]
