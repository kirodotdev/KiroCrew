"""Tests for spawn_steer mode="follow_up" — non-interrupting delivery.

Unlike the default interrupt steer (inject into the running turn), follow_up
queues the message on the run and a per-run watcher dispatches the whole
queue as ONE continuation on the run's own conversation after the run
completes. The watcher deliberately observes completion (``info.done`` + task
popped) instead of hooking ``_run``'s multi-path finalization.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    """Every manager built here opens tasks.db; close it at teardown, not at GC."""


# Subagent-registry isolation is provided globally by the autouse
# ``_isolate_subagents_dir`` fixture in ``conftest.py``.


def _mock_sessions() -> MagicMock:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.mark_continuable = MagicMock()
    sessions.resumable_sid = MagicMock(return_value="sid-123")
    sessions.seed_conversation = MagicMock()
    sessions.conversation_provider = MagicMock(return_value="acp")
    sessions.get_provider = MagicMock(return_value=None)
    sessions.set_continuable_fallback = MagicMock()
    return sessions


def _mock_ctx_builder() -> MagicMock:
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    return ctx


def _manager() -> SubagentManager:
    return SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder())


def _fast(mgr: SubagentManager, monkeypatch) -> None:
    """Shrink the watcher's poll/retry clocks so tests run in milliseconds."""
    monkeypatch.setattr(SubagentManager, "_FOLLOWUP_POLL_SECS", 0.01)
    monkeypatch.setattr(SubagentManager, "_FOLLOWUP_BUSY_RETRY_SECS", 0.01)


def _patch_continue(monkeypatch, mgr, fn):
    """Stub BOTH continuation entry points: the follow-up watcher awaits
    ``continue_conversation_async`` (the durable row is written off-loop), and
    the sync ``continue_conversation`` stays patched for direct callers."""

    async def _async(cid, task, **kw):
        return fn(cid, task, **kw)

    monkeypatch.setattr(mgr, "continue_conversation", fn)
    monkeypatch.setattr(mgr, "continue_conversation_async", _async)


class TestFollowUpQueueing:
    @pytest.mark.asyncio
    async def test_unknown_run_is_not_found(self) -> None:
        mgr = _manager()
        ok, detail = await mgr.follow_up_run("ghost", "msg")
        assert ok is False and detail == "not_found"

    @pytest.mark.asyncio
    async def test_finished_run_is_not_running(self) -> None:
        """A done run points at spawn_continue — follow_up is for in-flight runs."""
        mgr = _manager()
        mgr._agents["r1"] = SubagentInfo(id="r1", task="t", done=True)
        ok, detail = await mgr.follow_up_run("r1", "msg")
        assert ok is False and detail.startswith("not_running")

    @pytest.mark.asyncio
    async def test_queue_accumulates_and_arms_one_watcher(self, monkeypatch) -> None:
        """Repeated follow-ups accumulate on the run; only ONE watcher is
        armed, and it is registered in the MANAGER-owned dict (reachable by
        cancel_all), not the global fire-and-forget set."""
        mgr = _manager()
        info = SubagentInfo(id="r2", task="t")
        mgr._agents["r2"] = info
        ok1, d1 = await mgr.follow_up_run("r2", "first")
        ok2, d2 = await mgr.follow_up_run("r2", "second")
        assert (ok1, d1) == (True, "queued") and (ok2, d2) == (True, "queued")
        assert info.pending_followups == ["first", "second"]
        assert set(mgr._followup_watchers) == {"r2"}, "one watcher per run, manager-owned"
        mgr._followup_watchers["r2"].cancel()


class TestFollowUpDelivery:
    @pytest.mark.asyncio
    async def test_dispatches_one_continuation_after_completion(self, monkeypatch) -> None:
        """Queued messages drain as ONE continue_conversation call, joined in
        arrival order, only after done AND the task is popped (teardown over)."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        info = SubagentInfo(id="r3", task="t", parent_session_key="dash:1", agent="coder")
        mgr._agents["r3"] = info
        info.pending_followups = ["fix the tests", "also update the docs"]
        continues: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append((cid, task, kw)),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        # Simulate the run finishing while the watcher polls.
        info.done = True  # task never in mgr._tasks → both conditions met
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        assert len(continues) == 1
        cid, task, kw = continues[0]
        assert cid == "r3"
        assert task == "fix the tests\n\n---\n\nalso update the docs"
        assert kw["parent_session_key"] == "dash:1"
        assert kw["agent"] == "coder"
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_the_new_runs_card_stands_where_the_last_message_was_asked(
        self, monkeypatch
    ) -> None:
        """The chat has gone on to another turn by the time the followed run ends."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        info = SubagentInfo(
            id="r9", task="t", parent_session_key="dash:1", root_session_key="dash:1"
        )
        mgr._agents["r9"] = info
        newest = ["row-0"]
        mgr.spawn_place = lambda parent, root: [newest[0], f"{parent} {root}", ""]
        started: list[dict] = []

        async def spawn_async(**kwargs):
            started.append(kwargs)
            return SubagentInfo(id="next", task="t")

        # What the continuation reads of the followed run is not this test's.
        monkeypatch.setattr(mgr, "_continue_prelude", lambda _id, task, *_a, **_k: {"task": task})
        monkeypatch.setattr(mgr, "spawn_async", spawn_async)
        for row in ("row-1", "row-2"):
            newest[0] = row
            assert (await mgr.follow_up_run("r9", f"asked at {row}"))[0]
        newest[0] = "row-of-another-turn"
        info.done = True
        await async_wait_until(lambda: started)
        assert started[0]["_live_place"] == ["row-2", "dash:1 dash:1", ""]
        assert "asked at row-1" in started[0]["task"] and "asked at row-2" in started[0]["task"]

    @pytest.mark.asyncio
    async def test_waits_for_task_pop_before_dispatch(self, monkeypatch) -> None:
        """done=True alone is not enough — teardown (task pop) must finish first."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        info = SubagentInfo(id="r4", task="t", done=True)
        mgr._agents["r4"] = info
        mgr._tasks["r4"] = MagicMock()  # teardown not finished yet
        info.pending_followups = ["msg"]
        continues: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )

        async def _pop_later():
            await asyncio.sleep(0.05)
            mgr._tasks.pop("r4")

        pop_task = asyncio.ensure_future(_pop_later())
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        await pop_task
        assert continues == ["r4"]

    @pytest.mark.asyncio
    async def test_busy_conversation_is_retried(self, monkeypatch) -> None:
        """A residual conversation_busy right after done gets a bounded retry."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        info = SubagentInfo(id="r5", task="t", done=True)
        mgr._agents["r5"] = info
        info.pending_followups = ["msg"]
        results = [
            SubagentInfo(id="x", task="msg", done=True, error="conversation_busy: in flight"),
            SubagentInfo(id="child", task="msg"),
        ]
        calls: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (calls.append(cid), results.pop(0))[1],
        )
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        assert len(calls) == 2, "busy result must be retried"

    @pytest.mark.asyncio
    async def test_watcher_deadline_drops_queue_without_dispatch(self, monkeypatch) -> None:
        """A run that never completes cannot strand an immortal watcher — the
        deadline expires, the queue is dropped, nothing is dispatched, and the
        parent receives a SYNTHETIC failure completion event (it was promised
        an event; SEL-only failure would leave it waiting forever)."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r6", task="t", parent_session_key="dash:9")  # never done
        info.timeout_secs, info._deadline_captured = -301, True  # deadline already past
        mgr._agents["r6"] = info
        info.pending_followups = ["msg"]
        continues: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        assert continues == []
        assert len(announced) == 1
        assert announced[0].done and "expired" in announced[0].error
        assert announced[0].parent_session_key == "dash:9"

    @pytest.mark.asyncio
    async def test_an_expired_watcher_stops_counting_as_its_parents_pending_work(
        self, monkeypatch
    ) -> None:
        """The watcher term of the parent's pending-work signal ends at the
        watcher's deadline.

        The run is finished but its task entry is never popped, so the watcher is
        the only work the parent is still owed. The parent reads as owing work
        while the watcher announces its expiry, and as owing none once the
        watcher exits. A teardown that defers on this signal is therefore held
        for at most the watcher's deadline plus the announce.
        """
        mgr = _manager()
        _fast(mgr, monkeypatch)
        parent = "dash:9"
        announcing = asyncio.Event()
        release = asyncio.Event()

        async def _on_done(i):
            announcing.set()
            await release.wait()

        mgr._on_done = _on_done
        info = SubagentInfo(id="r-held", task="t", parent_session_key=parent, done=True)
        info.timeout_secs, info._deadline_captured = -301, True  # deadline already past
        mgr._agents[info.id] = info
        finished: asyncio.Future = asyncio.get_running_loop().create_future()
        finished.set_result(None)
        mgr._tasks[info.id] = finished  # type: ignore[assignment]
        info.pending_followups = ["msg"]
        mgr._arm_followup_watcher(info)
        watcher = mgr._followup_watchers[info.id]
        try:
            await await_until(announcing, what="the watcher's expiry announce")
            assert mgr.has_in_memory_pending_work_for(parent)
            assert await mgr.has_pending_work_for_async(parent)

            release.set()
            await await_until(watcher, what="the watcher to exit at its deadline")
            assert info.id not in mgr._followup_watchers
            assert not mgr.has_in_memory_pending_work_for(parent)
            assert not await mgr.has_pending_work_for_async(parent)
        finally:
            release.set()
            if not watcher.done():
                watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            mgr._tasks.pop(info.id, None)

    @pytest.mark.asyncio
    async def test_live_timeout_reduction_keeps_run_deadline(self, monkeypatch) -> None:
        """The watcher follows the in-flight run's captured deadline, not a
        lower manager default installed by live configuration."""
        from types import SimpleNamespace

        import kiro_crew.subagent as subagent_module

        mgr = _manager()
        mgr._default_timeout = 60
        info = SubagentInfo(id="r6-live-config", task="t", timeout_secs=3600)
        mgr._agents[info.id] = info
        info.pending_followups = ["important correction"]
        continues: list[str] = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )

        ticks = iter((0.0, 361.0, 362.0))

        async def _finish_run(_delay: float) -> None:
            info.done = True

        monkeypatch.setattr(
            subagent_module,
            "time",
            SimpleNamespace(monotonic=lambda: next(ticks)),
        )
        monkeypatch.setattr(
            subagent_module,
            "asyncio",
            SimpleNamespace(sleep=_finish_run),
        )

        await mgr._deliver_followups(info)

        assert continues == [info.id]
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_watcher_waits_for_the_run_to_capture_its_deadline(self, monkeypatch) -> None:
        """A follow-up queued before the run starts executing times out on the
        deadline the run captures, not on the manager default seen at queue time."""
        from types import SimpleNamespace

        import kiro_crew.subagent as subagent_module

        mgr = _manager()
        mgr._default_timeout = 60
        info = SubagentInfo(id="r6-capture", task="t")
        mgr._agents[info.id] = info
        info.pending_followups = ["important correction"]
        continues: list[str] = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        ticks = iter((0.0, 361.0, 362.0))

        async def _capture_then_finish(_delay: float) -> None:
            if info.timeout_secs == 0:
                info.timeout_secs = 3600
            else:
                info.done = True

        monkeypatch.setattr(
            subagent_module,
            "time",
            SimpleNamespace(monotonic=lambda: next(ticks)),
        )
        monkeypatch.setattr(
            subagent_module,
            "asyncio",
            SimpleNamespace(sleep=_capture_then_finish),
        )

        await mgr._deliver_followups(info)

        assert continues == [info.id]
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_watcher_with_no_default_deadline_still_waits_for_the_capture(
        self, monkeypatch
    ) -> None:
        """With no default deadline the watcher still waits for the run's capture, so a
        deadline set while the run waited for approval is timed from the run's start,
        not from the moment the follow-up was queued."""
        from types import SimpleNamespace

        import kiro_crew.subagent as subagent_module

        mgr = _manager()
        mgr._default_timeout = 0
        info = SubagentInfo(id="r6-late", task="t")
        mgr._agents[info.id] = info
        info.pending_followups = ["important correction"]
        continues: list[str] = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        clock = [0.0]
        polls = [0]

        async def _poll(_delay: float) -> None:
            polls[0] += 1
            clock[0] += 200.0
            if polls[0] == 1:
                mgr._default_timeout = 60  # set while the run waits for its approval
            elif polls[0] == 2:
                info.timeout_secs, info._deadline_captured = 60, True  # the run starts
            else:
                info.done = True

        monkeypatch.setattr(subagent_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        monkeypatch.setattr(subagent_module, "asyncio", SimpleNamespace(sleep=_poll))

        await mgr._deliver_followups(info)

        # 400 s had passed when the run captured its 60 s deadline: a clock started when
        # the follow-up was queued would already be past 60 + 300 and drop the message.
        assert continues == [info.id]
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_a_running_run_with_no_deadline_keeps_its_watcher(self, monkeypatch) -> None:
        """A run that captured no deadline is waited for as long as it runs, however
        long that is, and its follow-up is delivered when it ends."""
        from types import SimpleNamespace

        import kiro_crew.subagent as subagent_module

        mgr = _manager()
        info = SubagentInfo(id="r6-none", task="t")
        info._deadline_captured = True  # captured 0: no deadline
        mgr._agents[info.id] = info
        info.pending_followups = ["important correction"]
        continues: list[str] = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        clock = [0.0]
        polls = [0]

        async def _poll(_delay: float) -> None:
            polls[0] += 1
            clock[0] += 100_000.0  # more than a day a poll
            if polls[0] == 3:
                info.done = True

        monkeypatch.setattr(subagent_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        monkeypatch.setattr(subagent_module, "asyncio", SimpleNamespace(sleep=_poll))

        await mgr._deliver_followups(info)

        assert polls[0] == 3
        assert continues == [info.id]
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_a_finished_run_with_no_deadline_cannot_keep_its_watcher(
        self, monkeypatch
    ) -> None:
        """Once a run with no deadline is done, its teardown gets the grace and no
        more: a task entry that is never popped ends the watcher with the expiry
        announce, so the parent is not left owed work forever."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        monkeypatch.setattr(SubagentManager, "_FOLLOWUP_TEARDOWN_GRACE_SECS", 0)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r6-wedged", task="t", parent_session_key="dash:9", done=True)
        info._deadline_captured = True  # captured 0: no deadline
        mgr._agents[info.id] = info
        finished: asyncio.Future = asyncio.get_running_loop().create_future()
        finished.set_result(None)
        mgr._tasks[info.id] = finished  # type: ignore[assignment]
        info.pending_followups = ["msg"]

        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))

        assert len(announced) == 1
        assert announced[0].done and "expired" in announced[0].error

    @pytest.mark.asyncio
    async def test_user_stopped_run_suppresses_followups(self, monkeypatch) -> None:
        """OUTCOME-AWARE: a run the user explicitly stopped must not be
        resurrected by a queued follow-up — suppressed, with a synthetic
        failure event so the parent is not left waiting."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r7", task="t", done=True, user_stopped=True)
        mgr._agents["r7"] = info
        info.pending_followups = ["keep going"]
        continues: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        assert continues == [], "user-stopped work must not be resurrected"
        assert len(announced) == 1 and "suppressed" in announced[0].error

    @pytest.mark.asyncio
    async def test_dispatch_failure_announces_the_typed_error(self, monkeypatch) -> None:
        """conversation_gone at dispatch time reaches the parent as a real
        completion event carrying the typed failure, not just a SEL row."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r8", task="t", done=True)
        mgr._agents["r8"] = info
        info.pending_followups = ["msg"]
        failure = SubagentInfo(
            id="x", task="msg", done=True, error="conversation_gone: files pruned"
        )
        _patch_continue(monkeypatch, mgr, lambda cid, task, **kw: failure)
        await await_until(asyncio.ensure_future(mgr._deliver_followups(info)))
        assert announced == [failure]

    @pytest.mark.asyncio
    async def test_cancel_all_cancels_watchers_before_dispatch(self, monkeypatch) -> None:
        """SHUTDOWN CONTAINMENT: cancel_all() must reach the watcher — a
        queued follow-up must never mint a new run in a shutting-down
        gateway — and the queued message must NOT die silently: the parent
        was promised an event, so shutdown announces a synthetic failure for
        each non-empty queue before cancelling."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r9", task="t", parent_session_key="dash:7")
        mgr._agents["r9"] = info
        ok, _ = await mgr.follow_up_run("r9", "later")
        assert ok and "r9" in mgr._followup_watchers
        watcher = mgr._followup_watchers["r9"]
        continues: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                continues.append(cid),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        await mgr.cancel_all()
        # The run completing after shutdown must not trigger a dispatch.
        info.done = True
        await asyncio.sleep(0.05)
        assert watcher.cancelled() or watcher.done()
        assert mgr._followup_watchers == {}
        assert continues == []
        # The accepted message was announced dropped, not silently discarded.
        assert len(announced) == 1
        assert "shutting down" in announced[0].error
        assert announced[0].parent_session_key == "dash:7"
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_follow_up_refused_during_shutdown(self, monkeypatch) -> None:
        """A shutting-down gateway refuses new follow-ups with a typed error
        instead of accepting a message it cannot deliver."""
        mgr = _manager()
        mgr._shutting_down = True
        info = SubagentInfo(id="r12", task="t")
        mgr._agents["r12"] = info
        ok, detail = await mgr.follow_up_run("r12", "msg")
        assert ok is False and detail.startswith("shutting_down")
        assert info.pending_followups == []
        assert "r12" not in mgr._followup_watchers

    @pytest.mark.asyncio
    async def test_follow_up_refused_while_a_restart_holds_admission(self) -> None:
        """A restart's admission pause has taken its last count of the work it may
        not cut: a follow-up accepted then would be lost with the process."""
        mgr = _manager()
        mgr._sessions.admission_closed = True
        info = SubagentInfo(id="r13", task="t")
        mgr._agents["r13"] = info
        ok, detail = await mgr.follow_up_run("r13", "msg")
        assert ok is False and detail.startswith("shutting_down")
        assert info.pending_followups == []
        assert "r13" not in mgr._followup_watchers

    @pytest.mark.asyncio
    async def test_shutdown_during_busy_retry_still_announces_the_message(
        self, monkeypatch
    ) -> None:
        """The watcher must not DRAIN the queue before the outcome settles:
        shutdown landing during a conversation_busy retry sleep must not find an
        empty queue, cancel the watcher, and lose the message with no event.
        Messages stay queued until dispatched-or-announced, so cancel_all()'s
        sweep announces them."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r13", task="t", parent_session_key="dash:3")  # alive
        mgr._agents["r13"] = info
        # Dispatch always answers conversation_busy, parking the watcher in
        # its retry sleep with the message still pending.
        busy = SubagentInfo(id="x", task="m", done=True, error="conversation_busy: in flight")
        _patch_continue(monkeypatch, mgr, lambda cid, task, **kw: busy)
        # Slow the retry sleep so shutdown reliably lands mid-retry.
        monkeypatch.setattr(SubagentManager, "_FOLLOWUP_BUSY_RETRY_SECS", 5.0)
        ok, _ = await mgr.follow_up_run("r13", "important correction")
        assert ok
        info.done = True  # run completes; watcher proceeds to the busy dispatch
        await asyncio.sleep(0.1)  # watcher enters the busy-retry sleep
        assert info.pending_followups == [
            "important correction"
        ], "the queue must not be drained before the outcome settles"
        await mgr.cancel_all()
        # The shutdown sweep announced the still-queued message.
        assert len(announced) == 1
        assert "shutting down" in announced[0].error
        assert info.pending_followups == []

    @pytest.mark.asyncio
    async def test_watcher_latch_resets_when_the_watcher_exits(self, monkeypatch) -> None:
        """A watcher that dies at its deadline (run still alive) must
        reset the one-watcher latch — otherwise every later follow_up_run
        answers 'queued' while nothing will ever deliver. A fresh follow-up
        after the reset arms a NEW watcher that can dispatch."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r10", task="t")  # alive: not done
        # The first watcher's deadline is already past.
        info.timeout_secs, info._deadline_captured = -301, True
        mgr._agents["r10"] = info
        ok, _ = await mgr.follow_up_run("r10", "first")
        assert ok
        first_watcher = mgr._followup_watchers.get("r10")
        if first_watcher is not None:  # may have finished + popped itself already
            await await_until(first_watcher)
        await async_wait_until(lambda: not info._followup_watcher)
        assert info._followup_watcher is False, "latch must reset with the task"
        assert "r10" not in mgr._followup_watchers
        # A later follow-up arms a NEW watcher and delivers once the run ends.
        info.timeout_secs = 3600
        dispatched: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                dispatched.append(task),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        ok, _ = await mgr.follow_up_run("r10", "second")
        assert ok and "r10" in mgr._followup_watchers
        info.done = True
        await await_until(mgr._followup_watchers["r10"])
        assert dispatched == ["second"]

    @pytest.mark.asyncio
    async def test_message_queued_during_expiry_announce_gets_a_new_watcher(
        self, monkeypatch
    ) -> None:
        """A follow-up accepted while the previous
        watcher is inside its final awaits (latch still true, so no new
        watcher is armed) must be picked up by the done-callback's re-arm —
        never stranded as 'queued' with no watcher."""
        mgr = _manager()
        _fast(mgr, monkeypatch)
        announced: list = []

        async def _on_done(i):
            announced.append(i)

        mgr._on_done = _on_done
        info = SubagentInfo(id="r11", task="t")  # alive
        # The first watcher expires immediately.
        info.timeout_secs, info._deadline_captured = -301, True
        mgr._agents["r11"] = info
        dispatched: list = []
        _patch_continue(
            monkeypatch,
            mgr,
            lambda cid, task, **kw: (
                dispatched.append(task),
                SubagentInfo(id="child", task=task),
            )[1],
        )
        # Make the announce path block so we can queue mid-announce.
        slow_gate = asyncio.Event()
        real_announce = mgr._announce_followup_failure

        async def _slow_announce(*a, **kw):
            await slow_gate.wait()
            return await real_announce(*a, **kw)

        monkeypatch.setattr(mgr, "_announce_followup_failure", _slow_announce)
        ok, _ = await mgr.follow_up_run("r11", "first")
        assert ok
        first_watcher = mgr._followup_watchers["r11"]
        await asyncio.sleep(0.05)  # let the watcher reach the gated announce
        assert not first_watcher.done(), "watcher should be parked on the announce"
        # Queue a message MID-ANNOUNCE: latch is still true → no new watcher.
        # "first" is deliberately STILL queued here — messages are not drained
        # until their outcome settles (shutdown-race fix).
        ok, _ = await mgr.follow_up_run("r11", "second")
        assert ok and info.pending_followups == ["first", "second"]
        # Release the announce; the done-callback must re-arm for "second".
        info.timeout_secs = 3600  # the re-armed watcher gets a real deadline
        slow_gate.set()
        await await_until(first_watcher)
        await async_wait_until(lambda: "r11" in mgr._followup_watchers)
        assert "r11" in mgr._followup_watchers, "done-callback must re-arm for the survivor"
        # The re-armed watcher delivers once the run completes.
        info.done = True
        await await_until(mgr._followup_watchers["r11"])
        assert dispatched == ["second"]


class TestFollowUpRestApi:
    @pytest.mark.asyncio
    async def test_mode_follow_up_routes_to_follow_up_run(self, tmp_path, monkeypatch) -> None:
        from unittest.mock import AsyncMock

        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers.messaging import api_spawn_steer

        subagents = MagicMock()
        subagents.follow_up_run = AsyncMock(return_value=(True, "queued"))
        subagents.steer_run = AsyncMock(return_value=(True, "ok"))
        state = MagicMock()
        state.subagents = subagents
        app = web.Application()
        app["state"] = state
        app.router.add_post("/api/spawn/{agent_id}/steer", api_spawn_steer)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/spawn/abc/steer", json={"message": "later", "mode": "follow_up"}
            )
            assert resp.status == 200
            assert (await resp.json())["status"] == "follow_up_queued"
            subagents.follow_up_run.assert_awaited_once_with("abc", "later")
            subagents.steer_run.assert_not_awaited()

            # Default stays interrupt, byte-for-byte.
            resp = await client.post("/api/spawn/abc/steer", json={"message": "now"})
            assert resp.status == 200
            assert (await resp.json())["status"] == "steered"
            subagents.steer_run.assert_awaited_once_with("abc", "now")

            # An unknown mode is a 400, not a silent interrupt.
            resp = await client.post(
                "/api/spawn/abc/steer", json={"message": "x", "mode": "sideways"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_mode"
