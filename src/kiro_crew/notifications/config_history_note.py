"""One bell note while the gateway cannot keep earlier versions of ``config.json``.

A save goes ahead without its copy (``config.config_history``), so nothing else in the
dashboard would say that the newest versions cannot be put back. The note is raised once
per run of failures, not per save, and not again after the owner deletes it; it is
acknowledged when a copy is written again, also after a restart: the note itself records
that it is open. It names the folder and the system's reason, never a setting.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.config import config_history

#: Internal note key. Underscore-prefixed, so a pushed note's meta can never set it.
NOTE_KEY = "_config_history"

#: Whether this process has raised the note for the current run of failures: a note the
#: owner deleted leaves no record in the log.
_raised = False


async def publish(state: Any) -> None:
    """Raise or acknowledge the note. Called from the heartbeat's config sync."""
    from kiro_crew.notifications.bus import NotificationPayload

    global _raised
    reason = config_history.failure()
    opened = [
        note
        for note in getattr(state, "_notification_log", ())
        if isinstance(note.get(NOTE_KEY), dict) and not note[NOTE_KEY].get("resolved")
    ]
    if reason is None:
        _raised = False
        if opened and config_history.writes_land():
            for note in opened:
                note[NOTE_KEY]["resolved"] = True
                if not note.get("acked"):
                    await state.ack_notification(note["ts"])
            await state._rewrite_notifications_async()
        return
    if opened or _raised:
        return
    _raised = True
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
    note[NOTE_KEY] = {"resolved": False}
    # The delivery already queued its row; persist the record with it.
    await state._rewrite_notifications_async()
