"""Delete a session record that is still the one metadata line its writer made.

``ConversationLog.delete_if_metadata_only`` answers False both for a file it must keep
and for a delete the platform refused (a Windows sharing violation ends when the other
handle closes). A writer withdrawing the line it made, or a sweep removing a record
nothing else will ever revisit, wants the second tried again: :func:`delete_own_metadata_line`.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: How many times a line the platform refused to remove is deleted.
_DELETE_ATTEMPTS = 3
#: Seconds between those attempts.
_DELETE_RETRY_SECS = 0.25


def delete_own_metadata_line(log: ConversationLog, key: str, guard: Callable[[dict], bool]) -> bool:
    """Delete *key*'s lone metadata line, again while a refused delete left it so.

    Only a file that is still the one line *guard* accepts is tried again, at most
    :data:`_DELETE_ATTEMPTS` times. True when the file was deleted. Blocking.
    """
    for attempt in range(_DELETE_ATTEMPTS):
        if log.delete_if_metadata_only(key, guard):
            return True
        meta, readable = log.get_metadata_status(key)
        still_ours = log.has_log(key) and readable and guard(meta)
        if not still_ours or log.has_messages(key) or attempt + 1 == _DELETE_ATTEMPTS:
            return False
        time.sleep(_DELETE_RETRY_SECS)
    return False
