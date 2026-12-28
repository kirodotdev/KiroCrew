"""The kept approval modes a change reaches while their chats are not back.

After a restart each chat's kept mode waits for that chat (``chat_trust_restart``). A chat can
be missing for a moment, while the startup restore still runs, or for as long as its file
cannot be read. Whoever lowers a mode for more than one chat has to end those entries too, or
the chat comes back with more than the person chose. This module says which entries belong to
a Bot, whose sessions follow its Profile and not the All chats pill:

* :func:`until_read`: before the boot has read what the last process kept, no change can say
  what it ends. That read takes moments, so the change waits for it.
* :func:`bots_of`: whose chat a saved chat is, by its own execution record. The slot that
  would say it is what is missing.
* :func:`end_for_bot`: a Bot's new Profile mode ends what its thread and its workers kept.

A chat whose record gives no answer is nobody's known chat: each caller takes the reading that
lets less run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_trust_restart import HeldMode

logger = logging.getLogger(__name__)

#: Set once this boot has read the kept modes and each chat's own YOLO.
_READ_ATTR = "_kept_modes_read"


def expect(state: Any) -> None:
    """This process's boot reads kept modes into *state*. Call before it serves."""
    setattr(state, _READ_ATTR, asyncio.Event())


def note_read(state: Any) -> None:
    """The boot has read them: from here on a change ends exactly what it reaches."""
    read = getattr(state, _READ_ATTR, None)
    if isinstance(read, asyncio.Event):
        read.set()


async def until_read(state: Any, timeout: float) -> bool:
    """Wait at most *timeout* seconds for that read; whether it is done. True at once for a
    state no boot fills."""
    read = getattr(state, _READ_ATTR, None)
    if isinstance(read, asyncio.Event) and not read.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(read.wait(), timeout)
        return read.is_set()
    return True


def bots_of(keys: Iterable[str]) -> dict[str, str | None]:
    """The Bot each saved chat of *keys* runs for: its ``config.agents`` name, ``""`` for a
    chat no Bot owns, ``None`` when that cannot be read. BLOCKING. Never raises."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crewmate_approval
    from kiro_crew.dashboard.chat_utils import slot_transcript_key
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.history_patience import read_each

    wanted = list(dict.fromkeys(keys))
    found: dict[str, str | None] = dict.fromkeys(wanted)
    if not wanted:
        return found
    try:
        config = KiroCrewConfig.load()

        def _bot(key: str) -> str | None:
            try:
                execution = read_session_execution(slot_transcript_key(key))
                return crewmate_approval.crewmate_name_for(config, execution)
            except Exception:  # noqa: BLE001 - an unreadable record names nobody
                return None

        found.update(read_each(_bot, wanted))
    except Exception:
        logger.warning("Could not read whose the chats that are not back are", exc_info=True)
    return found


async def end_for_bot(state: Any, name: str) -> None:
    """The Profile of Bot *name* has a new mode: no session of it takes a kept one back.

    Its sessions that are back take the new mode themselves (``crewmate_approval``). One that
    comes back later starts without a mode of its own and takes the Profile's at its next
    turn. A chat whose owner cannot be read comes back without its mode too, and says so.
    On disk when this returns, what the other chats keep included. Never raises.
    """
    from kiro_crew.dashboard import chat_trust_restart, mode_scope, tab_waits

    try:
        waiting = {entry.key for entry in chat_trust_restart.pending(state)}
        if not waiting:
            return
        bots = await asyncio.to_thread(bots_of, waiting)
        thread = await asyncio.to_thread(tab_waits.bot_thread, "", name)

        def _ends(entry: HeldMode) -> HeldMode | None:
            bot = name if entry.key == thread else bots.get(entry.key, "")
            if bot is None:
                return replace(entry, keep=False)
            return None if bot == name else entry

        if await asyncio.to_thread(chat_trust_restart.change_pending, state, _ends):
            await mode_scope.record_or_notify(state)
    except Exception:
        logger.warning("Could not end the kept modes of a Bot's sessions", exc_info=True)
