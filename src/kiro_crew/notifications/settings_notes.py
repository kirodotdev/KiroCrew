"""How the bell notes about settings are stored: each with a record of what it is about.

The record is part of the note from its first log write, so no stored log holds a settings
note that a restart would not know. That write is one appended row. Only when it fails is the
whole log written, now and at each later sync until it lands (:func:`save_again`).
"""

from __future__ import annotations

import asyncio
from typing import Any

#: ``{ts: kind}`` of the notes that no log write has held yet. By note, not by kind or as one
#: flag: a write that began before a note was added says nothing about that note.
_UNSAVED_ATTR = "_settings_notes_unsaved"


def _unsaved(state: Any) -> dict[str, str]:
    held = getattr(state, _UNSAVED_ATTR, None)
    if held is None:
        held = {}
        setattr(state, _UNSAVED_ATTR, held)
    return held


def is_unsaved(state: Any, kind: str) -> bool:
    """Whether a note of *kind* that this process raised is not in the log yet."""
    return kind in _unsaved(state).values()


async def push(state: Any, kind: str, record: dict[str, dict], **fields_: Any) -> None:
    """Raise a note that holds *record*, on the channel users cannot mute, and store it."""
    await ring(state, kind, record, **fields_)
    await save_again(state, kind)


def ring(state: Any, kind: str, record: dict[str, dict], **fields_: Any) -> asyncio.Future[None]:
    """Raise the note at once. What it returns is done when the note's own row was tried.

    For a caller that raises several notes from one look at the log: nothing else runs
    between that look and the last note. It then calls :func:`save_again` once for all.
    """
    from kiro_crew.notifications.bus import NotificationPayload

    note = state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel="system.approval",
            # Not the channel's critical default: no agent turn waits on this. A user
            # override on the channel can still raise it.
            priority="default",
            kind="agent",
            record=record,
            **fields_,
        )
    )
    # Read before any await: a later note replaces the state-wide future.
    appended = getattr(state, "last_notification_persist", None)
    _unsaved(state)[note["ts"]] = kind
    return asyncio.ensure_future(_appended(state, note["ts"], appended))


async def _appended(state: Any, ts: str, appended: asyncio.Future[bool] | None) -> None:
    # Shielded: the row is written whoever stops waiting for it.
    if appended is not None and await asyncio.shield(appended):
        _unsaved(state).pop(ts, None)


async def _save(state: Any) -> None:
    # A note added while the write is under way may not be in it, so it is not counted.
    written = list(_unsaved(state))
    if await state._rewrite_notifications_async() is False:
        return
    for ts in written:
        _unsaved(state).pop(ts, None)


async def save_again(state: Any, *kinds: str) -> None:
    """Write the log when a note of one of *kinds* is not in it yet. Called at each sync.

    Each caller names its own kinds, so an unsaved note is tried by one of them, not by all.
    """
    if any(is_unsaved(state, kind) for kind in kinds):
        await _save(state)
