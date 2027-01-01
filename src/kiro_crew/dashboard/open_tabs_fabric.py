"""The Runtime Fabric's answer to which chats were open (``slot_persistence.restore_inputs``).

Loads only on.

The open-tab registry is written every few seconds, so a gateway that dies in between leaves a
new chat out of it. The chat's turn state (``history_turn_state``) is on disk before its first
turn starts. :func:`read` adds to the registry's keys each chat whose turn was under way when
the registry was last written, or has started since. So whoever asks which chats were open,
the start's restore and the registry write that keeps the saved keys during it, gets one
answer, and such a chat comes back as any tab of the list does.

The turn state only ever adds a chat. That one is closed or off the record is said by its first
line, as everywhere else.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import math
import os
from collections.abc import Container
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import history_patience, history_turn_state
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.short_list_boot import shows_again
from kiro_crew.dashboard.slot_persistence.restore_inputs import (
    OPEN_SLOTS_FILE,
    OPEN_SLOTS_PREV_FILE,
    read_open_slot_snapshot,
)
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import SESSIONS_DIR_NAME
from kiro_crew.history_schema import TURN_GENERATION_KEY

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: How much older than the registry a turn's file may be and still count: the registry's keys
#: are taken a moment before its file is written, and some volumes keep a time in steps of two
#: seconds. Proposal. Every run writes the registry after its first seconds, so what a run
#: before the last one left behind is older than that.
_SLACK_SECS = 5.0


def read(config_dir: Path) -> tuple[list[object], dict[str, str], bool]:
    """``read_open_slot_snapshot`` with the chats the registry misses after its keys. BLOCKING."""
    written_at = _written_at(config_dir)  # first: a registry written after it only names more
    keys, transcripts, known = read_open_slot_snapshot(config_dir)
    listed = {key for key in keys if isinstance(key, str)}
    try:
        cut = _cut_chats(config_dir / SESSIONS_DIR_NAME, written_at - _SLACK_SECS, listed)
    except Exception:
        # The registry's answer stands, whatever the look meets: a start needs it.
        logger.warning("Could not look for chats whose turn was cut", exc_info=True)
        cut = []
    return [*keys, *cut], transcripts, known


def _written_at(config_dir: Path) -> float:
    """When the registry was last written. 0 when it never was: then every turn counts."""
    for name in (OPEN_SLOTS_FILE, OPEN_SLOTS_PREV_FILE):
        try:
            return os.stat(config_dir / name).st_mtime
        except FileNotFoundError:
            continue
        except OSError:
            return math.inf  # It is there and does not say when.
    return 0.0


def _cut_chats(sessions: Path, since: float, listed: Container[str]) -> list[str]:
    """The chats, none of them *listed*, with a turn under way since *since*."""
    # As passes: neither the folder nor one chat's file may hold the start.
    folder = [sessions / history_turn_state.TURN_STATE_DIR]
    found = history_patience.read_each(functools.partial(_turns_since, since=since), folder)
    stems = [stem for _folder, turns in found for stem in turns]
    names = [name for name in map(cp._recent_session_slot_name, stems) if name]
    judge = functools.partial(_was_cut, ConversationLog(base_dir=sessions))
    judged = history_patience.read_each(judge, [name for name in names if name not in listed])
    return [name for name, cut in judged if cut]


def _turns_since(folder: Path, *, since: float) -> list[str]:
    """The stems of the transcripts whose turn state was written at *since* or later."""
    suffix = history_turn_state.TURN_STATE_SUFFIX
    stems: list[str] = []
    try:
        entries = os.scandir(folder)
    except FileNotFoundError:
        return stems
    with entries:
        for entry in entries:
            with contextlib.suppress(FileNotFoundError):  # It went meanwhile.
                if entry.name.endswith(suffix) and entry.stat().st_mtime >= since:
                    stems.append(entry.name.removesuffix(suffix))
    return stems


def _was_cut(log: ConversationLog, name: str) -> bool:
    """Whether chat *name* was open, with a turn under way, and may be shown again.

    Not a worker on an open work item: a start runs such a chat by itself once it is back, and
    its board deals with the item when it is not.
    """
    line = log.get_metadata(cp._open_slot_transcript_key(None, name))
    return bool(
        line.get(TURN_GENERATION_KEY) and shows_again(line) and not cp.crew_bound_on_disk(name)
    )


def slot_closing(state: DashboardState, slot: _ChatSlot) -> None:
    """The person closes *slot*, which leaves the tabs right after this.

    The save that says closed waits until its turn has ended, for seconds at times. A gateway
    that dies meanwhile must not leave a chat that looks open and cut.
    """
    if slot._turn_in_flight_generation > 0:
        task = asyncio.create_task(forget_turn(state, slot), name=f"forget-turn-{slot.key}")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


async def forget_turn(state: DashboardState, slot: _ChatSlot) -> None:
    """Remove the turn state of *slot*, which is no tab any more, so its own save is refused.

    Under the transcript's lock, so that a save under way cannot put it back. Left alone while
    another tab shows the chat: then it is that tab's. Never raises: a turn ends with this.
    """
    log = state.conversation_log
    if log is None:
        return
    key = slot_history_key(slot)

    def _forget() -> None:
        try:
            with log._locked(key):
                if not any(slot_history_key(tab) == key for tab in list(state._slots.values())):
                    history_turn_state.forget(log._path(key))
        except OSError:  # The lock's own timeout is one.
            logger.warning("Could not remove the turn state of %s", slot.key, exc_info=True)

    await asyncio.to_thread(_forget)
