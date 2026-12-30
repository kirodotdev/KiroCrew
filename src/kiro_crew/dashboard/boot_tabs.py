"""The open tabs this start brings back, read from the registry once for every reader.

:func:`kick` starts the read as soon as the listener accepts. The startup restore
(:func:`tabs_for_restore`) builds from that result instead of reading
``open_slots.json`` again, and anything that must know the saved tabs before the
restore has built them waits for it with :func:`boot_tabs_of`. The read is the
restore's own, done earlier: it opens nothing the restore would not open.

It has two halves, each in a worker thread. The first reads the registry, and on the
loop right after it the tabs become owed (``restoring_open_slot_keys``,
``owed_slot_keys_known``, the new-chat number), so a send naming one is answered
before the second half has run. What was on screen is known from then on too
(:func:`saved_screen`). The second stats each transcript, orders the tabs and
applies the restore budget; :class:`BootTabs` lands when it ends. A staged start leaves
the second half until somebody asks for it: beside the imports it would hold up both.

Neither half can hold the start: each has the limit of any read of the restore
(:class:`~kiro_crew.dashboard.restore_files.RestoreFiles`), and the lines the budget needs
are read without a transcript that gives no answer.

A :class:`BootTabs` says what was on disk at the start and is never brought up to
date. Once the restore has ended, the live slots are the answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kiro_crew import history_patience
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.restore_files import RestoreFiles

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_files import CacheIdentity

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BootTabs:
    """The saved open tabs. Shared by every reader: copy a field before changing it."""

    #: The registry's entries as read: unvalidated, unordered, repeats included. For
    #: counting what the registry listed, never for a path or a lookup.
    raw_keys: list[object]
    #: Every valid entry once, as a slot key: the tab focused at the last shutdown, the
    #: tabs visible beside it, then the rest with the newest transcript first.
    keys: tuple[str, ...]
    #: The transcript each Task Runner result tab names. Every other tab's transcript
    #: follows from its key, so ask :meth:`transcript_key`.
    transcripts: dict[str, str]
    #: False when a registry generation exists and could not be read: ``keys`` is then
    #: the previous generation's, or empty, and tabs may be missing from it.
    known: bool
    #: The tabs an armed auto-nudge loop drives or a restart record names. ``None`` when
    #: the loop store could not be read.
    looped: frozenset[str] | None
    #: Per entry of ``keys``, its transcript's ``ConversationLog.file_identity``.
    stamps: dict[str, CacheIdentity | None]
    #: The entries of ``keys`` the restore builds, in the same order. The others stay in
    #: Older Sessions. A tab whose line says closed, or that has no transcript, can be
    #: in it: the restore reads the line and then builds nothing.
    kept: tuple[str, ...]
    #: The entries of ``kept`` the budget had no place for, kept by what
    #: ``_kept_past_budget`` reads. Before it builds one that only its snooze keeps, the
    #: restore reads the room again (``channel_slot_eligibility.snooze_room``).
    past_budget: frozenset[str] = frozenset()

    def transcript_key(self, key: str) -> str:
        """The history key of tab *key*'s transcript."""
        return cp._open_slot_transcript_key(self.transcripts, key)


@dataclass(frozen=True)
class SavedScreen:
    """What the last gateway's page showed. Known before the tabs are ordered."""

    #: The tab focused at the last shutdown, then the tabs visible beside it.
    keys: tuple[str, ...] = ()
    #: As :attr:`BootTabs.transcripts`.
    transcripts: dict[str, str] = field(default_factory=dict)

    def transcript_key(self, key: str) -> str:
        """The history key of tab *key*'s transcript."""
        return cp._open_slot_transcript_key(self.transcripts, key)


@dataclass(frozen=True)
class _Registry:
    """One read of the registry file."""

    raw: list[object]
    #: The slot keys among *raw*, each once.
    names: tuple[str, ...]
    transcripts: dict[str, str]
    known: bool
    #: The focused and the visible tabs the file records, unvalidated.
    focus: tuple[str, list[str]]

    def screen(self) -> SavedScreen:
        focus, visible = self.focus
        shown = dict.fromkeys(map(cp._sanitize_open_slot_key, (focus, *visible)))
        return SavedScreen(tuple(key for key in shown if key in self.names), self.transcripts)


class _Boot:
    """One dashboard state's read: the task :func:`kick` started and what landed."""

    __slots__ = ("ahead", "began", "began_at", "tabs", "landed", "screen", "screen_known", "wanted")

    def __init__(self) -> None:
        self.ahead: asyncio.Task[None] | None = None
        #: ``time.monotonic`` at :func:`kick`, right after the accept.
        self.began: float | None = None
        #: The same moment as ``time.time``.
        self.began_at: float | None = None
        self.tabs: BootTabs | None = None
        self.landed = asyncio.Event()
        self.screen = SavedScreen()
        self.screen_known = asyncio.Event()
        #: Set once the second half may begin.
        self.wanted = asyncio.Event()

    def land(self, tabs: BootTabs) -> None:
        self.tabs = tabs
        self.landed.set()


_BOOTS: weakref.WeakKeyDictionary[DashboardState, _Boot] = weakref.WeakKeyDictionary()


def _boot_of(state: DashboardState) -> _Boot:
    try:
        return _BOOTS.setdefault(state, _Boot())
    except TypeError:
        # A state that cannot be keyed (no hash, or no weak reference) shares nothing.
        return _Boot()


def kick(state: DashboardState, *, all_of_it: bool = True) -> None:
    """Start reading the open tabs, as a tracked background task.

    Right after the listener accepts and never before it: the read grows with the number of
    open tabs. One read per start: without *all_of_it* it stops after the first half until
    a second call, or a reader, wants the rest.
    """
    boot = _boot_of(state)
    if all_of_it:
        boot.wanted.set()
    if boot.ahead is not None:
        return
    boot.began = time.monotonic()
    boot.began_at = time.time()
    boot.ahead = asyncio.create_task(_read_ahead(state, boot), name="boot-tabs")
    state._background_tasks.add(boot.ahead)
    boot.ahead.add_done_callback(state._background_tasks.discard)


async def boot_tabs_of(state: DashboardState, timeout: float) -> BootTabs | None:
    """The saved open tabs, waiting at most *timeout* seconds for them to land.

    ``None`` when they did not land in time, and at once for a state no startup restore
    fills. A request answered between the accept and :func:`kick` waits like any other.
    """
    boot = _boot_of(state)
    coming = boot.ahead is not None or getattr(state, "slot_list_rebuilding", False) is True
    if boot.tabs is None and coming:
        boot.wanted.set()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(boot.landed.wait(), timeout)
    return boot.tabs


def landed(state: DashboardState) -> BootTabs | None:
    """The saved open tabs if they have landed, without waiting for them."""
    return _boot_of(state).tabs


def when_landed(state: DashboardState, act: Callable[[], None]) -> bool:
    """Call *act* on the loop once the kicked read has ended. False when none is running."""
    ahead = _boot_of(state).ahead
    if ahead is None or ahead.done():
        return False
    ahead.add_done_callback(lambda _read: act())
    return True


def since_accept(state: DashboardState) -> float:
    """The seconds since :func:`kick`; 0 for a state nothing kicked."""
    began = _boot_of(state).began
    return 0.0 if began is None else time.monotonic() - began


def accepted_at(state: DashboardState) -> float:
    """The clock time of :func:`kick`, before which nobody can have closed a chat in this
    process; now for a state nothing kicked."""
    at = _boot_of(state).began_at
    return time.time() if at is None else at


async def saved_screen(state: DashboardState) -> SavedScreen:
    """What the last gateway's page showed, as soon as the kicked read has the registry.

    Empty when nothing kicked a read, or when it failed: :func:`tabs_for_restore` then
    reads again.
    """
    boot = _boot_of(state)
    if boot.ahead is None:
        return boot.screen
    known = asyncio.ensure_future(boot.screen_known.wait())
    try:
        await asyncio.wait({known, boot.ahead}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        known.cancel()
    return boot.screen


async def tabs_for_restore(state: DashboardState) -> BootTabs:
    """What :func:`kick` read, however long it takes, or a read made now.

    Each call uses up the kicked read, so a restore run again reads the registry again.
    Raises what the read raises: a restore must not take a failed read for no tabs.
    """
    boot = _boot_of(state)
    if boot.ahead is not None:
        boot.wanted.set()
        await asyncio.wait({boot.ahead})
        boot.ahead = None
        if boot.tabs is not None:
            return boot.tabs
    tabs = await _read(state)
    boot.land(tabs)
    return tabs


async def _read_ahead(state: DashboardState, boot: _Boot) -> None:
    try:
        boot.land(await _read(state, ahead=True))
    except Exception:
        logger.warning("Could not read the open tabs ahead of the restore", exc_info=True)


async def _read(state: DashboardState, *, ahead: bool = False) -> BootTabs:
    log = state.conversation_log
    if not log:
        # Nothing is persisted in this process, so no tab comes back.
        _publish_owed(state, (), ahead=ahead)
        return BootTabs([], (), {}, True, frozenset(), {}, ())
    files = RestoreFiles()
    try:
        registry = await files.read(_read_registry)
        _publish_owed(state, registry.names, ahead=ahead)
        boot = _boot_of(state)
        boot.screen = registry.screen()
        boot.screen_known.set()
        if ahead:
            await boot.wanted.wait()
        # Read on the loop. It only filters: the restore reads it again (BootTabs.past_budget).
        return await files.read(_arrange, log, registry, room=cp.snooze_room(state))
    finally:
        files.close()


def _publish_owed(state: DashboardState, names: tuple[str, ...], *, ahead: bool) -> None:
    """Mark *names* as tabs the restore still owes. On the loop."""
    settled = getattr(state, "owed_slot_keys_known", None)
    if ahead and settled is not None and settled.is_set():
        # The restore is over without this read (it raised first): it says for good which
        # chats are still loading, and nothing would build a tab named now.
        return
    state.restoring_open_slot_keys = owed_tabs.unlisted(state).union(names)
    if settled is not None:
        settled.set()
    # Past every owed tab, so a chat made from here on cannot take one's number.
    state.reseed_slot_counter()


def _read_registry() -> _Registry:
    """BLOCKING."""
    raw, transcripts, known = cp._read_open_slots_snapshot()
    names = dict.fromkeys(name for name in map(cp._sanitize_open_slot_key, raw) if name)
    return _Registry(raw, tuple(names), transcripts, known, cp._read_open_slot_focus())


def _arrange(log: ConversationLog, registry: _Registry, *, room: bool = True) -> BootTabs:
    """Stat, order and budget the tabs. BLOCKING: one stat per tab.

    *room* is ``channel_slot_eligibility.snooze_room``: without it no tab past the budget
    is kept by its snooze alone.
    """
    transcripts = registry.transcripts
    stamps: dict[str, CacheIdentity | None] = dict.fromkeys(registry.names)
    # A pass, so that the limit of one file is each tab's and not all of them together's.
    stamps.update(
        history_patience.read_each(
            lambda name: log.file_identity(cp._open_slot_transcript_key(transcripts, name)),
            registry.names,
        )
    )
    ordered, looped = cp._open_slot_restore_plan(
        log,
        list(registry.names),
        transcripts,
        budget_room=cp.RESTORE_SLOT_BUDGET,
        stamps=stamps,
        focus=registry.focus,
    )
    keys = tuple(map(str, ordered))
    past_budget: set[str] = set()
    kept = _within_budget(log, keys, transcripts, looped, room=room, past_budget=past_budget)
    return BootTabs(
        raw_keys=registry.raw,
        keys=keys,
        transcripts=transcripts,
        known=registry.known,
        looped=None if looped is None else frozenset(looped),
        stamps=stamps,
        kept=kept,
        past_budget=frozenset(past_budget),
    )


def _within_budget(
    log: ConversationLog,
    keys: tuple[str, ...],
    transcripts: dict[str, str],
    looped: set[str] | None,
    *,
    room: bool = True,
    past_budget: set[str] | None = None,
) -> tuple[str, ...]:
    """The *keys* the restore builds: open ones up to the budget, then only exempt ones.

    BLOCKING, and only past the budget: with no more keys than it, or with the loop store
    unreadable, every key is kept and no transcript is opened. The lines read here stay
    in the log's metadata cache, where the restore finds them. A tab whose file gives no
    answer is not shown to be an ordinary one: it is kept, and takes no place. Each
    exempt key is added to *past_budget*; *room* is :func:`_arrange`'s.
    """
    budget = cp.RESTORE_SLOT_BUDGET
    if looped is None or len(keys) <= budget:
        return keys
    places = budget
    exempt: set[str] = set() if past_budget is None else past_budget

    def _judge(key: str) -> bool:
        nonlocal places
        if places > 0:
            if _builds_a_slot(log, cp._open_slot_transcript_key(transcripts, key)):
                places -= 1
            return True
        if key in looped:
            return True
        if _is_exempt(log, key, transcripts, room=room):
            exempt.add(key)
            return True
        return False

    judged = dict(history_patience.read_each(_judge, keys))
    return tuple(key for key in keys if judged.get(key, True))


def _builds_a_slot(log: ConversationLog, transcript: str) -> bool:
    """Whether the tab takes one of the budget's places: its line says it is open."""
    try:
        meta, _readable = log.get_metadata_status(transcript)
    except Exception:
        logger.debug("Could not read the line of open tab %s", transcript, exc_info=True)
        return False
    return bool(meta) and not meta.get("closed")


def _is_exempt(
    log: ConversationLog, key: str, transcripts: dict[str, str], *, room: bool = True
) -> bool:
    try:
        return cp._kept_past_budget(log, key, transcripts, room=room)
    except Exception:
        # Not shown to be an ordinary tab, so the restore looks at it.
        logger.debug("Could not read the line of open tab %s", key, exc_info=True)
        return True
