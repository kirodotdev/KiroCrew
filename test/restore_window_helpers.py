"""A start whose saved chats come back one at a time, for tests of the moments before the last.

The restore is the start's own (``server._restore_dashboard_sessions``) on a real home. It
runs beside the test and stops where the test says: a named chat's file does not answer
until :meth:`HeldRestore.go`.
"""

from __future__ import annotations

import asyncio
import builtins
import contextvars
import json
import math
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

from chat_test_helpers import _make_state
from real_data_home import refuse_real_home

from kiro_crew import history_patience, kept_grants, members
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard import (
    boot_tabs,
    chat_persistence,
    chat_trust_restart,
    owed_tabs,
    restore_files,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import (
    token_secret,
)
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import (
    async_wait_until,
    await_until,
    finished,
    until_parked,
    wait_until,
)

A, B, C = "chat-1-1700000001", "chat-2-1700000002", "chat-3-1700000003"
#: A chat filed while it was in Older Sessions: open at the next start, in no registry.
FILED = "chat-7-1700000007"


#: The :class:`LimitClock` of this test, whose held reads :func:`next_start` looks at. Set
#: through the test's monkeypatch, which takes it back.
_clock: LimitClock | None = None


def _no_read_goes_on() -> bool:
    return not history_patience._readers and not history_patience._first


def _reads_under_way() -> list[object]:
    return [*history_patience._readers.values(), *history_patience._first]


def restore_cfg(**over) -> SimpleNamespace:
    dashboard = {
        "restore_window_minutes": 30,
        "restore_sessions": False,
        "idle_slot_sweep_days": 0,
        "surface_channel_sessions": False,
        **over,
    }
    return SimpleNamespace(dashboard=SimpleNamespace(**dashboard))


def write_chat(home: Path, key: str, **metadata) -> None:
    log = _make_state(home / "sessions").conversation_log
    log.append(_history_key_for(key), "user", f"hello {key}")
    log.append(_history_key_for(key), "assistant", "hi")
    if metadata:
        log.update_metadata(_history_key_for(key), metadata)


def on_home(home: Path, monkeypatch) -> None:
    """This process runs on *home*, with the signing key kept there."""
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)


def saved_home(tmp_path: Path, monkeypatch, *, focus: str = A) -> Path:
    """A data home whose last gateway had :data:`A`, :data:`B` and :data:`C` open."""
    on_home(tmp_path, monkeypatch)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    log = _make_state(tmp_path / "sessions").conversation_log
    first = 0
    for at, key in enumerate((A, B, C)):
        write_chat(tmp_path, key)
        path = log._path(_history_key_for(key))
        first = first or path.stat().st_mtime_ns
        # The newest one comes back first. Two seconds apart, so the order also holds on a volume
        # that stores two-second stamps, and counted back from the first file's own time, so
        # no chat is stamped after it.
        os.utime(path, ns=(first + (at - 2) * 2_000_000_000,) * 2)
    registry = {"keys": [A, B, C], "ts": 0.0, "focus": focus}
    (tmp_path / "open_slots.json").write_text(json.dumps(registry), encoding="utf-8")
    return tmp_path


def no_pause_between_tries(monkeypatch, *, tries: int = 3) -> None:
    """The restore is started *tries* times at most, one right after the other."""
    none = (0,) * (tries - 1)
    monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", none)  # flake-ok: no pause, not a bound


def no_search_after_the_restore(monkeypatch) -> None:
    """For a test that counts what the restore reads, or how long it waits for a file.

    A start ends with a search of every transcript for its state line, on a thread that goes on
    after the restore returned. A cancelled task does not stop it, so how much of it falls into
    the count is chance. ``test_history_state_line.py`` tests the search itself.
    """
    monkeypatch.setattr(ConversationLog, "search_state_lines", lambda _log, _should_stop: None)


def open_also(home: Path, *keys: str) -> None:
    """The last gateway had *keys* open too. They come back after :data:`A`."""
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry["keys"].extend(keys)
    path.write_text(json.dumps(registry), encoding="utf-8")


def take_out_of_the_registry(home: Path, key: str) -> None:
    """The last gateway did not have chat *key* open."""
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry["keys"].remove(key)
    path.write_text(json.dumps(registry), encoding="utf-8")


def close_tab(home: Path, key: str) -> None:
    """The last gateway did not have chat *key* open, and its line says so."""
    take_out_of_the_registry(home, key)
    log = _make_state(home / "sessions").conversation_log
    log.update_metadata(_history_key_for(key), {"closed": True, "closed_at": 1.0})


def open_bot_thread(home: Path, bot: str, **metadata) -> str:
    """The last gateway had the thread of a Bot called *bot* open; its slot key."""
    refuse_real_home()
    cfg = KiroCrewConfig()
    cfg.agents = {bot: KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = bot
    cfg.save()
    _invalidate_config_cache()
    key = f"{members.DM_SLOT_KEY_PREFIX}{bot}"
    members.write_dm_binding(bot, member=bot, slot_key=key)
    write_chat(home, key, agent=bot, mode=members.DM_SLOT_MODE, **metadata)
    open_also(home, key)
    return key


def next_start(home: Path):
    """The dashboard state of a new process on *home*, before its restore.

    It builds :data:`A`, then :data:`B`, then :data:`C`.

    A new process has no thread of the one before. One that still reads a transcript holds
    it open, and Windows refuses to delete an open file, so this start could not retire it.
    With a :class:`LimitClock` in use, the test ends the reads it held first
    (:meth:`LimitClock.all_read`). Only those are looked at: a thread of another test's start
    is none of this one's.
    """
    if _clock is not None:
        going = _clock.held_reads_going_on()
        told = "await silent.all_read() before the next start"
        assert not going, f"reads this test held go on: {going}; {told}"
    kept_grants._reset_for_tests()
    chat_trust_restart._reset_for_tests()
    state = _make_state(home / "sessions")
    for age, key in enumerate((A, B, C)):
        os.utime(transcript_path(state, key), (2_000_000 - age, 2_000_000 - age))
    state.begin_slot_list_rebuild()
    return state


def registry_keys(home: Path) -> list[str]:
    return json.loads((home / "open_slots.json").read_text(encoding="utf-8"))["keys"]


def transcript_path(state, key: str) -> Path:
    return state.conversation_log._path(_history_key_for(key))


async def waits_for(state, key: str, task: asyncio.Task) -> None:
    """Return once *task* waits for the restore to build chat *key*."""
    await async_wait_until(
        lambda: owed_tabs.asked_for(state, key) or task.done(), describe=lambda: task
    )
    assert not task.done(), f"did not wait for {key}: {task}"
    assert key not in state._slots


async def waits_for_the_last_chat(state, *tasks: asyncio.Task) -> None:
    """Return once each of *tasks* waits for the end of the restore."""
    ended = owed_tabs._owed_of(state).ended
    await until_parked(ended, count=len(tasks), describe=lambda: tasks)
    assert not any(task.done() for task in tasks)


async def restore(state, *, passes=None, on_screen=None, **cfg) -> None:
    """Run the restore to its end. A cancel of the caller is a cancel of the restore."""
    task = asyncio.create_task(
        srv._restore_dashboard_sessions(
            state, restore_cfg(**cfg), passes=passes, on_screen=on_screen
        )
    )
    try:
        await await_until(task, what="the restore")
    finally:
        if not task.done():
            task.cancel()
            await finished(asyncio.wait({task}), "the end of the restore")


async def end_background_tasks(state) -> None:
    """Cancel what *state* still runs beside the test, and wait for its end."""
    tasks = list(state._background_tasks)
    for task in tasks:
        task.cancel()
    await finished(asyncio.gather(*tasks, return_exceptions=True), "the background tasks")


class HeldPasses:
    """The start's passes, held until the test lets them end. Their order is in *steps*."""

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.began = asyncio.Event()
        self._go = asyncio.Event()

    async def __call__(self) -> None:
        self.steps.append("passes")
        self.began.set()
        await self._go.wait()
        self.steps.append("passes over")

    def end(self) -> None:
        self._go.set()


class HeldFile:
    """The file of the saved chat *at* does not answer the restore until :meth:`answer`.

    No limit on it runs out meanwhile: their clock stands still."""

    def __init__(self, monkeypatch, *, at: str) -> None:
        monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: 0.0))
        self._go = threading.Event()
        self._reading = threading.Event()

        def _parks(name: str):
            real = getattr(chat_persistence, name)

            def _read(log, history_key, *args, **kwargs):
                if at in history_key:
                    self._reading.set()
                    self._go.wait()
                return real(log, history_key, *args, **kwargs)

            monkeypatch.setattr(chat_persistence, name, _read)

        _parks("_prefetch_open_slot_inputs")
        _parks("_prefetch_recent_session")

    async def reached(self, describe=lambda: "the restore") -> None:
        """Return once the restore reads it: every chat before it is built."""
        await async_wait_until(self._reading.is_set, describe=describe)

    def answer(self) -> None:
        self._go.set()


class HeldRestore:
    """The start's restore, parked while it reads the chat *at*; the ones before it are built."""

    def __init__(self, state, monkeypatch, *, at: str, passes=None, **cfg) -> None:
        self._state = state
        self._cfg = cfg
        self._passes = passes
        self._file = HeldFile(monkeypatch, at=at)
        self.task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> HeldRestore:
        boot_tabs.kick(self._state)
        self.task = asyncio.create_task(
            srv._restore_dashboard_sessions(
                self._state, restore_cfg(**self._cfg), passes=self._passes
            )
        )
        await self._file.reached(lambda: list(self._state._slots))
        return self

    async def __aexit__(self, *_exc) -> None:
        self._file.answer()
        if self.task is not None and not self.task.done():
            await self.stop()
        await end_background_tasks(self._state)

    async def go(self) -> None:
        """Let the parked file answer, and run the restore to its end."""
        self._file.answer()
        assert self.task is not None
        await await_until(self.task, what="the restore")

    async def stop(self) -> None:
        """Stop the restore where it stands, as the gateway's stop does."""
        assert self.task is not None
        self.task.cancel()
        await finished(asyncio.wait({self.task}), "the end of the restore")


#: Whose read this is: the restore's own, or a pass over every transcript. Both run in a copy
#: of the context of whoever waits for them, so a stuck ``open`` tells its own waiter.
_WAITER: contextvars.ContextVar[object] = contextvars.ContextVar("silent_waiter", default=None)


class LimitClock:
    """Reads that never end until :meth:`answer`, and the limits on them.

    Every limit is measured on a clock that stands still. It moves on by as long as somebody
    would have waited, once the read waited for is stuck in :meth:`hold`, and never past
    *until*: whoever waits longer than that waits for :meth:`answer`. From then on it stands
    still, however long the threads take to end the reads that have their answer.
    """

    def __init__(self, monkeypatch) -> None:
        self.now = 0.0
        self.until = math.inf
        #: One read is all there is, so it looks at the clock whatever has moved it. With more,
        #: a healthy one would see the time others wait pass at once.
        self.one_read = False
        #: How often somebody has looked at the read it waits for and found that it goes on.
        self.looks = 0
        self._answered = False
        self._moved = threading.Condition()
        #: Per waiter, when the read it is stuck on ends, and who reads there. Under the lock
        #: of *_moved*, as is each step of the clock.
        self._stuck: dict[object, tuple[float, history_patience.Reader | None]] = {}
        #: Per waiter that is a pass, the pass.
        self._passes: dict[object, history_patience._Pass] = {}
        real_read = restore_files.RestoreFiles.read
        real_pass = history_patience._Pass.run

        async def _read(files, read, *args, **kwargs):
            _WAITER.set(object())
            return await real_read(files, read, *args, **kwargs)

        def _pass(self_pass):
            before = _WAITER.get()
            _WAITER.set(me := object())
            self._passes[me] = self_pass
            try:
                return real_pass(self_pass)
            finally:
                _WAITER.set(before)

        monkeypatch.setattr(restore_files.RestoreFiles, "read", _read)
        monkeypatch.setattr(history_patience._Pass, "run", _pass)
        monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(history_patience, "_wait", self._wait)
        monkeypatch.setattr(restore_files, "_wait", self._wait_for_a_read)
        #: The threads that have been held here.
        self._held_threads: set[threading.Thread] = set()
        monkeypatch.setattr(sys.modules[__name__], "_clock", self)

    @property
    def stuck(self) -> int:
        """How many reads are stuck."""
        return len(self._stuck)

    def hold(self, takes: float = math.inf) -> None:
        """The read on this thread is stuck here, for *takes* seconds of the clock."""
        me = _WAITER.get()
        self._held_threads.add(threading.current_thread())
        with self._moved:
            ends = self.now + takes
            self._stuck[me] = ends, history_patience._readers.get(threading.get_ident())
            self._moved.wait_for(lambda: self._answered or self.now >= ends)

    def answer(self) -> None:
        """Everything answers from now on."""
        with self._moved:
            self._answered = True
            self._moved.notify_all()

    def end(self) -> None:
        """Everything answers, and every read is over: none goes on in the next test, whose
        clock it would look at."""
        self.answer()
        wait_until(_no_read_goes_on, describe=_reads_under_way)

    async def all_read(self) -> None:
        """Everything answers, and every read on a thread held here is over, as before the next
        start: a thread still reading holds its file open, and Windows refuses to delete it."""
        self.answer()
        await async_wait_until(lambda: not self.held_reads_going_on(), describe=_reads_under_way)

    def held_reads_going_on(self) -> list[history_patience.Reader]:
        """The reads under way on a thread this clock has held."""
        # A thread that has ended gave its id back, so only a live one is still this read.
        held = {thread.ident for thread in list(self._held_threads) if thread.is_alive()}
        readers = list(history_patience._readers.items())
        return [reader for ident, reader in readers if ident in held]

    def _go_on(self, due: float, ends: float) -> bool:
        """The clock goes on to *due*, or to the end of what is waited for when it *ends*
        before. Whether it may. Under the lock."""
        to = min(due, ends)
        if self._answered or to > max(self.until, self.now):
            return False
        self.now = max(self.now, to)
        self._moved.notify_all()
        return True

    def _look_at_the_read(self, me: object, due: float) -> bool:
        """*me* waits until *due* for a read. Whether that is over: the clock goes on when the
        read is stuck."""
        with self._moved:
            self.looks += 1
            if me not in self._stuck:
                return False
            ends, reader = self._stuck[me]
            if me in self._passes:
                # One that the pass went on without says nothing about the next.
                counts = reader is self._passes[me]._reading
            else:
                # As in ``Reader``: a wait beside a pass is no file's when none is in hand.
                counts = reader is None or bool(reader.path) or not history_patience._passes
            if not counts or not self._go_on(due, ends):
                return False
            if ends <= self.now:
                del self._stuck[me]
            return True

    def _look_at_the_file(self, due: float, ends: float) -> bool:
        """The same for the file another one asked, which *ends* its wait then."""
        with self._moved:
            self.looks += 1
            return self._go_on(due, ends)

    def _wait(self, event: threading.Event, seconds: float) -> None:
        """A pass waits for the end of its reads, or somebody for the file another one asked."""
        me = _WAITER.get()
        due = self.now + seconds
        first = [ask for ask in list(history_patience._first.values()) if ask.answered is event]
        if not first:
            wait_until(lambda: event.is_set() or self._look_at_the_read(me, due))
            return
        ends = self.ends_of(first[0].path)
        if ends is not None:
            wait_until(lambda: event.is_set() or self._look_at_the_file(due, ends))
        if ends is None or ends <= self.now:
            wait_until(event.is_set)

    def ends_of(self, path: str) -> float | None:
        """When the first read of the silent file *path* ends. ``None`` for a file that is not:
        it answers in no time of the clock."""
        return math.inf

    async def _wait_for_a_read(self, answer: asyncio.Future, seconds: float | None) -> None:
        if seconds is None:
            # No limit, as in ``restore_files._wait``: only the answer ends the wait.
            await finished(asyncio.wait({answer}), "a read with no limit")
            return
        me = _WAITER.get()
        due = self.now + seconds
        await async_wait_until(
            lambda: answer.done()
            or (self.one_read and due <= self.now)
            or self._look_at_the_read(me, due)
        )


class _HalfAFile:
    """An open binary file whose rest never comes."""

    def __init__(self, handle, clock: LimitClock) -> None:
        self._handle = handle
        self._clock = clock

    def __getattr__(self, name: str):
        return getattr(self._handle, name)

    def __enter__(self) -> _HalfAFile:
        return self

    def __exit__(self, *_error) -> None:
        self._handle.close()

    def read(self, *args):
        self._clock.hold()
        return self._handle.read(*args)


class SilentTranscripts(LimitClock):
    """Transcripts whose ``open`` never returns until :meth:`answer`, whoever opens them.

    One that *takes* some seconds (:meth:`add_files`) answers whoever waits so long.
    """

    def __init__(self, monkeypatch) -> None:
        super().__init__(monkeypatch)
        #: Per file with no answer yet, how long it takes, and the time its first ``open`` ends.
        self._takes: dict[str, float] = {}
        self._ends: dict[str, float] = {}
        self._half_way: set[str] = set()
        #: How many times each file was opened.
        self.opens: dict[str, int] = {}
        real_open = builtins.open

        def _open(file, *args, **kwargs):
            name = os.path.basename(file) if isinstance(file, (str, os.PathLike)) else ""
            if name in self._takes:
                self.opens[name] = self.opens.get(name, 0) + 1
                ends = self._ends.setdefault(name, self.now + self._takes[name])
                self.hold(ends - self.now)
                self._takes.pop(name, None)
            handle = real_open(file, *args, **kwargs)
            return _HalfAFile(handle, self) if name in self._half_way else handle

        monkeypatch.setattr(builtins, "open", _open)

    def add(self, *keys: str) -> None:
        self.add_files(*(f"{_history_key_for(key).replace(':', '_')}.jsonl" for key in keys))

    def add_files(self, *names: str, takes: float = math.inf) -> None:
        self._takes.update(dict.fromkeys(names, takes))

    def stops_half_way(self, *names: str) -> None:
        """These answer with their first bytes. A read of all of one never ends."""
        self._half_way.update(names)

    def answer(self) -> None:
        self._takes.clear()
        self._half_way.clear()
        super().answer()

    def ends_of(self, path: str) -> float | None:
        name = os.path.basename(path)
        if name in self._takes:  # asked for, and about to be opened
            wait_until(lambda: name in self._ends)
        return self._ends.get(name)
