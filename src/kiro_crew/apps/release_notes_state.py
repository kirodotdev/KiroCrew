"""The host's record of which app release notes the owner has seen.

The seen state belongs to the host, not the app. It lives outside every app tree,
because each of an app's surfaces can write its own tree, ``data/`` included: an app
holding its own seen state could clear it to show its notes on every load, or fill it
to hide notes the owner should see.

The record is ``member-records/app-release-notes/state.json``
(:mod:`kiro_crew.member_records`), which the OS sandbox masks in every mode for agent
processes and app backends alike, and which the agent's file tools refuse. So no
sandboxed process reads it, and no app learns the owner's mute switches or seen
sections. Only the gateway reads it. The writers are the owner's release-notes routes
and two lifecycle steps (an install's reset of ``introduced``, a purge's removal),
every one under :func:`~protected_app_state.release_notes_lock`.

Shape::

    {"version": 1,
     "apps": {"<install name>": {"baselined": true, "introduced": false,
                                 "muted": false, "seen": ["<16 hex>", ...]}}}

- ``seen`` holds :func:`~release_notes_parse.section_hash` tokens, never keys, so the
  record holds no app text. Every write that knows the file's current sections cuts
  ``seen`` to them, so it stays within the section cap.
- ``baselined`` is set by the first-sight post, which records every current key so
  notes that predate the owner's first look never show.
- ``introduced`` turns true on the first ``seen`` post with keys, or the first mute;
  until then the dialog carries the app's first-time line. A later install under the
  name sets it back to false.

For display, a missing, empty, torn or malformed record reads as holding no apps:
the narrow answer, since an app with no entry shows nothing until its silent
baseline. A rewrite reads it strictly and refuses to write over a record it could
not read.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.apps.release_notes_parse import section_hash

logger = logging.getLogger(__name__)

STATE_FILENAME = "state.json"
_VERSION = 1
_HASH_RE = re.compile(r"[0-9a-f]{16}\Z")
#: How a log line or an error names the record.
_RECORD = f"app-release-notes/{STATE_FILENAME}"


def state_path() -> Path:
    from kiro_crew import member_records  # noqa: PLC0415
    from kiro_crew.apps.protected_app_state import APP_RELEASE_NOTES_KIND  # noqa: PLC0415

    return member_records.records_dir(APP_RELEASE_NOTES_KIND) / STATE_FILENAME


@dataclass(frozen=True)
class AppNotesState:
    baselined: bool = False
    introduced: bool = False
    muted: bool = False
    seen: frozenset[str] = frozenset()

    def to_record(self) -> dict[str, Any]:
        return {
            "baselined": self.baselined,
            "introduced": self.introduced,
            "muted": self.muted,
            "seen": sorted(self.seen),
        }

    def to_dict(self) -> dict[str, bool]:
        """What a route answers: the flags, never the hashes."""
        return {"baselined": self.baselined, "introduced": self.introduced, "muted": self.muted}


def _entry(raw: object) -> AppNotesState | None:
    if not isinstance(raw, dict):
        return None
    seen_raw = raw.get("seen", [])
    seen = (
        frozenset(h for h in seen_raw if isinstance(h, str) and _HASH_RE.match(h))
        if isinstance(seen_raw, list)
        else frozenset()
    )
    return AppNotesState(
        baselined=raw.get("baselined") is True,
        introduced=raw.get("introduced") is True,
        muted=raw.get("muted") is True,
        seen=seen,
    )


class StateUnreadable(ValueError):
    """The record exists but cannot be read for a rewrite; nothing is written."""


def _read_unlocked(*, strict: bool = False) -> dict[str, AppNotesState]:
    """Every entry in the record.

    Lenient by default, for display: any read error or malformed record reads as
    holding no apps. ``strict=True`` is for a rewrite: only a missing, empty or
    ``{}`` record reads as empty, and any other
    failure raises :class:`StateUnreadable` or the ``OSError``, so a transient
    EACCES or a corrupt record is never replaced by an empty one.
    """
    try:
        text = state_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as exc:
        if strict:
            raise StateUnreadable(f"{_RECORD} is not UTF-8") from exc
        return {}
    except OSError:
        if strict:
            raise
        return {}
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        if strict:
            raise StateUnreadable(f"{_RECORD} is not valid JSON") from exc
        logger.warning("%s is not valid JSON; reading it as empty", _RECORD)
        return {}
    if data == {}:
        return {}
    apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("version") != _VERSION or not isinstance(apps, dict):
        if strict:
            raise StateUnreadable(f"{_RECORD} has an unknown shape or version")
        return {}
    out: dict[str, AppNotesState] = {}
    for name, raw in apps.items():
        entry = _entry(raw)
        if isinstance(name, str) and APP_NAME_RE.fullmatch(name) and entry is not None:
            out[name] = entry
    return out


def _write_unlocked(apps: dict[str, AppNotesState]) -> None:
    from kiro_crew.atomic_write import atomic_write  # noqa: PLC0415
    from kiro_crew.owner_only_files import mkdirs_owner_only  # noqa: PLC0415

    record = {
        "version": _VERSION,
        "apps": {name: apps[name].to_record() for name in sorted(apps)},
    }
    path = state_path()
    mkdirs_owner_only(path.parent)
    atomic_write(path, json.dumps(record, indent=2) + "\n", restrict_to_owner=True)


def _lock() -> contextlib.AbstractContextManager[None]:
    from kiro_crew.apps.protected_app_state import release_notes_lock  # noqa: PLC0415

    return release_notes_lock()


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not APP_NAME_RE.fullmatch(name):
        raise ValueError(f"unsafe app name: {name!r}")


def read_all() -> dict[str, AppNotesState]:
    """Every app's entry. Blocking: an async caller offloads it."""
    with _lock():
        return _read_unlocked()


def read_app(name: str) -> AppNotesState | None:
    return read_all().get(name)


def _hashes(keys: Iterable[str]) -> frozenset[str]:
    return frozenset(section_hash(k) for k in keys)


def baseline(name: str, current_keys: Iterable[str]) -> AppNotesState:
    """First sight: record every current key, only if *name* is not baselined yet.

    Checked and written under the lock, so two tabs posting at once record one
    baseline, and a late post never re-baselines an app and swallows sections added
    since.
    """
    _check_name(name)
    with _lock():
        apps = _read_unlocked(strict=True)
        entry = apps.get(name, AppNotesState())
        if entry.baselined:
            return entry
        entry = replace(entry, baselined=True, seen=entry.seen | _hashes(current_keys))
        apps[name] = entry
        _write_unlocked(apps)
        return entry


def mark_seen(name: str, keys: Iterable[str], current_keys: Iterable[str] | None) -> AppNotesState:
    """Add *keys* to *name*'s seen set and cut it to *current_keys* when known.

    A post with at least one key sets ``introduced``.
    """
    _check_name(name)
    added = _hashes(keys)
    with _lock():
        apps = _read_unlocked(strict=True)
        entry = apps.get(name, AppNotesState())
        seen = entry.seen | added
        if current_keys is not None:
            seen &= _hashes(current_keys)
        entry = replace(entry, seen=seen, introduced=entry.introduced or bool(added))
        apps[name] = entry
        _write_unlocked(apps)
        return entry


def set_muted(name: str, muted: bool, current_keys: Iterable[str] | None) -> AppNotesState:
    """Turn *name*'s notes off or on. Either way the app counts as introduced."""
    _check_name(name)
    with _lock():
        apps = _read_unlocked(strict=True)
        entry = apps.get(name, AppNotesState())
        seen = entry.seen if current_keys is None else entry.seen & _hashes(current_keys)
        entry = replace(entry, muted=muted, introduced=True, seen=seen)
        apps[name] = entry
        _write_unlocked(apps)
        return entry


def reset_introduced(name: str) -> None:
    """An install under *name*: its first notes carry the first-time line again.

    The entry's ``baselined`` and ``seen`` stay: an install over the data an
    uninstall kept is an update, and the sections added since show. Writes nothing
    when there is no entry. Raises ``OSError`` when the record cannot be opened or
    the reset cannot be written, so the install can refuse.

    A record that opens but does not parse is left alone and the install goes on:
    every display read takes such a record as holding no apps, so this app's next
    notes carry the first-time line anyway, and refusing would block every later
    install of an app that declares the point until someone repairs the record.
    """
    _check_name(name)
    with _lock():
        try:
            apps = _read_unlocked(strict=True)
        except StateUnreadable:
            logger.warning("%s does not parse; leaving it as it is", _RECORD)
            return
        entry = apps.get(name)
        if entry is None or not entry.introduced:
            return
        apps[name] = replace(entry, introduced=False)
        _write_unlocked(apps)


def forget(name: str) -> None:
    """A purge: remove *name*'s entry, so a reinstall starts with a silent first sight."""
    _check_name(name)
    with _lock():
        apps = _read_unlocked(strict=True)
        if apps.pop(name, None) is None:
            return
        _write_unlocked(apps)


__all__ = [
    "STATE_FILENAME",
    "AppNotesState",
    "StateUnreadable",
    "baseline",
    "forget",
    "mark_seen",
    "read_all",
    "read_app",
    "reset_introduced",
    "set_muted",
    "state_path",
]
