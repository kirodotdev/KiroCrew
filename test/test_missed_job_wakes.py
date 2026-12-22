"""A background job whose end the engine told nobody: Kiro Crew tells the chat's agent.

KAS drops a job's notice when the turn that held it ends in an error, and starts no turn
for it. ``dashboard.missed_job_wakes`` then queues one ``[Automation notice]`` on the
chat, once it has been idle for the wake grace.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import missed_job_wakes as missed
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND, TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until

SID = "sid-1"


class _Slot(SimpleNamespace):
    def queue_append(self, content: str, kind: str = "", meta: dict | None = None) -> str:
        self.queued.append({"content": content, "kind": kind, "meta": meta})
        return f"q{len(self.queued)}"


class _Clock:
    """The watcher's sleep: each one ends only when the test says so."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self._gate = asyncio.Semaphore(0)

    async def sleep(self, secs: float) -> None:
        self.asked.append(secs)
        await self._gate.acquire()

    async def tick(self) -> None:
        """Let one sleep end, and wait until the watcher sleeps again or is done."""
        self._gate.release()
        for _ in range(20):
            await asyncio.sleep(0)


@pytest.fixture
def chat(monkeypatch):
    slot = _Slot(key="chat-1", agent="kirocrew", linked_session_key="", queued=[])
    provider = object()
    state = SimpleNamespace(
        _slots={slot.key: slot},
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
        _background_tasks=set(),
        frames=[],
    )
    state.broadcast_ws = lambda kind, payload: state.frames.append((kind, payload))
    monkeypatch.setattr(bt, "provider_session", lambda _p: (SID, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    # The session is idle past the grace as soon as no turn runs on it.
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    monkeypatch.setattr(missed, "_turns_allowed", lambda: True)
    drained: list[Any] = []

    async def _drain(_state: Any, slot_: Any) -> list[str]:
        drained.append(slot_)
        return ["q1"]

    monkeypatch.setattr(session_deliver, "_drain_idle_queue", _drain)
    dash_bt.watch(state, slot, provider)
    return SimpleNamespace(state=state, slot=slot, drained=drained)


def _job(status: str, job: str = "job-a", **fields: Any) -> None:
    bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=status, description="run tests", **fields)


def _lose_the_notice(job: str = "job-a") -> None:
    bt.STORE.note_prompt_start(SID)
    bt.STORE.note_wake_notification(SID, job, f"n-{job}", buffered=True)
    bt.STORE.note_turn_end(SID, failed=True)


@pytest.mark.asyncio
async def test_a_lost_end_starts_one_turn_that_names_the_job(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_FAILED, exit_code=2)
        _lose_the_notice()
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        [entry] = chat.slot.queued
        assert entry["kind"] == AUTOMATION_NOTICE_KIND
        assert entry["content"].startswith("[Automation notice] ")
        for part in ('"run tests"', "job-a", "failed", "exit code 2", "job_list"):
            assert part in entry["content"]
        assert entry["meta"][TEXT_INJECTED_META_KEY] is True
        assert chat.drained == [chat.slot]
        assert bt.STORE.notes_pending(SID) is False
        # Told once: nothing waits any more.
        await clock.tick()
        assert len(chat.slot.queued) == 1
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_two_lost_ends_share_one_turn(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        for job in ("job-a", "job-b"):
            _job(bt.STATUS_RUNNING, job)
            _job(bt.STATUS_COMPLETED, job)
        bt.STORE.note_prompt_start(SID)
        for job in ("job-a", "job-b"):
            bt.STORE.note_wake_notification(SID, job, f"n-{job}", buffered=True)
        bt.STORE.note_turn_end(SID, failed=True)
        await async_wait_until(lambda: clock.asked)
        assert len(clock.asked) == 1  # one watcher per session
        await clock.tick()
        [entry] = chat.slot.queued
        assert "job-a" in entry["content"] and "job-b" in entry["content"]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_an_end_the_agent_was_told_starts_nothing(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        bt.STORE.note_prompt_start(SID)
        bt.STORE.note_wake_notification(SID, "job-a", "n1", buffered=True)
        await async_wait_until(lambda: clock.asked)
        bt.STORE.note_notice_read(SID, "n1")
        bt.STORE.note_turn_end(SID)
        await clock.tick()
        assert chat.slot.queued == [] and chat.drained == []
        assert not [t for t in chat.state._background_tasks if not t.done()]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_the_watcher_waits_while_a_turn_still_may_read_the_notice(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        bt.STORE.note_prompt_start(SID)
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        bt.STORE.note_wake_notification(SID, "job-a", "n1", buffered=True)
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        assert chat.slot.queued == [] and len(clock.asked) == 2
        bt.STORE.note_turn_end(SID, failed=True)
        await clock.tick()
        assert len(chat.slot.queued) == 1
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_past_the_wake_cap_no_turn_starts_and_the_end_is_let_go(chat, monkeypatch):
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _state, _key: False)
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        _lose_the_notice()
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        assert chat.slot.queued == []
        assert bt.STORE.notes_pending(SID) is False
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_with_agent_started_turns_off_no_turn_starts(chat, monkeypatch):
    monkeypatch.setattr(missed, "_turns_allowed", lambda: False)
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        _lose_the_notice()
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        assert chat.slot.queued == []
    finally:
        uninstall()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("live", "jobs_on"),
    [
        pytest.param(("sid-2", bt.BACKEND_KAS), True, id="a-new-session"),
        pytest.param((SID, bt.BACKEND_CLAUDE), True, id="another-backend"),
        pytest.param((SID, bt.BACKEND_KAS), False, id="jobs-now-off"),
    ],
)
async def test_a_chat_that_moved_on_from_the_session_is_told_nothing(
    chat, monkeypatch, live, jobs_on
):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        _lose_the_notice()
        await async_wait_until(lambda: clock.asked)
        monkeypatch.setattr(bt, "provider_session", lambda _p: live)
        monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: jobs_on)
        await clock.tick()
        assert chat.slot.queued == [] and chat.drained == []
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_a_session_with_no_chat_or_another_backend_is_not_watched(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        for sid, backend in (("sid-run", bt.BACKEND_KAS), (SID, bt.BACKEND_CLAUDE)):
            bt.STORE.upsert(sid, backend, "j", status=bt.STATUS_COMPLETED)
            bt.STORE.note_wake_notification(sid, "j", "n-j")
            assert bt.STORE.notes_pending(sid) is True
        await asyncio.sleep(0)
        assert clock.asked == []
    finally:
        uninstall()


def _lose_another(job: str) -> None:
    _job(bt.STATUS_RUNNING, job)
    _job(bt.STATUS_COMPLETED, job)
    _lose_the_notice(job)


@pytest.mark.asyncio
async def test_a_job_that_ends_while_the_notice_is_handed_over_is_told_too(chat, monkeypatch):
    """Starting the notice's turn takes a moment, and another job can end in it."""
    clock = _Clock()
    drained: list[Any] = []

    async def _drain(_state: Any, slot: Any) -> list[str]:
        drained.append(slot)
        if len(drained) == 1:
            _lose_another("job-b")
        return ["q1"]

    monkeypatch.setattr(session_deliver, "_drain_idle_queue", _drain)
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _lose_another("job-a")
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        await clock.tick()
        first, second = chat.slot.queued
        assert "job-a" in first["content"] and "job-b" not in first["content"]
        assert "job-b" in second["content"] and "job-a" not in second["content"]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_a_job_that_ends_just_before_the_watchers_last_look_is_told(chat):
    """The end reaches the store one frame before KAS's notice of it does."""
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        bt.STORE.note_prompt_start(SID)
        bt.STORE.note_wake_notification(SID, "job-a", "n-job-a", buffered=True)
        await async_wait_until(lambda: clock.asked)
        bt.STORE.note_notice_read(SID, "n-job-a")
        bt.STORE.note_turn_end(SID)
        _job(bt.STATUS_RUNNING, "job-b")
        _job(bt.STATUS_COMPLETED, "job-b")
        await clock.tick()  # nothing is unread at this look
        assert chat.slot.queued == []
        _lose_the_notice("job-b")
        await clock.tick()
        [entry] = chat.slot.queued
        assert "job-b" in entry["content"] and "job-a" not in entry["content"]
        assert not [t for t in chat.state._background_tasks if not t.done()]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_a_notice_that_comes_long_after_the_jobs_end_and_is_lost_is_told(chat):
    """The engine can be slow: any time may pass between a job's end and its notice."""
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        await clock.tick()  # the grace after the end passes with no notice
        assert chat.slot.queued == []
        _lose_the_notice()
        await clock.tick()
        [entry] = chat.slot.queued
        assert "job-a" in entry["content"]
        await clock.tick()
        assert len(chat.slot.queued) == 1
        assert not [t for t in chat.state._background_tasks if not t.done()]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_a_notice_that_comes_before_the_jobs_end_and_is_lost_is_told(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _lose_the_notice()
        await asyncio.sleep(0)
        assert clock.asked == []  # the job still runs
        _job(bt.STATUS_COMPLETED)
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        assert ["job-a" in entry["content"] for entry in chat.slot.queued] == [True]
    finally:
        uninstall()


@pytest.mark.asyncio
async def test_the_dashboards_own_install_watches_for_lost_ends(chat, monkeypatch):
    clock = _Clock()
    real_install = missed.install
    monkeypatch.setattr(missed, "install", lambda state: real_install(state, sleep=clock.sleep))
    dash_bt.install(chat.state)
    try:
        _lose_another("job-a")
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        assert len(chat.slot.queued) == 1
    finally:
        dash_bt.uninstall()


@pytest.mark.parametrize("switch", [True, False])
def test_the_operators_switch_decides_whether_a_notice_may_start_a_turn(monkeypatch, switch):
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agent.agent_started_turns = switch
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    assert missed._turns_allowed() is switch


@pytest.mark.asyncio
async def test_uninstall_ends_the_watchers(chat):
    clock = _Clock()
    uninstall = missed.install(chat.state, sleep=clock.sleep)
    _lose_another("job-a")
    await async_wait_until(lambda: clock.asked)
    [watcher] = chat.state._background_tasks
    uninstall()
    await asyncio.wait({watcher}, timeout=5)
    assert watcher.cancelled()


def test_the_notice_holds_no_credential_a_job_was_named_with():
    secret = github_classic(seed=91)
    task = bt.BackgroundTask(id="j", backend=bt.BACKEND_KAS, description=f"curl {secret}")
    task.status = bt.STATUS_COMPLETED
    assert secret not in missed.notice_text([task])


# ── the notice's turn has a job wake's approval rules ──


def _turn(meta: dict | None) -> Any:
    row = None if meta is None else {"role": "inject", "content": "x", "meta": meta}
    return SimpleNamespace(_current_message=row, _kas_wake=False, _kas_wake_mark=None)


def test_only_the_turn_the_notice_opened_is_a_notice_turn():
    assert missed.is_notice_turn(_turn({missed.JOB_NOTICE_META_KEY: True})) is True
    assert missed.is_notice_turn(_turn({"injectKind": "automation_notice"})) is False
    assert missed.is_notice_turn(_turn(None)) is False


def test_the_notices_turn_is_held_to_a_wakes_approvals(chat):
    turn = _turn({missed.JOB_NOTICE_META_KEY: True})
    dash_bt.note_typed_turn(turn, chat.slot, object())
    assert turn._kas_wake is True
    typed = _turn({})
    dash_bt.note_typed_turn(typed, chat.slot, object())
    assert typed._kas_wake is False


# ── the notice's turn through the real runner ──


def _runner_chat(tmp_path, stream):
    """A chat whose model is *stream*, and the row the drain writes for a notice."""
    from test_acp_tool_identity import _stub_state

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    client = MagicMock()
    client.stream = client.stream_command = stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    row = {
        "role": "inject",
        "content": "[Automation notice] a job ended",
        "meta": {TEXT_INJECTED_META_KEY: True, missed.JOB_NOTICE_META_KEY: True},
    }
    return state, slot, row


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [False, True])
async def test_the_notice_starts_its_turn_through_the_real_queue(tmp_path, monkeypatch, linked):
    """In a chat mirrored to a Slack thread too: the drain drops an entry that does not say
    the mirror was there when it was queued."""

    async def _unused(_msg):
        raise AssertionError("the turn itself is stubbed")
        yield  # pragma: no cover -- makes this an async generator

    state, slot, _row = _runner_chat(tmp_path, _unused)
    if linked:
        state.sessions.get_slack_link = MagicMock(return_value=("1.2", "C1"))
    provider = object()
    state.sessions.get_provider = MagicMock(return_value=provider)
    monkeypatch.setattr(bt, "provider_session", lambda _p: (SID, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    monkeypatch.setattr(missed, "_turns_allowed", lambda: True)
    started: list[tuple[str, Any]] = []

    async def _run(_state, _slot, message, **kwargs):
        started.append((message, SimpleNamespace(_current_message=kwargs["_current_message"])))

    monkeypatch.setattr(chat_runner, "_run_chat", _run)
    dash_bt.watch(state, slot, provider)
    clock = _Clock()
    uninstall = missed.install(state, sleep=clock.sleep)
    try:
        _job(bt.STATUS_RUNNING)
        _job(bt.STATUS_COMPLETED)
        _lose_the_notice()
        await async_wait_until(lambda: clock.asked)
        await clock.tick()
        await async_wait_until(lambda: started, describe=lambda: f"rows: {slot.messages}")
    finally:
        uninstall()
    [(message, turn)] = started
    assert message.startswith("[Automation notice] ") and missed.is_notice_turn(turn)
    assert slot._queue == []


@pytest.mark.asyncio
async def test_the_retry_of_a_notices_turn_is_a_notice_turn_too(tmp_path, monkeypatch):
    """Without the mark the retry runs on the chat's own approvals, not a wake's."""

    async def _die(_msg):
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    state, slot, row = _runner_chat(tmp_path, _die)
    drain = chat_runner._start_next_queued_turn
    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", AsyncMock(return_value=False))
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await chat_runner._run_chat(state, slot, row["content"], _current_message=row)
    [entry] = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert entry["meta"][missed.JOB_NOTICE_META_KEY] is True

    retried: list[Any] = []

    async def _run(_state, _slot, _message, **kwargs):
        retried.append(SimpleNamespace(_current_message=kwargs["_current_message"]))

    monkeypatch.setattr(chat_runner, "_run_chat", _run)
    assert await drain(state, slot) is True
    await slot.task
    assert [missed.is_notice_turn(turn) for turn in retried] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("notice", [True, False])
@pytest.mark.parametrize("someone_else_wrote", [True, False])
async def test_a_notices_turn_follows_the_chats_mode_only_where_a_wake_does(
    tmp_path, monkeypatch, notice, someone_else_wrote
):
    seen: list[bool] = []

    async def _answer(_msg):
        seen.append(slot._turn_mode_opener)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="read it")

    state, slot, row = _runner_chat(tmp_path, _answer)
    slot._wake_foreign_wrote = slot._others_wrote = someone_else_wrote
    if not notice:
        del row["meta"][missed.JOB_NOTICE_META_KEY]
    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", AsyncMock(return_value=False))
    await chat_runner._run_chat(state, slot, row["content"], _current_message=row)
    assert seen == [notice and not someone_else_wrote]
