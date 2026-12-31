"""Which open chats only their owner and verified creator wrote in, kept across a restart.

A background job's wake takes its chat's Trust or YOLO unless someone else wrote in the
chat (``_wake_foreign_wrote``, ``background_tasks.wake_withholds_grants``). A restored
chat reads as one someone else wrote in, because its session file is agent-editable. The
chats record gives the clean mark back with a mode it keeps (``chat_trust_restart``). A
worker that follows its creator, or a chat only a gateway-wide YOLO reaches, keeps no mode
there, so this signed record names every clean open chat.

It is on disk only while no gateway runs: :func:`save_at_exit` writes it as the process
ends and :func:`take` ends it before the next one restores a chat. What someone writes
while the gateway runs therefore has nothing on disk to end, and a crash, a stop the user
chose or a disk that refuses the write leaves the chats marked.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from kiro_crew import kept_grants
from kiro_crew.dashboard.chat_trust_restart import _session_of
from kiro_crew.dashboard.crash_dump_store import _off_loop_bounded

logger = logging.getLogger(__name__)

_RECORD_KIND = "wake_marks"

#: Held by each step on the record, so a withdrawal lands after a write still under way.
_disk = threading.Lock()


def _clean_chats(state: Any) -> list[dict[str, str]]:
    chats = getattr(state, "_slots", None)
    return [
        {"key": key, "session": _session_of(slot)}
        for key, slot in (chats.items() if isinstance(chats, dict) else ())
        # An incognito or temporary chat does not come back.
        if getattr(slot, "memory_mode", "persistent") == "persistent"
        and getattr(slot, "_wake_foreign_wrote", True) is False
    ]


def _write(clean: list[dict[str, str]]) -> None:
    with _disk:
        kept_grants.write_record(kept_grants.WAKE_MARKS_RECORD, _RECORD_KIND, {"chats": clean})


def _void() -> bool:
    with _disk:
        return kept_grants.void_record(kept_grants.WAKE_MARKS_RECORD)


async def save_at_exit(state: Any) -> None:
    """Record the clean chats, as the last step before the process ends.

    The sessions are closed by now, so no engine takes a turn any more. The loop still
    runs while the disk works: a chat someone writes in meanwhile ends the whole record.
    Off the loop and bounded, like the crash dump's clean mark. Never raises.
    """
    try:
        clean = _clean_chats(state)
        await _off_loop_bounded(_write, clean)
        if _clean_chats(state) != clean:
            await withdraw()
    except Exception:
        logger.debug("Could not record which chats only their owner wrote in", exc_info=True)


async def withdraw() -> None:
    """End the record :func:`save_at_exit` wrote, off the loop and bounded."""
    await _off_loop_bounded(_void)


def take() -> frozenset[tuple[str, str]]:
    """The previous process's clean chats, as (key, session), once their record is ended.

    None after a stop the user chose. Call off the event loop, before the open-tab
    restore. Never raises.
    """
    body = kept_grants.read_record(kept_grants.WAKE_MARKS_RECORD, _RECORD_KIND) or {}
    chats = body.get("chats")
    # The disk may have kept the record through the clear after a stop the user chose.
    kept = _void() and kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT
    if not kept or not isinstance(chats, list):
        return frozenset()
    named = {(c.get("key"), c.get("session")) for c in chats if isinstance(c, dict)}
    return frozenset((key, session) for key, session in named if key and session)


def give_back(state: Any, clean: frozenset[tuple[str, str]], *, only: str = "") -> None:
    """Clear the mark the restore put on each chat *clean* names, on the loop.

    With *only*, on that chat alone: the startup restore asks for each chat as it builds it,
    before anybody can write in it, and once for the rest. Not in a chat that now addresses another session, or that someone wrote in since the
    boot read it (``_wake_mark_restored``).
    """
    for key, session in clean:
        if only and key != only:
            continue
        slot = state.get_slot(key)
        if getattr(slot, "_wake_mark_restored", False) is True and _session_of(slot) == session:
            slot._wake_foreign_wrote = slot._wake_mark_restored = False
