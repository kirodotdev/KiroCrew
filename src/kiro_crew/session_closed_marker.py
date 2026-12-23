"""A dashboard session's persisted closed marker, read from its transcript metadata.

The close path commits ``closed`` to the transcript's metadata and a reopen clears
it. The AutoNudge load asks this before a stored extra watch arms
(``autonudge_watches.screen_closed``), so a row a close could not drop can never
reopen the session.
"""

from __future__ import annotations

from typing import Any


def persisted_session_closed(conv_log: Any, slot_key: str) -> bool | None:
    """*slot_key*'s saved closed marker: True closed, False open, None unknown.

    None when there is no log, no transcript, or it cannot be read. BLOCKING: a file
    read, asked from the service's load, which runs off the event loop.
    """
    if conv_log is None:
        return None
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for

    meta, readable = conv_log.get_metadata_status(_history_key_for(slot_key))
    if not readable or not meta:
        return None
    return bool(meta.get("closed"))
