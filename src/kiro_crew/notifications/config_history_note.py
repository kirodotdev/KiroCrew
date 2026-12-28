"""One bell note while the gateway cannot keep earlier versions of ``config.json``.

A save goes ahead without its copy (``config.config_history``), so nothing else in the
dashboard would say that the newest versions cannot be put back. The note is raised once
per run of failures, not per save, and not again after the owner deletes it; it is
acknowledged when a copy is written again, by any process, also after a restart: the note
itself records that it is open. It names the folder and the system's reason, never a setting.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from kiro_crew.config import config_history

#: Internal note key. Underscore-prefixed, so a pushed note's meta can never set it.
NOTE_KEY = "_config_history"

#: Whether this process has raised the note for the current run of failures: a note the
#: owner deleted leaves no record in the log.
_raised = False
#: Whether the notes changed and the log could not be written: the disk that takes no copy may
#: not take the log either, and a restart would forget the change.
_unsaved = False


def _raised_at(note: dict) -> float:
    try:
        return datetime.fromisoformat(note["ts"]).timestamp()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return math.inf


async def publish(state: Any) -> None:
    """Raise or acknowledge the note. Called from the heartbeat's config sync."""
    global _raised, _unsaved
    changed = _unsaved
    reason = config_history.failure()
    opened = [
        note
        for note in getattr(state, "_notification_log", ())
        if isinstance(note.get(NOTE_KEY), dict) and not note[NOTE_KEY].get("resolved")
    ]
    if reason is None:
        _raised = False
        for note in opened:
            if not config_history.writes_land(_raised_at(note)):
                continue
            # Read and resolved in one row, built under the log's lock and set in memory once
            # it is written: no stored log holds the note read but open, or resolved but
            # unread. A note the owner already read is written too, for its record. A failed
            # write leaves the note as it was, so the next sync tries again.
            resolved = {NOTE_KEY: {**note[NOTE_KEY], "resolved": True}}
            if await state.ack_notification(note["ts"], fields=resolved):
                # That rewrite saved the whole log, earlier changes with it.
                changed = False
    elif not opened and not _raised:
        _raised = changed = True
        _push(state, reason)
    _unsaved = changed and await state._rewrite_notifications_async() is False


def _push(state: Any, reason: str) -> None:
    from kiro_crew.notifications.bus import NotificationPayload

    note = state.notification_bus.push(
        NotificationPayload(
            source="system",
            # The channel users cannot mute: a missing copy is only noticed when needed.
            channel="system.approval",
            # Not the channel's critical default: no agent turn waits on this.
            priority="default",
            kind="agent",
            title="Earlier versions of your settings are not being kept",
            body=(
                "Your settings are saved, but Kiro Crew could not keep a copy of config.json in "
                f"{config_history.history_dir()} ({reason}). Until it can, `kirocrew config "
                "restore` cannot go back to the newest versions. Free some disk space, or make "
                "it a folder your account owns and can write to. This note clears after the next save that is kept."
            ),
            group_key="config-history",
        )
    )
    # The delivery already queued its row; the caller persists the record with it.
    note[NOTE_KEY] = {"resolved": False}
