"""A crewmate's scheduled turn is delivered by its worker report, not also by the owner's DM.

When ``note_cron_result`` records the run in the crewmate's thread, that report is
the run's delivery to the Bot: the Slack leg's owner-DM fallback and the scheduling
conversation's channel leg stand down. An unpinned job's dedup anchor advances as
after any confirmed delivery. A destination the job pinned (``channel``, or
``channel_type`` with ``target_id``) still gets its post and advances the anchor only
when that post succeeds. A cron that is no crewmate's, and a crewmate's cron whose
report finds no thread, keep the owner DM.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import mate_worker
from kiro_crew import members as members_mod
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.slack import gateway

CAPTURED = ExecutionContext("alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew")


class _State:
    """The dashboard state delivery reads: one idle crewmate thread, a bell, no tabs."""

    def __init__(self):
        self.thread = SimpleNamespace(
            key="member-alpha",
            agent="alpha",
            mode=members_mod.DM_SLOT_MODE,
            executor="",
            running=False,
            _queue=[],
            task=None,
        )
        self._slots = {self.thread.key: self.thread}
        self.dashboard_state = self
        self.notify = MagicMock()

    def get_slot(self, key):
        return self._slots.get(key)

    def has_slot(self, key):
        return False


@pytest.fixture
def woken(monkeypatch):
    """Every hidden turn the flush starts, as ``(thread key, prompt)``."""
    turns: list[tuple[str, str]] = []
    from kiro_crew.dashboard import mate_welcome

    monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda state: False)

    def _dispatch(state, slot, prompt, *, human_seen, sound_automation=None):
        turns.append((slot.key, prompt))

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", _dispatch)
    monkeypatch.setattr(wakes, "page_line", lambda slug: "", raising=False)
    monkeypatch.setattr(
        members_mod,
        "read_dm_binding",
        lambda slug: {"slot_key": "member-alpha", "member": "alpha"} if slug == "alpha" else None,
    )
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    return turns


def _job(**over) -> CronJob:
    fields = {
        "id": "hourly",
        "name": "pr watch",
        "message": "check the PR",
        "member_id": "alpha",
        "execution_context": CAPTURED.to_record(),
        "hide_in_chat": True,
        "last_posted_hash": "old",
    }
    fields.update(over)
    return CronJob(**fields)


def _orchestrator(state):
    gw = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    gw.dashboard_state = state
    gw.sessions = None
    gw._owner_id = "UOWNER"
    gw.slack = MagicMock()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    gw.slack.post_message = AsyncMock()
    gw._open_dm_with_retry = AsyncMock(return_value="DOWNER")
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    return gw


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if others:
        await asyncio.wait(others, timeout=5)


async def _deliver(gw, job, result="PR is green", rh="new", session_key=None):
    out = await gateway.GatewayOrchestrator._deliver_cron_agent_result(
        gw, job, session_key or f"cron:{job.id}", SimpleNamespace(cwd=""), result, rh, None, None
    )
    await _settle()
    return out


def _slack_channels(gw) -> list[str]:
    return [call.args[0] for call in gw.slack.post_blocks.await_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over, session_key",
    [
        ({}, None),
        ({"delete_after_run": True}, None),
        (
            {"new_chat_per_run": True, "persistent_session": False},
            "cron:hourly:run-1",
        ),
    ],
    ids=["recurring", "one-shot", "new-chat-per-run"],
)
async def test_a_reported_crewmate_run_posts_nothing_to_the_owner(woken, over, session_key):
    state = _State()
    gw = _orchestrator(state)
    job = _job(**over)

    await _deliver(gw, job, session_key=session_key)

    assert [key for key, _ in woken] == ["member-alpha"]
    gw.slack.post_blocks.assert_not_awaited()
    gw._open_dm_with_retry.assert_not_awaited()
    gw._deliver_cron_to_channel.assert_not_awaited()
    # The report was the delivery, so the next identical run is a repeat.
    assert job.last_posted_hash == "new"


@pytest.mark.asyncio
async def test_a_crewmate_runs_repeat_after_its_report_wakes_and_posts_nothing(woken):
    state = _State()
    gw = _orchestrator(state)
    job = _job()

    await _deliver(gw, job)
    await _deliver(gw, job)

    assert len(woken) == 1
    assert job.consecutive_dupes == 1
    gw.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_crewmate_runs_day_old_repeat_reminds_its_thread_not_the_owner(woken):
    state = _State()
    gw = _orchestrator(state)
    job = _job(last_posted_hash="same", last_posted_at=time.time() - 2 * 86400)

    await _deliver(gw, job, "still red", "same")

    assert len(woken) == 1
    [(_key, prompt)] = woken
    assert "same result" in prompt and "still red" in prompt
    gw.slack.post_blocks.assert_not_awaited()
    assert job.consecutive_dupes == 0


@pytest.mark.asyncio
async def test_a_crewmate_job_pinned_to_a_slack_channel_still_posts_there(woken):
    state = _State()
    gw = _orchestrator(state)

    await _deliver(gw, _job(channel="CPINNED"))

    assert len(woken) == 1
    assert _slack_channels(gw) == ["CPINNED"]
    gw._open_dm_with_retry.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_crewmate_job_retries_a_failed_pinned_slack_post(woken):
    state = _State()
    gw = _orchestrator(state)
    gw.slack.post_blocks = AsyncMock(side_effect=[RuntimeError("Slack unavailable"), "ts2"])
    job = _job(channel="CPINNED")

    await _deliver(gw, job)

    assert job.last_posted_hash == "old"

    await _deliver(gw, job)

    assert _slack_channels(gw) == ["CPINNED", "CPINNED"]
    assert job.last_posted_hash == "new"
    gw._open_dm_with_retry.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_crewmate_job_pinned_to_a_chat_target_still_sends_there(woken):
    state = _State()
    gw = _orchestrator(state)
    gw._deliver_cron_to_channel = AsyncMock(return_value=True)

    await _deliver(gw, _job(channel_type="telegram", target_id="user:1"))

    assert len(woken) == 1
    assert gw._deliver_cron_to_channel.await_args.kwargs["pin"] == ("telegram", "user:1")
    gw.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_crewmate_jobs_refused_chat_target_sends_no_owner_dm(woken):
    """The report already reached the crewmate, so a failed pinned send is not re-sent by DM."""
    state = _State()
    gw = _orchestrator(state)
    job = _job(channel_type="telegram", target_id="user:1")

    await _deliver(gw, job)

    assert len(woken) == 1
    gw._deliver_cron_to_channel.assert_awaited_once()
    gw.slack.post_blocks.assert_not_awaited()
    gw._open_dm_with_retry.assert_not_awaited()
    assert job.last_posted_hash == "old"


@pytest.mark.asyncio
async def test_a_silent_crewmate_job_reports_and_posts_nothing(woken):
    state = _State()
    gw = _orchestrator(state)

    await _deliver(gw, _job(silent=True))

    assert len(woken) == 1
    gw.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cron_that_is_no_crewmates_still_dms_the_owner(woken):
    state = _State()
    gw = _orchestrator(state)
    template = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")

    await _deliver(gw, _job(member_id="", execution_context=template.to_record()))

    assert woken == []
    assert _slack_channels(gw) == ["DOWNER"]
    gw._open_dm_with_retry.assert_awaited_once_with("UOWNER", "pr watch")


@pytest.mark.asyncio
async def test_a_crewmate_run_whose_report_finds_no_thread_still_dms_the_owner(woken, monkeypatch):
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: None)
    state = _State()
    gw = _orchestrator(state)

    await _deliver(gw, _job())

    assert woken == []
    assert _slack_channels(gw) == ["DOWNER"]
