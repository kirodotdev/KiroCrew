"""A turn that ends while a finished prefs pass releases its lease starts no second pass.

``_consolidate`` awaits the lease heartbeat, the lease release (a transcript head
rewrite in a worker thread) and the member pass's runtime retirement in its
``finally``. ``_threshold_pass`` advances ``_prefs_offset`` only after
``_consolidate`` returns. So the key stays in ``_running`` until those awaits are
done: a ``maybe_consolidate`` that lands in between sees the key busy instead of the
old offset, and the same 30-message window is not prompted and billed twice.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.testing.wait import async_wait_until, finished

THRESHOLD = history_mod._CONSOLIDATION_THRESHOLD
DONE = {"noop": True}
# A lost-run ceiling for the worker-thread hold, never a barrier.
WAIT_SECS = 60.0


def _new_log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for i in range(THRESHOLD):
            log.append(KEY, "user", f"row-{i:04d}")
    return log


async def _drain(c: HistoryConsolidator) -> None:
    while c._tasks:
        await asyncio.gather(*list(c._tasks), return_exceptions=True)
        await asyncio.sleep(0)


async def _settle(c: HistoryConsolidator) -> None:
    await finished(_drain(c), "the consolidator's passes")


class _HeldRelease:
    """Hold the first lease release in its worker thread until the test lets it go."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.may_finish = threading.Event()
        self.done = threading.Event()
        self.calls = 0
        self._real = HistoryConsolidator._release_consolidation_lease

    def __call__(self, consolidator, key, token):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            try:
                assert self.may_finish.wait(WAIT_SECS), "the test never let the release finish"
                return self._real(consolidator, key, token)
            finally:
                self.done.set()
        return self._real(consolidator, key, token)

    async def wait_started(self) -> None:
        await async_wait_until(self.started.is_set, describe=lambda: "no pass released")


def _held(release: _HeldRelease):
    def _release(self, key, token):
        return release(self, key, token)

    return patch.object(HistoryConsolidator, "_release_consolidation_lease", _release)


@pytest.mark.asyncio
async def test_a_turn_ending_during_the_lease_release_does_not_rebill_the_window(tmp_path):
    log = _new_log(tmp_path)
    c = _make_consolidator(log)
    release = _HeldRelease()

    with _held(release), patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as llm:
        try:
            c.maybe_consolidate(KEY)  # the turn that crossed the threshold
            await release.wait_started()
            # The pass has answered and is releasing its lease. The person's next
            # turn ends now: one more row, nowhere near another 30.
            assert KEY in c._running, "the key left _running before the lease release"
            await asyncio.to_thread(log.append, KEY, "user", "row-next")
            tasks_before = set(c._tasks)
            c.maybe_consolidate(KEY)
            assert set(c._tasks) <= tasks_before, "a turn in the release gap started a pass"
        finally:
            release.may_finish.set()
        await _settle(c)
        # The held release finishes in its thread once let go.
        await async_wait_until(release.done.is_set, describe=lambda: "the release never ended")

    prompts = [call.args[0] for call in llm.await_args_list]
    window_prompts = [p for p in prompts if "row-0000" in p and "row-0029" in p]
    assert len(window_prompts) == 1, (
        f"one 30-message window was prompted {len(window_prompts)} times "
        f"(each a billed consolidation turn); {len(prompts)} prompts in all"
    )
    assert c._prefs_offset[KEY] == THRESHOLD
    assert KEY not in c._running


@pytest.mark.asyncio
async def test_a_turn_after_the_release_with_a_new_window_starts_its_pass(tmp_path):
    log = _new_log(tmp_path)
    c = _make_consolidator(log)

    with patch.object(c, "_call_llm", AsyncMock(return_value=DONE)) as llm:
        c.maybe_consolidate(KEY)
        await _settle(c)
        assert c._prefs_offset[KEY] == THRESHOLD

        def _next_window() -> None:
            for i in range(THRESHOLD):
                log.append(KEY, "user", f"next-{i:04d}")

        await asyncio.to_thread(_next_window)
        c.maybe_consolidate(KEY)
        await _settle(c)

    prompts = [call.args[0] for call in llm.await_args_list]
    assert len(prompts) == 2, f"{len(prompts)} prompts; the second window must run once"
    assert "next-0000" in prompts[1] and "next-0029" in prompts[1]
    assert c._prefs_offset[KEY] == 2 * THRESHOLD
    assert KEY not in c._running


@pytest.mark.asyncio
async def test_a_cancellation_in_the_lease_release_still_drops_the_key(tmp_path):
    log = _new_log(tmp_path)
    c = _make_consolidator(log)
    release = _HeldRelease()

    with _held(release), patch.object(c, "_call_llm", AsyncMock(return_value=DONE)):
        try:
            c.maybe_consolidate(KEY)
            await release.wait_started()
            tasks = list(c._tasks)
            assert tasks, "the threshold pass runs as a tracked task"
            for task in tasks:
                task.cancel()
            await finished(asyncio.gather(*tasks, return_exceptions=True), "the cancelled pass")
            assert KEY not in c._running, "a cancelled release stranded the key in _running"
        finally:
            release.may_finish.set()
        await _settle(c)
        # The shielded release goes on in its thread after the cancellation.
        await async_wait_until(release.done.is_set, describe=lambda: "the release never ended")
