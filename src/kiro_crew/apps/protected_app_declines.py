"""The scopes an installed App's install card showed the owner and the owner left unticked.

A record beside the App's approved set (``protected_app_state``), kept where the App
cannot write it. Only what the App's page says depends on it, never what is approved.
Its own module, imported by the calls that need it: no server loads it at start-up.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import Path

from kiro_crew.apps.protected_app_state import APP_GRANTS_KIND, _record_path
from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only


def declined_path(app_name: str) -> Path:
    """Where *app_name*'s declined record is kept."""
    return _record_path(APP_GRANTS_KIND, app_name, ".declined.json")


def read_declined(app_name: str) -> frozenset[str]:
    """The entries *app_name*'s install card showed the owner and the owner left unticked.

    Only what the App's page says depends on it, never what is approved: an entry here
    is listed as not given instead of as waiting. An unreadable record names none, so the
    page then lists the entry as waiting.
    """
    try:
        data = json.loads(declined_path(app_name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(data, list):
        return frozenset()
    return frozenset(e for e in data if isinstance(e, str))


def declined_snapshot(app_name: str) -> str | None:
    """The declined record's text, including absence, before a write a failure undoes."""
    try:
        return declined_path(app_name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def write_declined(app_name: str, entries: Collection[str] | str | None) -> None:
    """Replace *app_name*'s declined record with a list of entries, a snapshot's text
    (:func:`declined_snapshot`), or nothing, which removes it. Raises ``OSError`` or
    ``ValueError`` when the record cannot be written."""
    path = declined_path(app_name)
    if isinstance(entries, str):
        mkdirs_owner_only(path.parent)
        atomic_write(path, entries)
        return
    if not entries:
        path.unlink(missing_ok=True)
        return
    mkdirs_owner_only(path.parent)
    atomic_write(path, json.dumps(sorted(entries)) + "\n")


def forget_declined(app_name: str, given: Collection[str]) -> None:
    """Drop from *app_name*'s declined record each entry of *given*, the entries the owner
    approves: their last choice is to give it. Writes nothing when none is there. Raises
    ``OSError`` or ``ValueError`` when the record cannot be written."""
    left_off = read_declined(app_name)
    if left_off.isdisjoint(given):
        return
    write_declined(app_name, left_off.difference(given))
