"""The list of open tabs follows the person's chats at once (``open_slots.json``; switch on only).

The list says which chats a start brings back. The periodic flush writes it after it has saved
every chat, so for five seconds and more it misses a chat the person has just started, and still
names one the person has just closed. A gateway that dies in that time leaves that list to the
next start. So the same write also runs when a turn starts in a chat the list does not name, and
when the person closes a chat. The file, its writer (``dashboard_persistence``) and what a start
makes of it stay as they are.
"""

from __future__ import annotations

import asyncio
import copy
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_runner import register_turn_observer
from kiro_crew.dashboard.person_chats_fabric import is_person_chat
from kiro_crew.dashboard.slot_persistence.restore_inputs import OPEN_SLOTS_FILE
from kiro_crew.dashboard.state import _persistence_for

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot


#: The gateway whose list this is. A later one in this process takes its place.
_GATEWAY: list[DashboardState] = []


def bind(state: DashboardState) -> None:
    """Write the list whenever a turn starts in one of *state*'s chats that it does not name."""
    _GATEWAY[:] = [state]
    register_turn_observer(_turn_starts, _turn_ends)


async def _turn_starts(slot: _ChatSlot, _row: dict[str, Any] | None) -> None:
    (state,) = _GATEWAY
    if state._slots.get(slot.key) is not slot or not is_person_chat(slot):
        return
    written = _persistence_for(state)._open_slots_written
    if written is None or slot.key not in written[1]:
        _write_soon(state)  # The turn does not wait for it.


def _turn_ends(_slot: _ChatSlot) -> None:
    """Nothing to write: the chat stays open."""


def slot_closing(state: DashboardState, slot: _ChatSlot) -> None:
    """*slot* leaves the tabs right after this. Its own line says closed only once its turn has
    ended and the chat is saved, which takes seconds at times."""
    if is_person_chat(slot):
        _write_soon(state)


def _write_soon(state: DashboardState) -> None:
    # A task begins after the step that makes it, so a chat that step closes has left by then.
    task = asyncio.create_task(asyncio.to_thread(_write, state), name="open-tabs-write")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _write(state: DashboardState) -> None:
    """The flush's write, which adds the person's own chats and no other tab. BLOCKING.

    The other tabs join the list with the flush: a start runs a listed worker that has open work
    by itself, and a tab made for one request has mostly left the tabs by then.
    """
    persistence = _persistence_for(state)
    with persistence._open_slots_lock:
        path = persistence._config_dir_provider() / OPEN_SLOTS_FILE
        on_disk = persistence._read_persisted_open_slots(path)
        if on_disk is None:
            return  # It cannot be read just now. The next flush writes it.
        listed = frozenset(on_disk[0])
        tabs = copy.copy(state)  # First: whether the restore still runs is asked before its tabs.
        tabs._slots = {
            name: slot
            for name, slot in list(state._slots.items())
            if name in listed or is_person_chat(slot)
        }
        persistence._persist_open_slots_locked(tabs)
