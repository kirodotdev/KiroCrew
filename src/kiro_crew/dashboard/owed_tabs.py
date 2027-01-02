"""The saved open tabs the startup restore has not built yet, and who waits for one.

From the read of the open-tab registry (:mod:`kiro_crew.dashboard.boot_tabs`) until the
restore ends, a saved tab is a key in ``DashboardState.restoring_open_slot_keys`` with no
slot. A request naming one must not answer "no such chat", and must not create a chat
under its key. It asks for the tab here (:func:`ask`) and waits (:func:`wait_for_tab`):
the restore builds an asked-for tab next, whatever its budget, says how each tab ended
(:func:`settle`), and says when it is over (:func:`end`). A waiter then goes on with its
normal work on the built slot.

A filed or pinned chat can be open though the registry does not list it. The restore's
second pass names those (:func:`name_unlisted`); one a request names before that is judged
by its own line, and owed from then on.

**"No slot" means "closed" only once the restore has ended.** A restore that is stopped, or
that fails for good, is :func:`abort`-ed instead: its unbuilt tabs stay owed, and whoever
asks for one is told :data:`LOADING` for as long as this process still answers. A tab whose
file could not be read is read again when somebody names it after the end.

**One builder per saved chat.** Every other code path that puts a chat under a saved name
(a reopen, a cron tab, an app's slot) waits first (:func:`until_not_owed`) and then finds the
restore's slot. :func:`refuses_create` is the guard behind them: a named create on an owed
key raises :class:`ChatStillLoading`, except inside :func:`building`.

A wait costs one future per tab, shared by every request naming it, and a caller that
gives up or goes away never stops the build. The changes and messages for one chat wait
in one line (:func:`wait_in_line`), so two of them never change places, and a Stop
(:func:`stop`) drops the messages in it. Everything here runs on the event loop, but
:func:`coming`, :func:`coming_transcripts`, :func:`unread_transcripts`,
:func:`coming_count` and :func:`over`, which only read, may run on a worker.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
import weakref
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: How one saved tab ended, or how a wait for it did.
Outcome = Literal["built", "absent", "loading", "stopped"]
#: The tab has its slot.
BUILT: Outcome = "built"
#: No slot comes: the tab is closed, deleted or left in Older Sessions, or no restore owes it.
ABSENT: Outcome = "absent"
#: Not built in time, or its transcript could not be read.
LOADING: Outcome = "loading"
#: The chat was stopped while a message for it waited (:func:`wait_in_line`). Not to be sent
#: again: the Stop was pressed to prevent it.
STOPPED: Outcome = "stopped"

#: How many slots the open-tab restore fills before it stops building ordinary
#: tabs. Below ``MAX_LIVE_SLOTS`` so a fresh boot leaves room for new chats.
RESTORE_SLOT_BUDGET = 400

#: How long a request that reads one chat waits for its tab.
OPEN_WAIT_SECONDS = 15.0
#: How long a request that changes one chat, or every chat, waits.
CHANGE_WAIT_SECONDS = 8.0
#: How long a send or a create naming a saved tab waits. Below the dashboard's own send
#: abort (``SEND_ABORT_MS`` in website/src/chat-core/transport/sendTurn.ts), so the
#: answer reaches the page before it gives up on the request.
SEND_WAIT_SECONDS = 6.0
#: How long work nobody waits on (a schedule's tab, a finished run's result) waits.
WORK_WAIT_SECONDS = 60.0
#: How long the one read that tells an older session from a chat still coming may take.
_LINE_WAIT_SECONDS = 2.0
#: How long :func:`read_again_if_due` leaves an unchanged chat alone after a failed read.
REREAD_PAUSE_SECONDS = 10.0
#: The file of a chat whose last look at it failed: no identity equals it.
_NOT_LOOKED_AT = object()
#: The pauses before the restore is tried again after an error. After the last try the
#: start has failed.
RETRY_PAUSES_S = (1.0, 5.0)


class ChatStillLoading(ValueError):
    """A saved chat this start has not built yet was about to be built by someone else.

    Nothing was done: the chat is there and the caller asks again.
    """

    def __init__(self) -> None:
        super().__init__("Session is still loading")


class StoppedBeforeStart(ValueError):
    """The chat was stopped while a message for it waited. Nothing was done, and nobody
    repeats it: that would start the turn the Stop prevented."""

    def __init__(self) -> None:
        super().__init__("The session was stopped before this could start")


class _Line:
    """The changes and messages waiting for one chat. They are refused together."""

    __slots__ = ("over", "stops", "until")

    def __init__(self, until: float) -> None:
        #: When the first of them has waited long enough, on the loop's clock.
        self.until = until
        #: That time ran out: everything in the line is refused.
        self.over = False
        #: How often the chat was stopped while they waited.
        self.stops = 0


class _Owed:
    """One dashboard state's waiters, and what the restore has said so far."""

    __slots__ = (
        "aborted",
        "asked",
        "asks",
        "building",
        "checking",
        "ended",
        "expected",
        "lines",
        "rereading",
        "settled",
        "tried",
        "unlisted",
        "unlisted_named",
        "unread",
        "waiting",
    )

    def __init__(self) -> None:
        #: A startup restore fills this state (:func:`expect`).
        self.expected = False
        #: The restore stopped before its end: a tab with no slot is "loading", never "gone".
        self.aborted = False
        #: Tabs someone asked for: built whatever the restore budget.
        self.asked: set[str] = set()
        #: Set by each :func:`ask`, for a restore that has no tab to build until then.
        self.asks = asyncio.Event()
        #: Tabs the restore is done with. A key stays out while the restore could still
        #: build it, so a tab left out by the budget is answered at the pass's end.
        self.settled: dict[str, Outcome] = {}
        self.waiting: dict[str, asyncio.Future[Outcome]] = {}
        #: The changes and messages waiting for a chat (:func:`wait_in_line`).
        self.lines: dict[str, _Line] = {}
        #: No more tabs are built: the restore has ended, or was aborted.
        self.ended = asyncio.Event()
        #: The owed tabs the registry does not list, and whether the restore has named
        #: every one of them.
        self.unlisted: frozenset[str] = frozenset()
        self.unlisted_named = False
        #: The tabs the restore is putting in the slot table right now.
        self.building: set[str] = set()
        #: The tabs whose file a completed restore could not read, and who is reading
        #: one of them again, or only looks whether that is due.
        self.unread: set[str] = set()
        self.rereading: dict[str, asyncio.Task[Outcome]] = {}
        self.checking: dict[str, asyncio.Task[None]] = {}
        #: The file of each as its last such read found it, and when that read may be
        #: repeated on the same file: never for a damaged line.
        self.tried: dict[str, tuple[object, float]] = {}

    def future(self, key: str) -> asyncio.Future[Outcome]:
        found = self.waiting.get(key)
        if found is None:
            found = self.waiting[key] = asyncio.get_running_loop().create_future()
        return found


_OWED: weakref.WeakKeyDictionary[DashboardState, _Owed] = weakref.WeakKeyDictionary()


def _owed_of(state: DashboardState) -> _Owed:
    try:
        return _OWED.setdefault(state, _Owed())
    except TypeError:
        # A state that cannot be keyed (no hash, or no weak reference) shares nothing.
        return _Owed()


def _built(state: DashboardState, key: str) -> bool:
    under_construction = getattr(state, "_slots_under_construction", ())
    return key in getattr(state, "_slots", ()) and key not in under_construction


def expect(state: DashboardState) -> None:
    """A startup restore will fill *state*: until it ends, no slot proves nothing."""
    _owed_of(state).expected = True


def expected(state: DashboardState | None) -> bool:
    """Whether a startup restore fills *state*, whatever has come of it."""
    return state is not None and _owed_of(state).expected


def over(state: DashboardState) -> bool:
    """Whether a chat with no slot is closed: no restore fills *state*, or it has ended."""
    owed = _owed_of(state)
    if owed.aborted:
        return False
    coming_back = owed.expected or getattr(state, "slot_list_rebuilding", False) is True
    return owed.ended.is_set() or not coming_back


def _keys_unread(state: DashboardState) -> bool:
    """Whether a startup restore is coming and which tabs it owes is not known yet."""
    return not over(state) and not state.owed_slot_keys_known.is_set()


def owes(state: DashboardState, key: object) -> bool:
    """Whether *key* is a saved tab with no slot that the restore can still build."""
    return (
        isinstance(key, str)
        and key in getattr(state, "restoring_open_slot_keys", ())
        and not _built(state, key)
        and key not in _owed_of(state).settled
    )


def may_come(state: DashboardState, key: object) -> bool:
    """Whether *key* is a tab that is still to be built: it is owed (:func:`owes`), or
    which tabs are owed is not known yet. For a chat that is not known to be one, see
    :func:`may_come_back`."""
    return owes(state, key) or (
        isinstance(key, str) and _keys_unread(state) and not _built(state, key)
    )


def unsettled(state: DashboardState, key: str) -> bool:
    """Whether *key* is an owed tab the restore has not said how it ended, built or not."""
    owed = getattr(state, "restoring_open_slot_keys", ())
    return key in owed and key not in _owed_of(state).settled


def _not_back(state: DashboardState, key: str) -> bool:
    """Whether *key* is an owed tab the restore has not built and has not shown to be gone.

    One it has built is nobody's to bring back: with no slot, somebody closed it since."""
    owed = getattr(state, "restoring_open_slot_keys", ())
    return key in owed and _owed_of(state).settled.get(key, LOADING) == LOADING


@contextlib.contextmanager
def building(state: DashboardState, key: str) -> Iterator[None]:
    """The restore creates the slot of tab *key* inside this block."""
    mark = _owed_of(state).building
    mark.add(key)
    try:
        yield
    finally:
        mark.discard(key)


def refuses_create(state: DashboardState, key: str) -> bool:
    """Whether a named create on *key* would put a new chat over a saved one.

    True for a tab the restore can still build or could not read, and for every name while
    the registry has not been read: any of them may be saved. Never for the restore itself,
    nor for a tab it has built that was closed since: opening that one again is a new build.
    """
    if over(state) or key in _owed_of(state).building or _built(state, key):
        return False
    return not state.owed_slot_keys_known.is_set() or _not_back(state, key)


def ask(state: DashboardState, key: str) -> None:
    """Have the restore build tab *key* next, past its budget too.

    The latest asked-for tab goes first: it is the one a person looks at. Nothing
    happens for a tab the restore does not owe.
    """
    if not owes(state, key):
        return
    owed = _owed_of(state)
    owed.asked.add(key)
    owed.asks.set()
    front = state.restore_front_keys
    if key in front:
        front.remove(key)
    front.insert(0, key)


def asked_for(state: DashboardState, key: str) -> bool:
    """Whether someone asked for tab *key* (:func:`ask`)."""
    return key in _owed_of(state).asked


def settle(state: DashboardState, key: str, missing: Outcome = ABSENT) -> None:
    """The restore is done with tab *key*: answer everyone waiting for it.

    :data:`BUILT` when the tab has its slot, else *missing*: :data:`LOADING` for a tab
    that was not shown to be gone.
    """
    owed = _owed_of(state)
    outcome = owed.settled[key] = BUILT if _built(state, key) else missing
    future = owed.waiting.pop(key, None)
    if future is not None and not future.done():
        future.set_result(outcome)


def try_again(state: DashboardState) -> None:
    """The restore starts over after an error: a tab it could not read has another chance."""
    owed = _owed_of(state)
    owed.settled = {key: how for key, how in owed.settled.items() if how != LOADING}


def owe_unlisted(state: DashboardState, keys: Iterable[str]) -> None:
    """The restore builds *keys* too, though the registry does not list them."""
    owed = _owed_of(state)
    owed.unlisted = owed.unlisted.union(keys)
    state.restoring_open_slot_keys = owed.unlisted.union(state.restoring_open_slot_keys)


def unlisted(state: DashboardState) -> frozenset[str]:
    """The tabs :func:`owe_unlisted` added."""
    return _owed_of(state).unlisted


def name_unlisted(state: DashboardState, keys: Iterable[str]) -> None:
    """*keys* are all the tabs the registry does not list that are still to build."""
    owed = _owed_of(state)
    named = frozenset(keys)
    before = owed.unlisted
    owe_unlisted(state, named)
    owed.unlisted_named = True
    for key in before - named:
        if key not in owed.settled:
            # Closed, unfiled or deleted since a request named it.
            settle(state, key)


def restored(state: DashboardState) -> frozenset[str]:
    """The tabs this start's restore has brought back so far. Empty once it has ended."""
    return frozenset(key for key, how in _owed_of(state).settled.items() if how == BUILT)


def was_built(state: DashboardState, key: str) -> bool:
    """Whether this start's restore has brought tab *key* back, whatever became of it since."""
    return _owed_of(state).settled.get(key) == BUILT


def take_asked(state: DashboardState, among: Callable[[str], bool]) -> str | None:
    """The tab asked for last of those *among* admits, taken out of the queue."""
    _owed_of(state).asks.clear()
    for key in state.restore_front_keys:
        if owes(state, key) and among(key):
            state.restore_front_keys.remove(key)
            return key
    return None


async def next_ask(state: DashboardState) -> None:
    """Return once a tab was asked for (:func:`ask`) after the last :func:`take_asked`."""
    await _owed_of(state).asks.wait()


def _answer_all(state: DashboardState, owed: _Owed) -> None:
    for key, future in owed.waiting.items():
        if not future.done():
            future.set_result(BUILT if _built(state, key) else owed.settled.get(key, LOADING))
    owed.waiting.clear()
    owed.lines.clear()


def end(state: DashboardState) -> None:
    """The restore is over: answer whoever still waits, and owe nothing more."""
    owed = _owed_of(state)
    _answer_all(state, owed)
    owed.unread = {key for key, how in owed.settled.items() if how == LOADING}
    owed.settled.clear()
    owed.asked.clear()
    owed.unlisted = frozenset()
    owed.unlisted_named = True
    state.restore_front_keys = []
    owed.ended.set()


def abort(state: DashboardState) -> None:
    """The restore stopped before its end: whoever waits, or asks from now on, is told "loading".

    The unbuilt tabs stay owed and join ``unrestored_slot_keys``, which every write of the
    open-tab registry keeps.
    """
    owed = _owed_of(state)
    owed.aborted = True
    unbuilt = {
        key
        for key in state.restoring_open_slot_keys
        if not _built(state, key) and _not_back(state, key)
    }
    state.unrestored_slot_keys = unbuilt.union(state.unrestored_slot_keys)
    _answer_all(state, owed)
    owed.ended.set()


def _later_pass_builds(log: ConversationLog, key: str) -> bool | None:
    """Whether the restore's second pass builds chat *key*, by its line. BLOCKING.

    The pass's own rule (``recent_candidates.recent_session_wanted``) on the one chat a request
    names. ``None`` when the line could not be read.
    """
    # circular import: chat_persistence -> state -> slot_directory -> owed_tabs
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.chat_utils import _history_key_for, slot_transcript_key

    history_key = _history_key_for(key)
    if slot_transcript_key(key) != history_key:
        # A channel's or a schedule's chat: that pass takes the dashboard's own.
        return False
    meta, readable = log.get_metadata_status(history_key)
    if not readable:
        return None
    if not meta:
        return False
    cfg = cp._load_restore_cfg()
    recent = cfg is not None and cfg.dashboard.restore_sessions
    minutes = cfg.dashboard.restore_window_minutes if cfg is not None and recent else 0
    return cp.recent_session_wanted(
        meta,
        {"modified": log.session_mtime(history_key) or 0},
        folders_only=not recent,
        cutoff=time.time() - minutes * 60 if minutes > 0 else None,
    )


async def _judge_unlisted(state: DashboardState, key: str) -> Outcome | None:
    """What a key the registry does not list is, before the second pass has named its chats.

    ``None`` when the tab is owed from here on.
    """
    log = getattr(state, "conversation_log", None)
    if _owed_of(state).unlisted_named or over(state) or not log:
        return ABSENT
    try:
        builds = await asyncio.wait_for(
            asyncio.to_thread(_later_pass_builds, log, key), _LINE_WAIT_SECONDS
        )
    except asyncio.TimeoutError:
        builds = None
    if _built(state, key):
        return BUILT
    if _owed_of(state).aborted or builds is None:
        return LOADING
    if key in state.restoring_open_slot_keys:
        return None
    if not builds or _owed_of(state).unlisted_named or over(state):
        return ABSENT
    owe_unlisted(state, (key,))
    return None


def unread(state: DashboardState, key: str) -> bool:
    """Whether *key* is a chat this start could not read, still with no slot."""
    return key in _owed_of(state).unread and not _built(state, key)


def unread_keys(state: DashboardState) -> list[str]:
    """The chats this start could not read, still with no slot (:func:`unread`)."""
    return [key for key in _owed_of(state).unread if not _built(state, key)]


def any_unread(state: DashboardState) -> bool:
    """Whether the restore ended without some chat it could not read (:func:`unread`)."""
    return bool(_owed_of(state).unread)


def let_go(state: DashboardState, key: str) -> None:
    """Chat *key* is closed or deleted: nothing keeps it as an open one that was not read."""
    _owed_of(state).unread.discard(key)
    kept = getattr(state, "unrestored_slot_keys", ())
    if isinstance(kept, set):
        # In place: a restore that still runs adds what it cannot read to this very set.
        kept.discard(key)


def may_come_back(state: DashboardState, key: str) -> bool:
    """Whether a wait for *key* could still find a chat with no slot. False costs no read."""
    return (
        not over(state)
        or key in getattr(state, "restoring_open_slot_keys", ())
        or unread(state, key)
    )


async def _build_unread(state: DashboardState, key: str) -> Outcome:
    # circular import: chat_persistence -> state -> slot_directory -> owed_tabs
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.chat_utils import slot_transcript_key
    from kiro_crew.dashboard.restore_files import RestoreFiles
    from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT

    log = state.conversation_log
    assert log is not None  # the restore read its files
    files = RestoreFiles(limit_s=math.inf)
    found, pause = None, REREAD_PAUSE_SECONDS
    try:
        transcript = slot_transcript_key(key)
        found = await files.read(log.file_identity, transcript)
        meta, readable = await files.read(log.get_metadata_status, transcript)
        if not readable:
            # A damaged line never becomes readable: "loading" would be the answer for ever.
            line = await files.read(log.metadata_line_state, transcript)
            if line != METADATA_LINE_CORRUPT:
                return LOADING
            pause = math.inf
            return ABSENT
        if await cp.rehydrate_slot_from_history_async(state, key) is not None:
            return BUILT
        if meta and not meta.get("closed"):
            return LOADING
    except Exception:
        logger.warning("saved chat %s still cannot be read", key, exc_info=True)
        return LOADING
    finally:
        files.close()
        _owed_of(state).tried[key] = (found, time.monotonic() + pause)
    let_go(state, key)
    return ABSENT


async def _read_again(state: DashboardState, key: str, timeout: float) -> Outcome:
    """Build a chat this start could not read, now that somebody names it.

    One read per chat however many ask, and no caller's end stops it: a file that still does
    not answer costs one thread, not one per click.
    """
    owed = _owed_of(state)
    task = owed.rereading.get(key)
    if task is None:
        task = owed.rereading[key] = asyncio.create_task(_build_unread(state, key))
        task.add_done_callback(lambda _done: owed.rereading.pop(key, None))
    await asyncio.wait({task}, timeout=timeout)
    if _built(state, key):
        return BUILT
    return task.result() if task.done() and not task.cancelled() else LOADING


def read_again_if_due(state: DashboardState, key: str) -> None:
    """Start another read of the unread chat *key* behind the caller, when it can end otherwise.

    For a reader that asks again and again. The first call reads; after that only a file that
    changed is read, or one whose read failed :data:`REREAD_PAUSE_SECONDS` ago. Any other
    call costs one ``stat``, whatever the size of the file. The caller waits for neither: a
    file that does not answer costs one thread, however often it asks.
    """
    owed = _owed_of(state)
    if key in owed.checking or key in owed.rereading or not unread(state, key):
        return
    found, again_at = owed.tried.get(key, (None, 0.0))
    if found is _NOT_LOOKED_AT and time.monotonic() < again_at:
        return
    task = owed.checking[key] = asyncio.create_task(_read_if_due(state, key))
    task.add_done_callback(lambda _done: owed.checking.pop(key, None))


async def _read_if_due(state: DashboardState, key: str) -> None:
    """The work of :func:`read_again_if_due`. A look that fails is a read that failed."""
    # circular import: chat_utils -> state -> slot_directory -> owed_tabs
    from kiro_crew.dashboard.chat_utils import slot_transcript_key
    from kiro_crew.dashboard.restore_files import RestoreFiles

    log = state.conversation_log
    if log is None:
        return
    found, again_at = _owed_of(state).tried.get(key, (None, 0.0))
    if time.monotonic() < again_at:
        # A thread of its own: a file that does not answer takes none from the shared pool.
        files = RestoreFiles(limit_s=math.inf)
        try:
            if await files.read(log.file_identity, slot_transcript_key(key)) == found:
                return
        except Exception:
            logger.warning("the file of saved chat %s was not looked at", key, exc_info=True)
            again_at = time.monotonic() + REREAD_PAUSE_SECONDS
            _owed_of(state).tried[key] = (_NOT_LOOKED_AT, again_at)
            return
        finally:
            files.close()
    if unread(state, key):
        await _read_again(state, key, 0)


async def wait_for_tab(state: DashboardState, key: str, timeout: float) -> Outcome:
    """Wait at most *timeout* seconds until the restore has built the saved tab *key*.

    At once :data:`BUILT` for a chat that has its slot and :data:`ABSENT` for a key no
    restore owes, so a caller may ask for any key. The wait asks for the tab
    (:func:`ask`). It starts at the accept: while the registry is still being read, any
    key may be a saved tab. A key the registry does not list costs one read of its line
    while the restore runs: a filed or pinned chat is coming back, an older session is not.
    """
    if _built(state, key):
        return BUILT
    owed = _owed_of(state)
    if owed.aborted:
        return LOADING
    if key in owed.unread:
        return await _read_again(state, key, timeout)
    deadline = asyncio.get_running_loop().time() + timeout
    if _keys_unread(state):
        try:
            await asyncio.wait_for(state.owed_slot_keys_known.wait(), timeout)
        except asyncio.TimeoutError:
            return LOADING
        if _built(state, key):
            return BUILT
        if owed.aborted:
            return LOADING
    if key not in getattr(state, "restoring_open_slot_keys", ()):
        judged = await _judge_unlisted(state, key)
        if judged is not None:
            return judged
    if key in owed.settled:
        return owed.settled[key]
    ask(state, key)
    future = owed.future(key)
    # ``wait``, not ``wait_for``: the future is every waiter's, so one caller's timeout or
    # cancellation must not cancel it.
    await asyncio.wait({future}, timeout=max(0.0, deadline - asyncio.get_running_loop().time()))
    if _built(state, key):
        return BUILT
    return future.result() if future.done() else LOADING


async def wait_in_line(
    state: DashboardState, key: str, timeout: float, *, message: bool = False
) -> Outcome:
    """:func:`wait_for_tab` for a request that changes the chat *key* or sends to it.

    They form one line with one end, set by its first: refused together, so a later one is
    never carried out ahead of an earlier one that was refused and is asked again. A
    *message* whose chat is stopped while it waits (:func:`stop`) is :data:`STOPPED`, also
    when the line's time runs out: it must not start a turn after the Stop pressed to
    prevent it.
    """
    if _built(state, key) or not may_come_back(state, key):
        return await wait_for_tab(state, key, timeout)
    lines = _owed_of(state).lines
    now = asyncio.get_running_loop().time()
    line = lines.setdefault(key, _Line(now + timeout))
    stops = line.stops
    outcome = await wait_for_tab(state, key, max(0.0, line.until - now))
    if outcome == LOADING:
        line.over = True
    if lines.get(key) is line:
        del lines[key]
    if message and line.stops != stops:
        return STOPPED
    return LOADING if line.over else outcome


def stop(state: DashboardState, key: str) -> None:
    """The chat *key* is being stopped: the messages waiting for it are not delivered."""
    line = _owed_of(state).lines.get(key)
    if line is not None:
        line.stops += 1


async def until_not_owed(
    state: DashboardState, key: str, timeout: float = OPEN_WAIT_SECONDS
) -> None:
    """Return once the caller may look *key* up and build it: no restore owes it any more.

    For a code path that puts a chat under a name that may be saved. The restore's slot is
    there when it built one. :class:`ChatStillLoading` when the time runs out, or the restore
    stopped or could not read the chat.
    """
    if over(state) or await wait_for_tab(state, key, timeout) != LOADING:
        return
    raise ChatStillLoading()


async def until_settled(state: DashboardState, key: str) -> bool:
    """Wait as long as the restore takes for the saved chat *key*, for a result that is
    delivered once and never again. False when the restore stopped first.

    The chat is asked for, so it is one of the next. One the restore could not read is read
    again once the others are back; with no slot then, the caller goes on without it.
    """
    while await wait_for_tab(state, key, WORK_WAIT_SECONDS) == LOADING and not over(state):
        if not await wait_for_all(state, None):
            return False
    return True


async def wait_for_all(state: DashboardState, timeout: float | None) -> bool:
    """Wait at most *timeout* seconds for the restore to end; whether it has.

    For a request that acts on every chat, and with no *timeout* for background work that
    does. True at once for a state no restore fills, and
    False at once after :func:`abort`.
    """
    if not over(state):
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(_owed_of(state).ended.wait(), timeout)
    return over(state)


def when_built(state: DashboardState, key: str, act: Callable[[], None]) -> bool:
    """Call *act* on the loop once the restore has built tab *key*.

    Whether *act* was kept: never for a tab the restore does not owe, or that already has
    its slot. *act* is dropped when the tab ends any other way.
    """
    if not may_come(state, key):
        return False

    def _done(future: asyncio.Future[Outcome]) -> None:
        if not future.cancelled() and future.result() == BUILT:
            act()

    _owed_of(state).future(key).add_done_callback(_done)
    return True


def coming(state: DashboardState) -> tuple[str, ...]:
    """The saved tabs with no slot that this start still builds.

    Leaves out every tab the restore is done with: closed or gone, or built and let go
    of since. Only one it could not read stays. Leaves out one past the restore budget
    nobody asked for, too: that one is in Older Sessions.
    """
    keys = getattr(state, "restoring_open_slot_keys", ())
    if not isinstance(keys, frozenset) or not keys:
        return ()
    from kiro_crew.dashboard import boot_tabs

    tabs = boot_tabs.landed(state)
    owed = _owed_of(state)
    planned = keys if tabs is None else owed.asked.union(tabs.kept, owed.unlisted)
    return tuple(
        key for key in keys if key in planned and key not in state._slots and _not_back(state, key)
    )


def coming_count(state: DashboardState) -> int:
    """How many slots this start still adds, for a limit on how many may be live."""
    keys = coming(state)
    building = getattr(state, "_slots_under_construction", ())
    count = sum(1 for key in keys if key not in building)
    if not count:
        return 0
    from kiro_crew.dashboard import boot_tabs

    # Before the tabs are ordered, which of them the budget leaves out is not known.
    return count if boot_tabs.landed(state) is not None else min(count, RESTORE_SLOT_BUDGET)


def coming_transcripts(state: DashboardState) -> list[str]:
    """The history keys the tabs in :func:`coming` read and write."""
    return _transcripts(state, coming(state))


def unread_transcripts(state: DashboardState) -> list[str]:
    """The history keys of the open chats this start could not bring back.

    They have no slot and nothing builds them, but they are open: nobody closed them, and the
    next start tries again. What deletes every chat that is not open leaves them alone.
    """
    unread = getattr(state, "unrestored_slot_keys", ())
    # Copied: the restore adds to it on the loop, and this may run on a worker.
    return _transcripts(state, tuple(unread) if isinstance(unread, (set, frozenset)) else ())


def _transcripts(state: DashboardState, keys: tuple[str, ...]) -> list[str]:
    if not keys:
        return []
    from kiro_crew.dashboard import boot_tabs
    from kiro_crew.dashboard.chat_utils import _history_key_for, slot_transcript_key

    tabs = boot_tabs.landed(state)
    read = slot_transcript_key if tabs is None else tabs.transcript_key
    return [history_key for key in keys for history_key in (_history_key_for(key), read(key))]
