"""A dashboard session's persisted closed marker, read from its transcript metadata.

The close path commits ``closed`` to the transcript's metadata and a reopen clears
it. The AutoNudge load asks this before a stored extra watch arms
(``autonudge_watches.screen_closed``), so a row a close could not drop can never
reopen the session.
"""

from __future__ import annotations

from typing import Any


def persisted_session_closed(
    conv_log: Any, slot_key: str, transcripts: "dict[str, str] | None" = None
) -> bool | None:
    """*slot_key*'s saved closed marker: True closed, False open, None unknown.

    The transcript is found the way the open-tab restore finds it
    (``restore_drivers._open_slot_transcript_key``): the one the open-tab snapshot
    recorded, else by name (``slot_transcript_key``: a cron tab's ``cron:<id>``, a
    channel tab's stem). *transcripts* is that snapshot's map; None reads it.

    None when there is no log, no transcript, or it cannot be read. BLOCKING: file
    reads, asked from the service's load, which runs off the event loop.
    """
    if conv_log is None:
        return None
    from kiro_crew.dashboard.chat_persistence_parts.restore_drivers import (
        _open_slot_transcript_key,
    )

    if transcripts is None:
        transcripts = _open_slot_transcripts()
    meta, readable = conv_log.get_metadata_status(_open_slot_transcript_key(transcripts, slot_key))
    if not readable or not meta:
        return None
    return bool(meta.get("closed"))


def _open_slot_transcripts() -> dict[str, str]:
    # An unreadable snapshot leaves every slot to its name, as the restore does.
    from kiro_crew.dashboard.slot_persistence.restore_inputs import _read_open_slots_snapshot

    try:
        return _read_open_slots_snapshot()[1]
    except Exception:  # noqa: BLE001 - by name is the restore's own fallback
        return {}
