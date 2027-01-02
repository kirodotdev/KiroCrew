"""The merges of the leftover channel copies at a start, and who waits for one that ends late.

The start knows every copy before it opens one, and goes on once all are merged or the chats
have waited long enough (:func:`run`): a merge can wait for a silent or slow file, for a lock,
or in its write. The chat of a copy waits for its merge (:func:`into`): built before it, it
would miss the turns only the copy holds. No other chat does. The end of the restore waits for
all of them (:func:`under_way`): what reads the channels' transcripts after it finds them
merged, or as whole as this start can make them. Each has the time the files of one chat get in
all, from its turn, and is given up then, wherever it is stuck. On the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import weakref
from collections.abc import Iterable
from typing import TYPE_CHECKING

from kiro_crew.channel_transcript_migration import LeftoverCopy, leftover_copies, merge_copy
from kiro_crew.dashboard.restore_files import RestoreFiles
from kiro_crew.history_files import transcript_stems
from kiro_crew.history_patience import OTHERS_WAIT_S, READ_LIMIT_S

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: How many run at once. A merge keeps a processor busy, so more of them would only use up each
#: other's time, and the memory for both files of each.
_AT_ONCE = 4
#: Per start, each merge with the transcript it goes into. One can have several copies.
_LATE: weakref.WeakKeyDictionary[DashboardState, list[tuple[str, asyncio.Task[bool]]]] = (
    weakref.WeakKeyDictionary()
)


async def run(state: DashboardState, claimed: frozenset[str], *, remove: bool) -> None:
    """Merge every leftover copy, and return once all of them have ended or the other chats
    have waited for as long as they may. *claimed* are the ``dashboard_slots`` of
    :func:`leftover_copies`."""
    begin(state, await asyncio.to_thread(leftover_copies, dashboard_slots=claimed), remove=remove)
    if merges := under_way(state):
        await asyncio.wait(merges, timeout=OTHERS_WAIT_S)


def begin(state: DashboardState, copies: Iterable[LeftoverCopy], *, remove: bool) -> None:
    """Merge each of *copies* in a tracked task, with the time the files of a chat get."""
    late = _LATE.setdefault(state, [])
    turns = asyncio.Semaphore(_AT_ONCE)
    #: Two copies of one chat go in one after the other: which of them its line follows is
    #: decided by their names, not by which file answers first.
    last: dict[str, asyncio.Task[bool]] = {}

    async def _at_its_turn(copy: LeftoverCopy, before: asyncio.Task[bool] | None) -> bool:
        if before is not None:
            await asyncio.wait({before})
        async with turns:
            return await _merge(copy, remove=remove)

    for copy in copies:
        merge = _at_its_turn(copy, last.get(copy.channel_stem))
        task = last[copy.channel_stem] = asyncio.create_task(merge, name="late-merge")
        late.append((copy.channel_stem, task))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


async def _merge(copy: LeftoverCopy, *, remove: bool) -> bool:
    """Merge *copy* for ``READ_LIMIT_S`` at most, and say whether it is gone. One that is stuck
    longer keeps its thread, which is not the loop's, and starts no write once it goes on."""
    given_up = threading.Event()
    files = RestoreFiles(limit_s=math.inf)
    try:
        return await asyncio.wait_for(
            files.read(merge_copy, None, copy, remove=remove, given_up=given_up.is_set),
            READ_LIMIT_S,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "The start goes on without merging %s into %s, which has not ended within %.0fs; "
            "the copy stays for the next start",
            copy.stem,
            copy.channel_stem,
            READ_LIMIT_S,
        )
        return False
    finally:
        given_up.set()
        files.close()


def into(state: DashboardState, history_key: str) -> set[asyncio.Task[bool]]:
    """The merges into the transcript of *history_key* that have not ended."""
    if not _LATE:
        return set()
    stems = transcript_stems(history_key)
    return {merge for stem, merge in _LATE.get(state, ()) if stem in stems and not merge.done()}


def under_way(state: DashboardState) -> set[asyncio.Task[bool]]:
    """The merges of this start that have not ended. Each has a limit."""
    if not _LATE:
        return set()
    return {merge for _stem, merge in _LATE.get(state, ()) if not merge.done()}
