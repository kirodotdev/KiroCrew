"""A transcript stat that blocks must not freeze the event loop.

On a disk whose scanner holds a just-written file one stat can take tens of seconds,
and a stat on the loop thread then freezes every task until the loop watchdog ends
the gateway. The consolidator's three entry points run on the loop: the check after
each turn, the heartbeat's idle sweep and the check when a session ends. Before they
start the off-loop count, each one checks whether the transcript exists, its stamp
and its retry deadline. Each of those reads stats the transcript. These tests hold
the first stat of the transcript until a coroutine on the loop releases it, which it
can do only while the loop is free. They compare the pass each entry starts with the
pass an unheld twin starts.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator, _seed_log

from kiro_crew import history_consolidation
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

#: How long the held stat waits for the loop. Ample for a loop that is free; a stat
#: held on the loop thread itself cannot be released, so it gives up after this.
_HOLD_SECS = 10.0

_ENTRIES = ("turn end", "idle sweep", "session end")


class _HeldTranscriptStat:
    """Holds the first stat of *path* until a coroutine on the loop releases it.

    Records, for every stat of the transcript and every retry-record read, whether it
    ran on the loop's thread. Built inside the test, so the thread it calls the loop's
    is the one running it. ``os.stat`` is patched rather than ``Path.stat``: an
    existence check reaches the stat through ``os.path`` on some Python versions.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
        self.on_loop: list[bool] = []
        self.reads_on_loop: list[bool] = []
        self.waiting = threading.Event()
        self.released = False
        self._release = threading.Event()
        self._first = threading.Lock()
        target = os.fspath(path)
        loop_thread = threading.get_ident()
        real_stat = os.stat
        real_state = ConversationLog.consolidation_retry_state

        def stat(p: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            if isinstance(p, (str, os.PathLike)) and os.fspath(p) == target:
                self.on_loop.append(threading.get_ident() == loop_thread)
                if self._first.acquire(blocking=False):
                    self.waiting.set()
                    self.released = self._release.wait(_HOLD_SECS)
            return real_stat(p, *args, **kwargs)

        def retry_state(log: ConversationLog, *args: Any, **kwargs: Any) -> tuple[int, float]:
            self.reads_on_loop.append(threading.get_ident() == loop_thread)
            return real_state(log, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat)
        monkeypatch.setattr(ConversationLog, "consolidation_retry_state", retry_state)

    async def release_once_held(self) -> None:
        await async_wait_until(self.waiting.is_set, describe=lambda: "a held transcript stat")
        self._release.set()

    def assert_off_loop(self) -> None:
        assert self.on_loop, "nothing stat'ed the transcript"
        assert not any(self.on_loop), f"transcript stats on the loop thread: {self.on_loop}"
        assert not any(self.reads_on_loop), f"retry reads on the loop: {self.reads_on_loop}"
        assert self.released, "the loop did not release the held stat"


def _consolidator(base: Path, *, backed_off: bool) -> HistoryConsolidator:
    """A consolidator over a threshold of rows, idle an hour, optionally in backoff."""
    log = _seed_log(base, count=history_consolidation._CONSOLIDATION_THRESHOLD)
    if backed_off:
        log.update_metadata(
            KEY, {"consolidation_attempts": 1, "consolidation_retry_at": time.time() + 3600}
        )
    c = _make_consolidator(log, history_idle_secs=60)
    c._activity_seeded = True  # no restart seed
    return c


async def _drain(c: HistoryConsolidator) -> None:
    """Wait out every tracked task, and the counts the idle sweep's stat thread starts."""
    while pending := [t for t in c._tasks if not t.done()]:
        await asyncio.wait_for(asyncio.gather(*pending), timeout=30)


def _passes(run: AsyncMock) -> list[tuple[Any, ...]]:
    """The passes *run* was awaited for, a preference window as its start and generation."""
    passes = []
    for call in run.await_args_list:
        kwargs = dict(call.kwargs)
        window = kwargs.pop("prefs_window", None)
        if window is not None:
            kwargs["prefs_window"] = (window.start, window.generation)
        passes.append((call.args, sorted(kwargs.items())))
    return passes


async def _enter(c: HistoryConsolidator, entry: str) -> list[tuple[Any, ...]]:
    """Run *entry* with the pass stubbed; return the passes it started."""
    with patch.object(c, "_consolidate", new_callable=AsyncMock) as run:
        if entry == "turn end":
            c.maybe_consolidate(KEY)
        elif entry == "idle sweep":
            c._last_activity[KEY] = time.time() - 3600
            # The heartbeat reads the write switch off the loop and passes it.
            c.check_idle_sessions(persistence_disabled=False)
        else:
            c.consolidate_session(KEY)
        await _drain(c)
    assert not c._counting
    return _passes(run)


@pytest.mark.parametrize("backed_off", [False, True], ids=["eligible", "backed-off"])
@pytest.mark.parametrize("entry", _ENTRIES)
async def test_a_held_transcript_stat_leaves_the_loop_free(
    tmp_path, monkeypatch, entry, backed_off
):
    """Each entry stats and reads the retry record off the loop; its answer is unchanged."""
    unheld = await asyncio.to_thread(_consolidator, tmp_path / "unheld", backed_off=backed_off)
    expected = await _enter(unheld, entry)
    c = await asyncio.to_thread(_consolidator, tmp_path / "held", backed_off=backed_off)
    held = _HeldTranscriptStat(monkeypatch, c._log._path(KEY))

    started, _ = await asyncio.gather(_enter(c, entry), held.release_once_held())

    held.assert_off_loop()
    assert started == expected
    assert len(started) == (0 if backed_off else 1)
