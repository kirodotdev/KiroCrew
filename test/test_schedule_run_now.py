"""A person's Run now of a chat's schedule (``CronService.trigger_run`` on the schedules'
engine) is an occurrence of its own: it wakes the chat now and leaves the scheduled ones as
they were.

Real inbox store, real cron engine on its own store, real signatures; the chat is a recorder
(``inbox_worker._receive``), as in ``test_schedule_wakes.py``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Chat:
    def __init__(self) -> None:
        self.taken: list[str] = []

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        self.taken.append(message.delivery_id)
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


async def _wakes() -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    return wakes


async def _run_now(wakes: ChatWakes, job_id: str, taken: int, chat: Chat) -> None:
    """Press Run now and wait until the chat took it and the run ended."""
    assert wakes.cron is not None
    assert wakes.cron.trigger_run(job_id)
    await async_wait_until(lambda: len(chat.taken) >= taken)
    await async_wait_until(lambda: not wakes.cron.is_running(job_id))


def test_a_run_now_id_is_never_a_scheduled_occurrence() -> None:
    minute = 1_800_000_000 - 1_800_000_000 % 60
    manual = chat_wakes.manual_occurrence(minute)
    assert manual != minute and manual >= chat_wakes._MANUAL_FROM
    assert chat_wakes.is_manual(f"sch_j1_{manual}") and chat_wakes.is_manual(f"schq_j1_{manual}")
    assert not chat_wakes.is_manual(f"sch_j1_{minute}")
    assert not chat_wakes.is_manual("outside_event_1")


@pytest.mark.asyncio
async def test_a_one_time_schedule_run_early_still_wakes_at_its_time(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "check the deploy", {"at_ts": time.time() + 600}, follows=True
        )
        await _run_now(wakes, made["id"], 1, chat)
        assert chat_wakes.is_manual(chat.taken[0])
        job = wakes.cron.get_job(made["id"])
        assert job is not None
        await wakes._fire(job)  # its own time comes
        assert chat.taken[1] == f"sch_{job.id}_{int(job.schedule.at_ts)}"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_run_now_before_a_restart_leaves_the_due_wake_after_it(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "check the deploy", {"at_ts": time.time() + 600}, follows=True
        )
        await _run_now(wakes, made["id"], 1, chat)
    finally:
        await wakes.stop()
    again = await _wakes()
    try:
        job = again.cron.get_job(made["id"]) if again.cron is not None else None
        assert job is not None
        await again._fire(job)
        assert chat.taken == [chat.taken[0], f"sch_{job.id}_{int(job.schedule.at_ts)}"]
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_quiet_time_schedule_run_now_comes_at_once(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check the reviews", {"every_secs": 1800}, follows=True)
        assert wakes.idle is not None
        # Its last turn just ended, so its own next wake is 30 minutes away.
        wakes.idle.ended(made["id"], time.time())
        await _run_now(wakes, made["id"], 1, chat)
        assert chat.taken[0].startswith(f"schq_{made['id']}_")
        assert chat_wakes.is_manual(chat.taken[0])
        assert wakes.released(CHAT, chat.taken[0])
        assert not wakes.released(CHAT, f"schq_{made['id']}_1800000000")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cron_schedule_run_twice_in_one_minute_wakes_twice(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "summarize", {"cron_expr": "0 17 * * *", "timezone": "UTC"}, follows=True
        )
        await _run_now(wakes, made["id"], 1, chat)
        await _run_now(wakes, made["id"], 2, chat)
        assert len(set(chat.taken)) == 2
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cancel_names_who_removed_it(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    try:
        tool = await wakes.schedule(CHAT, "a", {"at_ts": time.time() + 600}, follows=True)
        person = await wakes.schedule(CHAT, "b", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron is not None
        seen: list[tuple[str, str]] = []
        remove = wakes.cron.remove_job_async

        async def recorded(job_id: str, *, actor: str, source: str, **kw: Any) -> bool:
            seen.append((actor, source))
            return await remove(job_id, actor=actor, source=source, **kw)

        monkeypatch.setattr(wakes.cron, "remove_job_async", recorded)
        assert await wakes.cancel(CHAT, tool["id"])
        assert await wakes.cancel(CHAT, person["id"], actor="owner", source="dashboard")
        assert seen == [("agent", "schedule tool"), ("owner", "dashboard")]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_run_now_of_a_held_quiet_time_wake_brings_that_one_now(
    key: None, home: Path, chat: Chat
) -> None:
    """Its scheduled wake is pending and held for quiet: Run now sends nothing new, and the
    held one comes at once, one event."""
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check the reviews", {"every_secs": 1800}, follows=True)
        assert wakes.idle is not None and wakes.cron is not None and wakes.pending is not None
        wakes.idle.ended(made["id"], time.time())  # quiet for 30 more minutes
        job = wakes.cron.get_job(made["id"])
        assert job is not None
        scheduled = asyncio.create_task(wakes._fire(job))
        await async_wait_until(lambda: bool(wakes.pending.row(made["id"]).pending))
        held = wakes.pending.row(made["id"]).pending
        assert not chat_wakes.is_manual(held) and chat.taken == []
        await _run_now(wakes, made["id"], 1, chat)
        assert chat.taken == [held]
        await asyncio.wait_for(scheduled, default_timeout())
        assert chat.taken == [held]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_run_now_in_a_minute_that_ran_leaves_that_minute_done_after_a_restart(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cron minute ran and ended, Run now comes in the same minute and sends, and after a
    restart that minute's fire sends nothing again."""
    minute = int(time.time()) // 60 * 60
    monkeypatch.setattr(chat_wakes, "occurrence", lambda job, now: minute)
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "summarize", {"cron_expr": "0 17 * * *", "timezone": "UTC"}, follows=True
        )
        job = wakes.cron.get_job(made["id"]) if wakes.cron is not None else None
        assert job is not None
        await wakes._fire(job)
        assert chat.taken == [f"sch_{job.id}_{minute}"]
        await _run_now(wakes, made["id"], 2, chat)
        assert chat_wakes.is_manual(chat.taken[1])
    finally:
        await wakes.stop()
    again = await _wakes()
    try:
        job = again.cron.get_job(made["id"]) if again.cron is not None else None
        assert job is not None
        await asyncio.wait_for(again._fire(job), default_timeout())
        assert len(chat.taken) == 2
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_run_now_of_a_quiet_time_schedule_counts_toward_its_wake_limit(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 1800}, follows=True)
        assert wakes.idle is not None
        await _run_now(wakes, made["id"], 1, chat)
        await async_wait_until(lambda: wakes.idle.wakes(made["id"]) == 1)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_one_time_schedule_due_behind_a_pending_run_now_sends_it_and_stays_due(
    key: None, home: Path, chat: Chat
) -> None:
    """A Run now whose send did not land is still pending at the schedule's own time: that
    fire sends the Run now (its own id), counts as skipped, and the schedule stays due, so
    its own wake-up comes on the next fire."""
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        manual = f"sch_{made['id']}_{chat_wakes.manual_occurrence(time.time())}"
        await wakes._claim_pending(made["id"], manual)  # claimed, its send never landed
        job = wakes.cron.get_job(made["id"]) if wakes.cron is not None else None
        assert job is not None
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert chat.taken == [manual]
        assert job.run_skipped and job.run_before_due
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert chat.taken == [manual, f"sch_{job.id}_{int(job.schedule.at_ts)}"]
    finally:
        await wakes.stop()
