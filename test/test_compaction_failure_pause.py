"""A failed compaction PAUSES while sub-agents share the parent's process.

The restart that follows a failed ``/compact`` shuts the parent's provider down, and
for a parent that owns its runtime that kills every session-sharing sub-agent on it.
These tests drive the failure with fakes only: a mock provider whose ``/compact``
reports no result, and a stand-in sub-agent manager.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import session_compaction_mark
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat_compaction_notice import notice_text
from kiro_crew.messaging.queue_drain import (
    QUEUED_CHANNEL_KEY,
    QUEUED_OWNER_KEY,
    entries_queued_by,
    register_drain,
    reset_drains,
)
from kiro_crew.session import SessionManager
from kiro_crew.session_compaction import (
    COMPACT_OUTCOME_CANCELLED,
    COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS,
)
from kiro_crew.session_map import COMPACTED_FLAG, SessionMap
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked


async def _no_events(_command: str):
    if False:  # pragma: no cover - makes this an async generator
        yield None


def _factory(order: list[str], starts: list[dict] | None = None):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        if starts is not None:
            starts.append(kwargs)
        if "fail-start" in order:
            raise RuntimeError("successor could not start")
        m = AsyncMock()
        m.cwd = ""
        m.disown_work_dir = MagicMock()
        m.memory_mode = "persistent"
        m.is_process_alive = lambda: True
        m.context_usage_pct = lambda: 0.0
        m.context_window_tokens = lambda: 0
        m.has_active_turn = lambda: False
        m.runtime_abort_target = lambda: None
        # No status event and no dict result: the compaction fails.
        m.stream_command = MagicMock(side_effect=_no_events)
        m.shutdown = AsyncMock(side_effect=lambda: order.append("shutdown"))
        return m

    return factory


class _Runs:
    """The slice of ``SubagentManager`` the pause reads and ends."""

    def __init__(self, parent: str, order: list[str], *, shared: bool = True) -> None:
        self.child = SimpleNamespace(
            id="a1",
            parent_session_key=parent,
            conversation_key="",
            _stop_origin="",
            _reap_reason="",
            _reap_started=False,
            done=False,
        )
        self.live = {"subagent:a1"} if shared else set()
        self.order = order
        self.cancelled: list[tuple[str, ...]] = []
        #: Each ordinary cancel reports "stopped" home, as the real manager does.
        self.stopped_reports: list[tuple[str, str]] = []

    @property
    def running(self):
        return [self.child] if self.child is not None else []

    def has_live_shared_session(self, session_key: str) -> bool:
        return session_key in self.live

    def finish(self) -> None:
        self.child = None
        self.live.clear()

    def snapshot_teardown_children(self, parent_session_key: str) -> tuple[str, ...]:
        # Reached only by close_all at the end of each test.
        return ()

    async def cancel(self, agent_id: str) -> bool:
        self.order.append("stop")
        self.stopped_reports.append((agent_id, self.child._stop_origin))
        self.child.done = True
        self.finish()
        return True

    async def cancel_for_teardown(self, agent_ids, *, parent_session_key, verb=""):
        self.order.append("cancel")
        self.cancelled.append(tuple(agent_ids))
        return len(agent_ids)


async def _setup(
    wait_secs: float = 30.0, *, shared: bool = True, starts: list[dict] | None = None, **alloc
):
    order: list[str] = []
    mgr = SessionManager(KiroCrewConfig(), provider_factory=_factory(order, starts))
    await mgr.get_or_create("dashboard:chat-1", **alloc)
    key = mgr._fold_key("dashboard:chat-1")
    mgr.release(key)
    mgr._session_map.set(key, "sid-parent")
    runs = _Runs(key, order, shared=shared)
    mgr.set_child_teardown_handler(runs)
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps, cotenant_wait_secs=wait_secs, cotenant_poll_secs=0.01
    )
    notices: list[tuple[bool, str]] = []

    async def _cb(key, pct, *, success, outcome="compacted"):
        notices.append((success, outcome))

    mgr.set_compact_callback(_cb)
    return mgr, key, runs, order, notices


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_restart_waits_for_a_shared_sub_agent_then_runs_when_it_finishes():
    mgr, key, runs, order, notices = await _setup()
    session = mgr._sessions[key]

    task = asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0))
    await async_wait_until(lambda: notices, describe=lambda: notices)
    assert not task.done()
    assert order == [], "the restart must not fire while the sub-agent runs"
    assert notices == [(False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS)]
    assert mgr._session_map._data.get(key, {}).get("sid") == "sid-parent"

    runs.finish()
    assert await await_until(task, what="compact_in_place completed") == "recycled"
    assert order == ["shutdown"]
    assert runs.cancelled == []
    # The conversation is still there to come back to.
    provider, is_new, _ = await mgr.get_or_create("dashboard:chat-1")
    assert is_new and provider is not session.provider
    await mgr.close_all()


@pytest.fixture
def slack_drain():
    """A stand-in Slack drain that dispatches by dequeuing, as the real one does."""
    delivered: list[tuple[str, str]] = []
    holder: dict[str, SessionManager] = {}

    async def _drain(session_key: str) -> None:
        while (entry := holder["mgr"].dequeue(session_key)) is not None:
            delivered.append((entry[0], entry[1]))

    register_drain("slack", _drain)
    yield holder, delivered
    reset_drains()


async def _restart(mgr, key, runs, *messages: str, before_restart=None) -> str:
    """Queue *messages* on the held session, then let the restart run."""
    session = mgr._sessions[key]
    task = asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0))
    await _settle()
    for i, text in enumerate(messages, 1):
        owner = {QUEUED_OWNER_KEY: "alice" if i == 1 else "bob"}
        assert mgr.enqueue(key, f"ts-{i}", text, **{QUEUED_CHANNEL_KEY: "slack"}, **owner)
    if before_restart is not None:
        before_restart()
    runs.finish()
    return await await_until(task, what="compact_in_place completed")


@pytest.mark.asyncio
async def test_a_message_queued_during_the_wait_is_delivered_after_the_restart(slack_drain):
    """The restart wakes the channel drain, so the message runs with no other turn."""
    holder, delivered = slack_drain
    mgr, key, runs, _order, _notices = await _setup()
    holder["mgr"] = mgr

    assert await _restart(mgr, key, runs, "hello while waiting") == "recycled"
    await _settle()

    assert delivered == [("ts-1", "hello while waiting")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_message_queued_during_the_old_shutdown_is_delivered(slack_drain):
    """The drain reads the queue after the lease goes, not before the teardown."""
    holder, delivered = slack_drain
    mgr, key, runs, _order, _notices = await _setup()
    holder["mgr"] = mgr
    mgr._sessions[key].provider.shutdown = AsyncMock(
        side_effect=lambda: mgr.enqueue(key, "ts-late", "late", **{QUEUED_CHANNEL_KEY: "slack"})
    )

    assert await _restart(mgr, key, runs) == "recycled"
    await _settle()

    assert delivered == [("ts-late", "late")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_failing_old_shutdown_still_wakes_the_drain(slack_drain):
    holder, delivered = slack_drain
    mgr, key, runs, _order, _notices = await _setup()
    holder["mgr"] = mgr
    mgr._sessions[key].provider.shutdown = AsyncMock(side_effect=RuntimeError("stuck"))

    with pytest.raises(RuntimeError, match="stuck"):
        await _restart(mgr, key, runs, "hello while waiting")
    await _settle()

    assert delivered == [("ts-1", "hello while waiting")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_new_message_queues_behind_the_carried_one():
    """The carried messages sit in the successor's real queue, ahead of newcomers."""
    mgr, key, runs, _order, _notices = await _setup()
    session = mgr._sessions[key]
    session.requested_model = "model-pinned"
    await _restart(mgr, key, runs, "hello while waiting")

    assert mgr._sessions[key] is not session
    assert mgr._sessions[key].requested_model == "model-pinned"
    assert mgr.enqueue(key, "ts-9", "after the restart", force=True)
    assert mgr.dequeue(key)[:2] == ("ts-1", "hello while waiting")
    assert mgr.dequeue(key) == ("ts-9", "after the restart", {})
    await mgr.close_all()


#: Allocation inputs the session cannot resolve again on its own.
_CALLER_INPUTS = {"extra_env": {"X_ENV": "kept-out-of-repr"}, "reasoning_effort_override": "high"}


def _caller_inputs(start: dict) -> dict:
    return {name: start.get(name) for name in _CALLER_INPUTS}


@pytest.mark.asyncio
async def test_the_restarted_session_keeps_the_callers_env_and_effort():
    """Started without them, the successor runs on the default env and effort."""
    starts: list[dict] = []
    mgr, key, runs, _order, _notices = await _setup(starts=starts, **_CALLER_INPUTS)

    assert await _restart(mgr, key, runs) == "recycled"

    assert [_caller_inputs(s) for s in starts] == [_CALLER_INPUTS, _CALLER_INPUTS]
    # The env can hold secrets, and a session's repr reaches logs.
    assert "kept-out-of-repr" not in repr(mgr._sessions[key])
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_live_effort_pick_replaces_the_recorded_override():
    """Started on the allocation's level, the successor would undo the live pick.

    The record is the only carrier of that pick: KAS reads no workspace file, so
    nothing else hands the successor the level the session runs.
    """
    starts: list[dict] = []
    mgr, key, runs, _order, _notices = await _setup(starts=starts, **_CALLER_INPUTS)
    mgr.record_effort_override(key, "max")
    mgr.record_effort_override("dashboard:no-such-chat", "low")

    assert await _restart(mgr, key, runs) == "recycled"

    assert starts[-1].get("extra_env") == _CALLER_INPUTS["extra_env"]
    assert starts[-1].get("reasoning_effort_override") == "max"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_live_clear_drops_the_recorded_override():
    """Cleared live, the successor starts on the default, not the allocation's level."""
    starts: list[dict] = []
    mgr, key, runs, _order, _notices = await _setup(starts=starts, **_CALLER_INPUTS)
    mgr.record_effort_override(key, "")

    assert await _restart(mgr, key, runs) == "recycled"

    assert starts[-1].get("extra_env") == _CALLER_INPUTS["extra_env"]
    assert starts[-1].get("reasoning_effort_override") is None
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_successor_keeps_the_callers_env_and_effort():
    """The reset's successor is rebuilt from the same identity as the restart's."""
    starts: list[dict] = []
    mgr, key, _runs, _order, _notices = await _setup(shared=False, starts=starts, **_CALLER_INPUTS)
    old = mgr._sessions[key]
    assert mgr.enqueue(key, "ts-2", "parked for the successor", force=True)

    assert await mgr.reset(key) is True
    await async_wait_until(
        lambda: (live := mgr._sessions.get(key)) is not None and live is not old,
        describe=lambda: f"no successor under the key: {list(mgr._sessions)}",
    )

    assert [_caller_inputs(s) for s in starts] == [_CALLER_INPUTS, _CALLER_INPUTS]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_restarted_session_keeps_the_task_kind():
    """Started without the kind, the successor's factory resolves no
    ``agent.task_kind_efforts`` pin and the session runs at the default effort."""
    starts: list[dict] = []
    mgr, key, runs, _order, _notices = await _setup(starts=starts, task_kind="review")
    assert mgr._sessions[key].task_kind == "review"

    assert await _restart(mgr, key, runs) == "recycled"

    assert [s.get("task_kind") for s in starts] == ["review", "review"]
    assert mgr._sessions[key].task_kind == "review"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_successor_keeps_the_task_kind():
    """The reset's successor is rebuilt from the same identity as the restart's."""
    starts: list[dict] = []
    mgr, key, _runs, _order, _notices = await _setup(
        shared=False, starts=starts, task_kind="review"
    )
    old = mgr._sessions[key]
    assert mgr.enqueue(key, "ts-2", "parked for the successor", force=True)

    assert await mgr.reset(key) is True
    await async_wait_until(
        lambda: (live := mgr._sessions.get(key)) is not None and live is not old,
        describe=lambda: f"no successor under the key: {list(mgr._sessions)}",
    )

    assert [s.get("task_kind") for s in starts] == ["review", "review"]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_session_that_named_no_kind_restarts_without_one():
    """A kind-less session rebuilds with exactly the arguments it started with."""
    starts: list[dict] = []
    mgr, key, runs, _order, _notices = await _setup(starts=starts)
    assert mgr._sessions[key].task_kind is None

    assert await _restart(mgr, key, runs) == "recycled"

    assert len(starts) == 2 and all("task_kind" not in s for s in starts)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_refused_teardown_keeps_the_carried_message():
    mgr, key, runs, _order, _notices = await _setup()
    await _restart(mgr, key, runs, "keep me")
    await mgr.get_or_create("dashboard:chat-1")  # a turn holds the successor

    assert not await mgr.discard_conversation(key, skip_if_busy=True)
    mgr.release(key)
    assert mgr.dequeue(key)[:2] == ("ts-1", "keep me")
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_superseded_restart_carries_nothing():
    """Another teardown already removed the session and discarded its queue."""
    mgr, key, runs, _order, _notices = await _setup()

    await _restart(mgr, key, runs, "discarded", before_restart=lambda: mgr._sessions.pop(key))

    assert not mgr.has_session(key)
    assert mgr.dequeue(key) is None
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_pump_can_put_a_carried_message_back():
    mgr, key, runs, _order, _notices = await _setup()
    await _restart(mgr, key, runs, "set aside")

    ts, text, kwargs = mgr.dequeue(key)
    assert mgr.enqueue(key, ts, text, force=True, **kwargs)
    assert mgr.dequeue(key)[:2] == ("ts-1", "set aside")
    await mgr.close_all()


@pytest.mark.asyncio
async def test_stop_sees_and_clears_the_carried_messages():
    """Slack's !stop clears only when a session exists; the successor is one."""
    mgr, key, runs, _order, _notices = await _setup()
    await _restart(mgr, key, runs, "alice's", "bob's")

    assert mgr.has_session(key)
    mgr.clear_queue(key, entries_queued_by("alice"))
    assert mgr.cancel_queued(key, "ts-2")
    assert mgr.dequeue(key) is None
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_successor_that_fails_to_start_keeps_the_old_session(slack_drain):
    holder, delivered = slack_drain
    mgr, key, runs, order, _notices = await _setup()
    session = mgr._sessions[key]
    holder["mgr"] = mgr

    result = await _restart(
        mgr, key, runs, "keep me", before_restart=lambda: order.append("fail-start")
    )

    assert result == "failed"
    assert mgr._sessions[key] is session
    assert "shutdown" not in order
    assert key in mgr._compaction_state.cooldown_until
    assert mgr._session_map._data[key]["sid"] == "sid-parent"
    # Nothing else drains the kept queue, so the failure wakes it too.
    await _settle()
    assert delivered == [("ts-1", "keep me")]
    order.remove("fail-start")
    await mgr.close_all()


@pytest.mark.parametrize("status, rearmed", [(None, True), ("failed", False)])
@pytest.mark.asyncio
async def test_a_kept_session_rearms_the_startup_context_only_without_a_status(status, rearmed):
    """With no status the harness can still finish the ``/compact`` after the next
    prompt is built, so that prompt carries the startup context; a reported
    ``failed`` means the harness is done with it."""
    from kiro_crew.acp.types import EVENT_COMPACTION_STATUS

    mgr, key, runs, order, _notices = await _setup()
    session = mgr._sessions[key]
    if status is not None:

        async def _reported(_command: str):
            yield SimpleNamespace(kind=EVENT_COMPACTION_STATUS, text=status)

        session.provider.stream_command = MagicMock(side_effect=_reported)

    result = await _restart(mgr, key, runs, before_restart=lambda: order.append("fail-start"))

    assert result == "failed"
    assert mgr._sessions[key] is session
    # The kept session's mark is on disk too, so a restart still owes it.
    assert (SessionMap().get_flag(key, COMPACTED_FLAG) is True) is rearmed
    session.needs_context_reinjection = False  # what a restart leaves
    assert mgr.consume_needs_reinjection(key) is rearmed
    order.remove("fail-start")
    await mgr.close_all()


@pytest.mark.parametrize("fail_start", [False, True])
@pytest.mark.asyncio
async def test_a_restart_records_one_recycled_end(monkeypatch, fail_start):
    """The old session's end is recorded once; a failed start re-opens its record."""
    import kiro_crew.session_compaction as sc

    mgr, key, runs, order, _notices = await _setup()
    calls: list[tuple[str, str]] = []

    async def _ended(k, *, end_reason):
        calls.append(("end", end_reason))

    async def _started(k, provider=None, *, trigger=None):
        calls.append(("start", ""))

    monkeypatch.setattr(sc, "record_session_ended", _ended)
    monkeypatch.setattr(sc, "record_session_started", _started)
    await _restart(
        mgr, key, runs, before_restart=(lambda: order.append("fail-start")) if fail_start else None
    )

    ends = [c for c in calls if c[0] == "end"]
    assert ends == [("end", sc.END_REASON_RECYCLED)]
    assert calls[-1] == (("start", "") if fail_start else ("end", sc.END_REASON_RECYCLED))
    if fail_start:
        order.remove("fail-start")
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_cancelled_successor_start_keeps_the_old_session(monkeypatch):
    """A cancel is not an Exception; the marker and resume id must still come back."""
    mgr, key, runs, _order, _notices = await _setup()
    session = mgr._sessions[key]

    async def _cancelled(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(mgr, "get_or_create", _cancelled)
    with pytest.raises(asyncio.CancelledError):
        await _restart(mgr, key, runs)

    assert key not in mgr._recycling
    assert mgr._sessions[key] is session
    assert mgr._session_map._data[key]["sid"] == "sid-parent"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_failed_start_leaves_a_racing_successors_resume_pointer(monkeypatch):
    mgr, key, runs, _order, _notices = await _setup()

    async def _racer_then_fail(*_args, **_kwargs):
        mgr._sessions[key] = SimpleNamespace(queue=[], cancelled=set())
        mgr._session_map.set(key, "sid-racer")
        raise RuntimeError("successor could not start")

    monkeypatch.setattr(mgr, "get_or_create", _racer_then_fail)
    assert await _restart(mgr, key, runs) == "failed"

    assert mgr._session_map._data[key]["sid"] == "sid-racer"
    mgr._sessions.pop(key)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_uncompactable_restart_also_waits_for_a_shared_sub_agent():
    """A backend with no compaction restarts at the threshold; that must hold too."""
    mgr, key, runs, order, notices = await _setup()
    session = mgr._sessions[key]

    task = asyncio.ensure_future(mgr._compaction._recycle_unmanaged(key, session, 95.0))
    await async_wait_until(lambda: notices, describe=lambda: notices)
    assert not task.done()
    assert order == [], "the restart must not fire while the sub-agent runs"
    assert notices == [(False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS)]

    runs.finish()
    assert await await_until(task, what="recycle_unmanaged completed") == "recycled"
    assert order == ["shutdown"]
    assert runs.cancelled == []
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_uncompactable_hold_does_not_say_a_compaction_failed(monkeypatch, tmp_path):
    """A backend with no compaction has none to fail, so neither surface may say so.

    The dashboard leg runs its own callback, so its text is the one the outcome picks.
    """
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.testing.wait import await_until

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.wire_session_compact_callback()
    dashboard = state.sessions.set_compact_callback.call_args.args[0]
    slot = state.get_or_create_slot("chat-1")
    mgr, key, runs, _order, _notices = await _setup()
    channel: list[str] = []
    posted = asyncio.Event()

    async def _both_surfaces(k, pct, *, success, outcome="compacted"):
        await dashboard(k, pct, success=success, outcome=outcome)
        channel.append(notice_text("slack", pct, success=success, outcome=outcome))
        posted.set()

    mgr.set_compact_callback(_both_surfaces)
    task = asyncio.ensure_future(mgr._compaction._recycle_unmanaged(key, mgr._sessions[key], 95.0))
    await await_until(posted, what="the hold's waiting notice")

    rows = [m["content"] for m in slot.messages if m.get("meta", {}).get("kind") == "compaction"]
    assert len(rows) == 1 and len(channel) == 1, (rows, channel)
    for text in (*rows, *channel):
        assert "95%" in text and "waiting for its sub-agents" in text, text
        assert "fail" not in text.lower(), text

    runs.finish()
    assert await await_until(task, what="the uncompactable restart") == "recycled"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_report_waiting_on_the_parent_lands_on_the_fresh_session():
    """A finished child's report queues for the parent turn the hold is keeping.

    It must not be handed the process the restart is about to shut down.
    """
    mgr, key, runs, order, _notices = await _setup()
    session = mgr._sessions[key]

    task = asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0))
    await _settle()
    report = asyncio.ensure_future(mgr.get_or_create("dashboard:chat-1"))
    # Deterministic order: the report is parked on the held turn's lease before
    # the restart runs, so it cannot race the successor's start.
    await until_parked(
        session.semaphore, describe=lambda: "report task not yet parked on semaphore"
    )
    assert not report.done(), "the report waits while the hold keeps the turn"

    runs.finish()
    assert await await_until(task, what="compact_in_place completed") == "recycled"
    provider, _is_new, _ = await await_until(report, what="report task completed")
    assert provider is not session.provider
    assert mgr.get_provider(key) is provider
    # Exactly one process ends: the old one. The successor is the one start the
    # restart makes and the report joins it, so no duplicate start is shut down.
    assert order == ["shutdown"]
    mgr.release(key)
    await mgr.close_all()


@pytest.mark.parametrize("uncompactable", [False, True])
@pytest.mark.asyncio
async def test_restart_stops_the_sub_agent_with_a_stopped_report_at_the_timeout(uncompactable):
    """The chat lives on after the restart, so the stop must report home.

    The parent-end teardown would mark the run out of delivery instead. Both arms
    share the hold, so the reason names neither: a backend with no compaction has
    no failed one to blame.
    """
    mgr, key, runs, order, _notices = await _setup(wait_secs=0.05)
    session = mgr._sessions[key]
    restart = mgr._compaction._recycle_unmanaged if uncompactable else mgr._compact_in_place

    assert (
        await await_until(
            asyncio.ensure_future(restart(key, session, 95.0)), what="restart completed"
        )
        == "recycled"
    )

    assert runs.stopped_reports == [("a1", "stopped at a context restart")]
    assert runs.cancelled == [], "the parent-end teardown drops the report"
    assert order == ["stop", "shutdown"], "sub-agents stop before the process goes"
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_sub_agent_on_its_own_process_does_not_hold_the_restart():
    mgr, key, runs, order, notices = await _setup(shared=False)
    session = mgr._sessions[key]

    assert (
        await await_until(
            asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0)),
            what="compact_in_place completed",
        )
        == "recycled"
    )

    assert order == ["shutdown"]
    assert runs.cancelled == []
    assert (False, COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS) not in notices
    await mgr.close_all()


class _ReapStillRunning(_Runs):
    """A shared sub-agent whose reap has started but that still reads live."""

    async def cancel(self, agent_id: str) -> bool:
        self.order.append("stop")
        self.stopped_reports.append((agent_id, self.child._stop_origin))
        self.child._reap_started = True
        return True


def _hold_the_mark_write(monkeypatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the failed arm's reinjection-mark write open until the test sets *written*."""
    writing, written = asyncio.Event(), asyncio.Event()
    write_mark = session_compaction_mark.aflush

    async def _held_write(session_map, mark_key):
        writing.set()
        await await_until(written, what="the test releasing the mark write")
        await write_mark(session_map, mark_key)

    monkeypatch.setattr(session_compaction_mark, "aflush", _held_write)
    return writing, written


@pytest.mark.parametrize("sub_agent", ["stopped_by_the_stop", "still_live", "on_its_own_process"])
@pytest.mark.asyncio
async def test_a_hard_stop_while_the_failed_compaction_writes_its_mark_settles_cancelled(
    monkeypatch, sub_agent
):
    """The failed arm writes the reinjection mark before the hold starts, so a force
    Stop can land there. It resets the parent, stopping the sub-agent that shares its
    process, and respawns the successor, so the restart is stale whatever the
    sub-agent reads afterwards: the compaction settles cancelled with no hold, no
    second stop and no second shutdown."""
    mgr, key, runs, order, notices = await _setup(shared=sub_agent != "on_its_own_process")
    if sub_agent == "still_live":
        mgr.set_child_teardown_handler(None)
        runs = _ReapStillRunning(key, order)
        mgr.set_child_teardown_handler(runs)
    session = mgr._sessions[key]
    writing, written = _hold_the_mark_write(monkeypatch)
    task = asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0))
    await await_until(writing, what="the failed compaction writing its reinjection mark")

    assert await mgr.stop_turn(key, force=True) == "hard"
    written.set()
    assert await await_until(task, what="the compaction settling") == "cancelled"
    assert notices == [(False, COMPACT_OUTCOME_CANCELLED)]
    stop = [] if sub_agent == "on_its_own_process" else ["stop"]
    assert order == [*stop, "shutdown"], "the Stop's reset is the only stop and shutdown"
    assert runs.cancelled == []
    runs.finish()
    await mgr.close_all()


@pytest.mark.parametrize("arm", ["restart", "compacts_on_its_own"])
@pytest.mark.asyncio
async def test_a_hard_stop_recorded_before_its_reset_settles_the_failed_compaction_cancelled(
    monkeypatch, arm
):
    """A force Stop is recorded first and resets the parent only after it aborts the
    session's gateway work, so the mark write can return while the failed session is
    still registered. Both arms after the write read that Stop: the restart, which
    would hold for the live sub-agent, and the arm for a backend that compacts on its
    own, which would report a failure. The compaction settles cancelled at once, and
    the Stop's reset is the only stop and shutdown."""
    mgr, key, runs, order, notices = await _setup()
    session = mgr._sessions[key]
    if arm == "compacts_on_its_own":
        session.provider.harness_managed_compaction_backend = "kas"
    writing, written = _hold_the_mark_write(monkeypatch)
    lifecycle = mgr._lifecycle_boundary()
    real_abort = lifecycle._send_abort_for_session
    aborting, aborted = asyncio.Event(), asyncio.Event()

    async def _held_abort(abort_key, abort_session):
        aborting.set()
        await await_until(aborted, what="the test releasing the Stop's abort")
        await real_abort(abort_key, abort_session)

    lifecycle._send_abort_for_session = _held_abort  # type: ignore[method-assign]
    task = asyncio.ensure_future(mgr._compact_in_place(key, session, 95.0))
    await await_until(writing, what="the failed compaction writing its reinjection mark")
    stop = asyncio.ensure_future(mgr.stop_turn(key, force=True))
    await await_until(aborting, what="the Stop recorded and aborting before its reset")

    written.set()
    assert await await_until(task, what="the compaction settling") == "cancelled"
    assert mgr._sessions.get(key) is session, "the Stop's reset has not run yet"
    assert notices == [(False, COMPACT_OUTCOME_CANCELLED)]
    aborted.set()
    assert await await_until(stop, what="the Stop's reset") == "hard"
    assert order == ["stop", "shutdown"], "the Stop's reset is the only stop and shutdown"
    assert runs.cancelled == []
    runs.finish()
    await mgr.close_all()


def test_a_channel_is_told_the_restart_is_waiting():
    text = notice_text("slack", 95.0, success=False, outcome=COMPACT_OUTCOME_WAITING_FOR_SUBAGENTS)

    assert "waiting for its sub-agents" in text
    assert "cooldown" not in text


@pytest.mark.parametrize("uncompactable", [False, True])
@pytest.mark.asyncio
async def test_a_force_stop_during_the_successor_start_frees_the_old_permit_once(uncompactable):
    """A hard Stop while the restart waits on its successor's start resets the held session.

    That reset releases the held permit for the restart, and the successor's claim
    takes the Stop's record of it, so the restart must not release the permit again.
    """
    order: list[str] = []
    base = _factory(order)
    entered, opened = asyncio.Event(), asyncio.Event()
    made: list = []

    def factory(*args, **kwargs):
        provider = base(*args, **kwargs)
        made.append(provider)
        if len(made) == 2:  # the successor the restart starts

            async def _start(*_args, **_kwargs):
                entered.set()
                await opened.wait()

            provider.start.side_effect = _start
        return provider

    mgr = SessionManager(KiroCrewConfig(), provider_factory=factory)
    await mgr.get_or_create("dashboard:chat-1")
    key = mgr._fold_key("dashboard:chat-1")
    mgr.release(key)
    session = mgr._sessions[key]
    restart = mgr._compaction._recycle_unmanaged if uncompactable else mgr._compact_in_place
    task = asyncio.ensure_future(restart(key, session, 95.0))
    await await_until(entered, what="the successor's start")

    assert await mgr.stop_turn(key, force=True) == "hard"
    opened.set()
    try:
        assert await await_until(task, what="the restart") == "recycled"
    except ValueError as exc:
        pytest.fail(f"the restart released the reset session's permit again: {exc}")
    await await_until(asyncio.gather(*mgr._background_tasks), what="the Stop's respawn")

    assert not session.semaphore.locked()
    successor = mgr._sessions[key]
    assert successor is not session and not successor.semaphore.locked()
    provider, _is_new, _ = await finished(
        mgr.get_or_create("dashboard:chat-1"), "a claim after the restart"
    )
    assert provider is successor.provider and successor.semaphore.locked()
    mgr.release(key)
    await mgr.close_all()
