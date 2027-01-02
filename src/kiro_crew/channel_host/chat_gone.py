"""Whether a chat is gone for good: the Receiver's decision, from its transcripts.

Scheduling and Event only store rows and send to an address; they never read a transcript.
The Receiver (:mod:`.wake_receiver`) asks these questions, and when a chat is gone it tells
each service to forget the chat's address (``ChatWakes.forget``, ``McpEvents.forget``), then
removes the inbox. The Event service's MCP source asks :func:`address_gone` before each poll.

Any doubt is a no: a transcript that cannot be read, under any name the chat may have, a
closed chat that can be opened again, and a transcript in Trash, which may come back.
Every function here but :func:`address_gone` blocks: it reads files.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from kiro_crew.scheduling.chat_wakes import Conversation, conversation_in

#: A chat with no transcript this long after its wake-up was due is a deleted one.
GONE_SECS = 86400
#: The longest file name, in bytes, that the usual file systems take.
_FILE_NAME_MAX = 255


def older_names(history: str) -> tuple[str, ...]:
    """The file names an older build may have saved the dashboard chat *history* under, with
    ``dashboard_`` once or twice more. Its tab opens from such a file, so *born* can be the
    time of that one while the file named *history* is missing or began later. No folder
    scan: only these names are looked at. A name too long for a file is left out, as asking
    for it raises."""
    prefix = "dashboard_"
    if not history.startswith(prefix):
        return ()
    names = (prefix + history, prefix * 2 + history)
    return tuple(name for name in names if len(f"{name}.jsonl".encode()) <= _FILE_NAME_MAX)


def is_gone(state: Any, chat: Conversation, late: float) -> bool:
    """Whether *chat*, with an event *late* seconds past its time, never comes back: another
    conversation has its transcript's name, or that was deleted. A transcript that cannot be
    read, under any name the chat may have, is a no."""
    from kiro_crew.history_files import transcript_lock_stems

    log = state.conversation_log
    if log is None:
        return False
    # A Slack thread may be saved under its older name.
    names = transcript_lock_stems(chat.history)
    began: dict[str, Any] = {}
    for name in (*names, *older_names(chat.history)):
        meta, readable = log.get_metadata_status(name)
        if not readable or meta.get("created_at") == chat.born:
            return False
        began[name] = meta.get("created_at")
    # Another chat's file under an older name says nothing about this one, either way.
    return any(began[name] for name in names) or (
        late >= GONE_SECS and all(was_deleted(state, name) for name in names)
    )


def is_deleted(state: Any, chat: Conversation) -> bool:
    """Whether *chat* is deleted for good, however short ago. One in the trash is not: it can
    be restored. Any doubt is a no."""
    return is_gone(state, chat, GONE_SECS) and not is_trashed(chat)


def saved_meta(state: Any, chat: Conversation) -> dict[str, Any]:
    """What the saved transcript of *chat* says of itself, or nothing."""
    from kiro_crew.history_files import transcript_lock_stems

    log = getattr(state, "conversation_log", None)
    if log is None:
        return {}
    for name in (*transcript_lock_stems(chat.history), *older_names(chat.history)):
        meta, readable = log.get_metadata_status(name)
        if readable and meta.get("created_at") == chat.born:
            return dict(meta)
    return {}


def is_trashed(chat: Conversation) -> bool:
    """Whether a restorable transcript of *chat* is in Session Storage's trash.

    Any filesystem doubt keeps the schedules: restoring a chat must not restore it without
    the schedules it had when it was moved to Trash.
    """
    from kiro_crew.history_files import transcript_lock_stems
    from kiro_crew.session_storage import STAGE_CREW_LEAF, trash_root

    try:
        batches = list(trash_root().iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    stems = (*transcript_lock_stems(chat.history), *older_names(chat.history))
    for batch in batches:
        for stem in stems:
            try:
                (batch / STAGE_CREW_LEAF / f"{stem}.jsonl").stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return True
            else:
                return True
    return False


def was_deleted(state: Any, history: str) -> bool:
    """Whether the transcript *history* is gone for good. Any doubt is a no."""
    from kiro_crew.dashboard import chat_persistence

    log = state.conversation_log
    if chat_persistence._transcripts_may_be_remote_only():
        return False
    try:
        path = log._path(history)
        try:
            path.stat()
            return False
        except FileNotFoundError:
            # With no other transcript beside it, the disk may be the one that is gone.
            return any(other.is_file() for other in path.parent.glob("*.jsonl"))
    except OSError:
        return False


def schedules_go(state: Any, chat: Conversation, late: float, *, bot_deleted: bool) -> bool:
    """Whether *chat*'s repeating schedules go: its Bot is deleted (*bot_deleted*), or it is
    gone (:func:`is_gone`, an event *late* seconds past its time) and not in Trash, as a
    chat restored from Trash keeps the schedules it had."""
    if bot_deleted:
        return True
    return not is_trashed(chat) and is_gone(state, chat, late)


async def address_gone(state: Callable[[], Any], address: str) -> bool:
    """Whether the conversation *address* names was deleted or replaced for good: what the
    Event service's MCP source asks before it polls a row, and ends the row on a yes."""
    from kiro_crew.channel_host import bot_inbox

    slug = bot_inbox.slug_in(address)
    if slug is not None:
        # A Bot's address goes with its Bot: deleted for good, its rows end.
        return await asyncio.to_thread(bot_inbox.bot_is_gone, slug)
    current = state()
    chat = conversation_in(address)
    if current is None or chat is None:
        return False
    return await asyncio.to_thread(is_gone, current, chat, float(GONE_SECS))
