"""Which open chats only their owner and verified creator wrote in, kept across a restart.

A background job's wake takes its chat's Trust or YOLO unless someone else wrote in the
chat (``_wake_foreign_wrote``, ``background_tasks.wake_withholds_grants``). A restored
chat reads as one someone else wrote in, because its session file is agent-editable. The
chats record gives the clean mark back with a mode it keeps (``chat_trust_restart``). A
worker that follows its creator, or a chat only a gateway-wide YOLO reaches, keeps no mode
there, so this signed record names every clean open chat.

It is on disk only while no gateway runs: :func:`save_at_exit` writes it as the process
ends and :func:`take` deletes it before the next one restores a chat. What someone writes
while the gateway runs therefore has nothing on disk to end, and a crash, a stop the user
chose or a disk that refuses either step leaves the chats marked.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from typing import Any

from kiro_crew import kept_grants
from kiro_crew.dashboard.chat_trust_restart import _session_of

logger = logging.getLogger(__name__)

_RECORD_KIND = "wake_marks"

#: How long the ending process waits for the one small write.
EXIT_WRITE_SECS = 1.0


def save_at_exit(state: Any) -> None:
    """Record the clean chats, as the last step before the process ends.

    Runs on the loop and holds it, at most :data:`EXIT_WRITE_SECS`, so no turn can open
    in a chat between the look at its mark and the end. Never raises.
    """
    try:
        chats = getattr(state, "_slots", None)
        if not isinstance(chats, dict):
            return
        clean = [
            {"key": key, "session": _session_of(slot)}
            for key, slot in chats.items()
            # An incognito or temporary chat does not come back.
            if getattr(slot, "memory_mode", "persistent") == "persistent"
            and getattr(slot, "_wake_foreign_wrote", True) is False
        ]
        writer = threading.Thread(
            target=kept_grants.write_record,
            args=(kept_grants.WAKE_MARKS_RECORD, _RECORD_KIND, {"chats": clean}),
            daemon=True,
        )
        writer.start()
        writer.join(EXIT_WRITE_SECS)
    except Exception:
        logger.debug("Could not record which chats only their owner wrote in", exc_info=True)


def take() -> frozenset[tuple[str, str]]:
    """The previous process's clean chats, as (key, session), once their record is gone.

    Call off the event loop, before the open-tab restore and after
    ``chat_trust_restart.arm``, which ends every kept record after a stop the user chose.
    Never raises.
    """
    body = kept_grants.read_record(kept_grants.WAKE_MARKS_RECORD, _RECORD_KIND) or {}
    gone = kept_grants.commit_then_publish(
        kept_grants.WAKE_MARKS_RECORD,
        _RECORD_KIND,
        lambda: None,
        lock=contextlib.nullcontext(),
        still=lambda: True,
    )
    chats = body.get("chats")
    if gone is not True or not isinstance(chats, list):
        return frozenset()
    named = {(c.get("key"), c.get("session")) for c in chats if isinstance(c, dict)}
    return frozenset((key, session) for key, session in named if key and session)


def give_back(state: Any, clean: frozenset[tuple[str, str]]) -> None:
    """Clear the mark the restore put on each chat *clean* names, on the loop.

    Not in a chat that now addresses another session, or that someone wrote in since the
    boot read it (``_wake_mark_restored``).
    """
    for key, session in clean:
        slot = state.get_slot(key)
        if getattr(slot, "_wake_mark_restored", False) is True and _session_of(slot) == session:
            slot._wake_foreign_wrote = slot._wake_mark_restored = False
