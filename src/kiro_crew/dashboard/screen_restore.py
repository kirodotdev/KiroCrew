"""The chats on screen come back first, before the start's own passes and every other chat.

A person who waits for a restarted gateway waits for one chat. The passes that merge channel
transcripts and settle the Bots can take seconds in a large home, and hundreds of other chats
come after them. So :func:`restore_screen` builds at most :data:`SCREEN_TABS` chats before
either: the ones a page shows or asked for, then the ones the last page showed. While the
passes run it builds only a chat somebody asks for (:func:`owed_tabs.ask`).

A Bot's or a channel's chat waits for the passes, which can still change it
(:func:`waits_for_passes`); the open-tab pass that follows takes it first when it was on
screen or asked for.

The passes begin once the requests that read those chats have their answer
(:func:`answers_are_out`): beside a pass that keeps a thread busy, an answer that is made in
a tenth of a second takes half of one.

What this could not read is tried again by the open-tab pass, so nobody is told about it
here. The files of one chat get ``history_patience.OTHERS_WAIT_S`` in all, silent or slow: the
other chats on screen, a click and the passes wait behind them.

A staged start builds the same chats before the rest of the gateway is loaded, and each one
somebody clicks until then (:func:`begin`). :func:`restore_screen` goes on from there: it
builds none of them again, and gives each what only the whole start knows, its approval mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING, Any

from kiro_crew import history_patience
from kiro_crew.dashboard import boot_tabs
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.restore_files import FolderNotAnswering, RestoreFiles

if TYPE_CHECKING:
    from kiro_crew.dashboard.boot_tabs import SavedScreen
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: How many chats are built before the passes. A page shows few at once, and the passes
#: wait for these.
SCREEN_TABS = 8
#: How long the passes wait for the answers that show those chats.
ANSWERS_WAIT_S = 0.5


class _Readers:
    """The requests that read one chat each, from their arrival to their answer."""

    def __init__(self) -> None:
        self.keys: dict[object, str] = {}
        self.answered = asyncio.Event()


_READERS: weakref.WeakKeyDictionary[DashboardState, _Readers] = weakref.WeakKeyDictionary()


@contextlib.contextmanager
def reading(state: DashboardState, key: str) -> Iterator[None]:
    """A person's page reads chat *key* inside this block."""
    readers = _READERS.setdefault(state, _Readers())
    mark = object()
    readers.keys[mark] = key
    try:
        yield
    finally:
        del readers.keys[mark]
        readers.answered.set()


async def answers_are_out(state: DashboardState) -> None:
    """Return once no request still reads a chat that is back, at most
    :data:`ANSWERS_WAIT_S` later."""
    readers = _READERS.get(state)
    if readers is None:
        return
    end = asyncio.get_running_loop().time() + ANSWERS_WAIT_S
    while any(key in state._slots for key in readers.keys.values()):
        readers.answered.clear()
        with contextlib.suppress(asyncio.TimeoutError):
            left = end - asyncio.get_running_loop().time()
            await asyncio.wait_for(readers.answered.wait(), max(0.0, left))
        if asyncio.get_running_loop().time() >= end:
            return


def waits_for_passes(key: str) -> bool:
    """Whether *key* is a Bot's or a channel's chat."""
    from kiro_crew.members import DM_SLOT_KEY_PREFIX
    from kiro_crew.messaging.link import is_channel_session_key

    return key.casefold().startswith(DM_SLOT_KEY_PREFIX) or is_channel_session_key(key)


def _on_screen(state: DashboardState, saved: SavedScreen) -> list[str]:
    from kiro_crew.dashboard.slot_retention import foreground_slot_keys

    shown = dict.fromkeys(
        (*state.restore_front_keys, *foreground_slot_keys(state), *saved.keys),
    )
    first = [key for key in shown if owed_tabs.owes(state, key) and not waits_for_passes(key)]
    return first[:SCREEN_TABS]


class _Early:
    """The chats built here, one at a time, through the open-tab pass's own step.

    *building* is held open around each build. Close it, or let :func:`restore_screen`.
    """

    def __init__(
        self,
        state: DashboardState,
        log: ConversationLog,
        saved: SavedScreen,
        building: Callable[[], contextlib.AbstractContextManager[object]] = contextlib.nullcontext,
    ) -> None:
        self._files = RestoreFiles(limit_s=history_patience.OTHERS_WAIT_S)
        self.run = cp._TabRun(
            state=state,
            conv_log=log,
            # The passes can change the config, so the pass after them reads it again.
            reads=cp.RestoreReads(),
            files=self._files,
            on_restored=None,
            unrestored=set(),
            dropped=set(),
            pending_backfills=[],
            preserve_remote_only=cp._transcripts_may_be_remote_only(),
            closed_since=boot_tabs.accepted_at(state),
        )
        self._saved = saved
        self._building = building
        self.built: list[str] = []
        #: The chats that gave no answer here: the open-tab pass is next to try them.
        self.unread: list[str] = []
        # Held until :meth:`close`, so a flush only adds to the open-tab registry
        # (``restore_drivers``).
        state.restoring_open_slots = True

    def close(self) -> None:
        self.run.state.restoring_open_slots = False
        self._files.close()

    async def build(self, key: str) -> None:
        run = self.run
        if key in run.state._slots:
            owed_tabs.settle(run.state, key)
            return
        try:
            with self._building():
                await self._files.in_turn(
                    key,
                    cp._restore_one_tab(
                        run, key, self._saved.transcript_key(key), lazy=False, final=False
                    ),
                )
        except FolderNotAnswering:
            # The open-tab pass, with its own limit, says whether the start has failed.
            run.unrestored.add(key)
        if key in run.unrestored:
            self.unread.append(key)
        elif key in run.state._slots:
            self.built.append(key)
        await asyncio.sleep(0)

    def may_build(self, key: str) -> bool:
        return not waits_for_passes(key) and key not in self.unread

    async def build_screen(self) -> None:
        state = self.run.state
        for key in _on_screen(state, self._saved):
            if self._files.no_answers:
                # The disk is slow or away: the passes do not wait for more of the same.
                break
            if key in self.unread:
                continue
            # As if somebody had asked: a worker on screen then follows its creator's mode.
            owed_tabs.ask(state, key)
            await self.build(key)


async def _asked_during(state: DashboardState, work: asyncio.Future[Any], early: _Early) -> None:
    """Build each chat somebody asks for, until *work* is over."""
    while not work.done():
        key = owed_tabs.take_asked(state, early.may_build)
        if key is not None:
            await early.build(key)
            # The paced list of the restore may be seconds away.
            state.push_slots_update()
            continue
        asked = asyncio.ensure_future(owed_tabs.next_ask(state))
        try:
            await asyncio.wait({work, asked}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            asked.cancel()


class _Ahead:
    """The builder of a staged start, until :func:`restore_screen` goes on from it."""

    def __init__(self) -> None:
        self.over = asyncio.Event()
        self.task: asyncio.Task[_Early]

    async def hand_over(self) -> _Early | None:
        """What it built, once the chat it is at is done; ``None`` when it failed."""
        self.over.set()
        try:
            return await self.task
        except Exception:
            logger.warning("The first chats could not be built ahead of the start", exc_info=True)
            return None


_AHEAD: weakref.WeakKeyDictionary[DashboardState, _Ahead] = weakref.WeakKeyDictionary()


def begin(
    state: DashboardState, building: Callable[[], contextlib.AbstractContextManager[object]]
) -> None:
    """Build the chats on screen now, and then each one somebody asks for, in a tracked task
    until :func:`restore_screen` goes on from it.

    For a start whose page is answered before the rest of the gateway is loaded. *building*
    is held open around each build, so that work nobody waits for can step aside.
    """
    log = state.conversation_log
    assert log is not None
    ahead = _AHEAD[state] = _Ahead()

    async def work() -> _Early:
        early = _Early(state, log, await boot_tabs.saved_screen(state), building)
        try:
            # No page is connected yet: the first list is the one ``restore_screen`` sends.
            with state.drop_slots_push():
                await early.build_screen()
                waiting = asyncio.ensure_future(ahead.over.wait())
                try:
                    await _asked_during(state, waiting, early)
                finally:
                    waiting.cancel()
        except BaseException:
            early.close()
            raise
        return early

    ahead.task = asyncio.create_task(work(), name="first-chats")
    state._background_tasks.add(ahead.task)
    ahead.task.add_done_callback(state._background_tasks.discard)
    # Its error is told where the chats are asked for (``_Ahead.hand_over``).
    ahead.task.add_done_callback(lambda task: task.cancelled() or task.exception())


async def restore_screen(
    state: DashboardState,
    *,
    on_restored: Callable[[str], Awaitable[None]],
    on_screen: Callable[[], None],
    passes: Callable[[], Awaitable[None]],
) -> frozenset[str]:
    """Build the chats on screen, call *on_screen*, then run *passes* to their end.

    Goes on from :func:`begin` in a start that has called it. Returns the chats it could not
    read, for the pass that is next to try them. Raises what *passes* raises. Cancelled, it
    stops waiting for them.
    """
    log = state.conversation_log
    if not log:
        on_screen()
        await passes()
        return frozenset()
    ahead = _AHEAD.pop(state, None)
    early = await ahead.hand_over() if ahead is not None else None
    if early is None:
        early = _Early(state, log, await boot_tabs.saved_screen(state))
    run = early.run
    try:
        run.on_restored = on_restored
        for key in early.built:
            if key in state._slots:
                await on_restored(key)
        await early.build_screen()
        if run.restored > 1:
            # The first one's list went out with it.
            state.push_slots_update()
        on_screen()
        await answers_are_out(state)
        work = asyncio.ensure_future(passes())
        try:
            await _asked_during(state, work, early)
        finally:
            if not work.done():
                work.cancel()
                await asyncio.wait({work})
        await work
        await cp._commit_tab_id_backfills(
            state,
            run.pending_backfills,
            driver="restore_screen",
            limit_s=history_patience.OTHERS_WAIT_S,
        )
        for key in early.unread:
            owed_tabs.ask(state, key)
        return frozenset(early.unread)
    finally:
        early.close()
