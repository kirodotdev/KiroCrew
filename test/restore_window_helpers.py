"""A start whose saved chats come back one at a time, for tests of the moments before the last.

The restore is the start's own (``server._restore_dashboard_sessions``) on a real home. It
runs beside the test and stops where the test says: a named chat's file does not answer
until :meth:`HeldRestore.go`.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import contextvars
import json
import os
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
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked, wait_until

A, B, C = "chat-1-1700000001", "chat-2-1700000002", "chat-3-1700000003"
#: A chat filed while it was in Older Sessions: open at the next start, in no registry.
FILED = "chat-7-1700000007"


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
        # The newest one comes back first, and files written in a row can get one time.
        os.utime(path, ns=(first + at * 1_000_000,) * 2)
    registry = {"keys": [A, B, C], "ts": 0.0, "focus": focus}
    (tmp_path / "open_slots.json").write_text(json.dumps(registry), encoding="utf-8")
    return tmp_path


def no_pause_between_tries(monkeypatch, *, tries: int = 3) -> None:
    """The restore is started *tries* times at most, one right after the other."""
    none = (0,) * (tries - 1)
    monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", none)  # flake-ok: no pause, not a bound


def open_also(home: Path, *keys: str) -> None:
    """The last gateway had *keys* open too. They come back after :data:`A`."""
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry["keys"].extend(keys)
    path.write_text(json.dumps(registry), encoding="utf-8")


def close_tab(home: Path, key: str) -> None:
    """The last gateway did not have chat *key* open, and its line says so."""
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry["keys"].remove(key)
    path.write_text(json.dumps(registry), encoding="utf-8")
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
    """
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
            await asyncio.wait({task})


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
    """The file of the saved chat *at* does not answer the restore until :meth:`answer`."""

    def __init__(self, monkeypatch, *, at: str) -> None:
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
            self.task.cancel()
            await asyncio.wait({self.task})
        for task in list(self._state._background_tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def go(self) -> None:
        """Let the parked file answer, and run the restore to its end."""
        self._file.answer()
        assert self.task is not None
        await await_until(self.task, what="the restore")

    async def stop(self) -> None:
        """Stop the restore where it stands, as the gateway's stop does."""
        assert self.task is not None
        self.task.cancel()
        await asyncio.wait({self.task})


#: Whose read this is: the restore's own, or a pass over every transcript. Both run in a copy
#: of the context of whoever waits for them, so a stuck ``open`` tells its own waiter.
_WAITER: contextvars.ContextVar[object] = contextvars.ContextVar("silent_waiter", default=None)


class SilentTranscripts:
    """Transcripts whose ``open`` never returns until :meth:`answer`, whoever opens them.

    Both limits on such a file are measured on a clock that stands still, and moves past
    them once somebody waits for one of these files.
    """

    def __init__(self, monkeypatch) -> None:
        self._names: set[str] = set()
        self._go = threading.Event()
        self._stuck: set[object] = set()
        self._now = 0.0
        #: How many times each file was opened.
        self.opens: dict[str, int] = {}
        real_open = builtins.open
        real_read = restore_files.RestoreFiles.read
        real_pass = history_patience._Pass.run

        def _open(file, *args, **kwargs):
            name = os.path.basename(file) if isinstance(file, (str, os.PathLike)) else ""
            if name in self._names:
                self.opens[name] = self.opens.get(name, 0) + 1
                self._stuck.add(_WAITER.get())
                self._go.wait()
            return real_open(file, *args, **kwargs)

        async def _read(files, read, *args, **kwargs):
            _WAITER.set(object())
            return await real_read(files, read, *args, **kwargs)

        def _pass(self_pass):
            before = _WAITER.get()
            _WAITER.set(object())
            try:
                return real_pass(self_pass)
            finally:
                _WAITER.set(before)

        monkeypatch.setattr(builtins, "open", _open)
        monkeypatch.setattr(restore_files.RestoreFiles, "read", _read)
        monkeypatch.setattr(history_patience._Pass, "run", _pass)
        monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: self._now))
        monkeypatch.setattr(history_patience, "_wait", self._wait_in_a_pass)
        monkeypatch.setattr(restore_files, "_wait", self._wait_for_a_read)

    def add(self, *keys: str) -> None:
        self._names.update(f"{_history_key_for(key).replace(':', '_')}.jsonl" for key in keys)

    def answer(self) -> None:
        self._go.set()

    def _wait_in_a_pass(self, ended: threading.Event, _seconds: float) -> None:
        me = _WAITER.get()
        wait_until(lambda: ended.is_set() or me in self._stuck)
        if not ended.is_set():
            self._stuck.discard(me)
            self._now += history_patience.SILENT_AFTER_S

    async def _wait_for_a_read(self, answer: asyncio.Future, _seconds: float | None) -> None:
        me = _WAITER.get()
        await async_wait_until(lambda: answer.done() or me in self._stuck)
