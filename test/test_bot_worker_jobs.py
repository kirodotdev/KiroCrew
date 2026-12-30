# SPDX-License-Identifier: Apache-2.0
# flake8: noqa: F811 - the fixtures these tests import are their parameters too
"""A Bot's worker has background jobs only while its Bot and its own chat are in Trust.

The session's start reads both. A chat that leaves Trust while its session has jobs is
reloaded without them (``dashboard/bot_worker_jobs.py``), whoever changed its mode, since a
card in the turn a job's end starts is declined unasked there.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_crewmate_worker_approval import _set_mode, home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import bot_worker_jobs, chat_trust_restart, crewmate_worker_reload
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.mate_worker import MATE_WORKER_AGENT

_RUNTIME = SimpleNamespace(
    _agent_capabilities={"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}},
    _harness=SimpleNamespace(jobs_floor_met=True),
)


def _mode(slot) -> str:
    return "trust" if slot._trust else "trust_reads" if slot._trust_reads else "normal"


async def _pick(state, slot, mode: str) -> None:
    """The owner's own pick in the chat (``POST /api/chat/mode``'s mutation)."""
    response = await apply_approval_mode(
        state,
        mode=mode,
        slot=slot,
        slot_key=slot.key,
        request_app="",
        cron_creator="",
        audit_caller=lambda label: label,
        owner_set=True,
    )
    assert response.status == 200


async def _started(home, mode: str):
    """A new worker of a Bot on *mode*."""
    state, caller, _execution, tmp_path = home
    await asyncio.to_thread(_set_mode, tmp_path, mode)
    slot = state.get_slot((await asyncio.to_thread(_create, state, caller))["target"])
    assert _mode(slot) == mode
    return state, slot, tmp_path


@pytest.fixture
def reloads(monkeypatch):
    """``(slot key, notice)`` of each reload asked for."""
    asked: list[tuple[str, str]] = []

    async def _reload(_state, slot, *, notice):
        asked.append((slot.key, notice))
        return crewmate_worker_reload.RELOADED

    monkeypatch.setattr(crewmate_worker_reload, "reload_if_idle", _reload)
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(bt, "_STARTED_WITH_JOBS", type(bt._STARTED_WITH_JOBS)())
    return asked


async def _start(slot) -> bool:
    """The jobs answer of *slot*'s session start, which records it."""
    return await jobs.kas_jobs_on(_RUNTIME, effective_session_key(slot), MATE_WORKER_AGENT)


async def _settled() -> None:
    """The loop ran what a mode change left on it: the callback, then its task."""
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_worker_a_person_puts_on_normal_is_reloaded_without_jobs(home, reloads):
    state, slot, _tmp_path = await _started(home, "trust")
    other = state.get_slot((await asyncio.to_thread(_create, state, home[1]))["target"])
    chat_trust_restart.start_prompt_writer(state)  # as the gateway's boot does
    assert await _start(slot) is True and await _start(other) is True

    await _pick(state, slot, "normal")
    await _settled()
    # Its Bot stays in Trust, and so does the Bot's other worker.
    assert reloads == [(slot.key, bot_worker_jobs.NOTICE)]
    assert await _start(slot) is False
    assert await _start(other) is True
    # A chat whose session has no jobs is left alone by the next change.
    await _pick(state, slot, "trust")
    await _pick(state, slot, "normal")
    await _settled()
    assert len(reloads) == 1


@pytest.mark.parametrize("mode", ["trust_reads", "normal"])
@pytest.mark.asyncio
async def test_a_bot_that_leaves_trust_reloads_its_open_worker_without_jobs(home, reloads, mode):
    from kiro_crew.dashboard.crewmate_approval import apply_to_live_sessions

    state, slot, tmp_path = await _started(home, "trust")
    chat_trust_restart.start_prompt_writer(state)
    assert await _start(slot) is True

    await asyncio.to_thread(_set_mode, tmp_path, mode)
    await apply_to_live_sessions(state, "pixel", mode)
    await _settled()
    assert _mode(slot) == mode
    assert reloads == [(slot.key, bot_worker_jobs.NOTICE)]
    assert await _start(slot) is False


@pytest.mark.asyncio
async def test_a_bots_mode_written_in_the_file_counts_from_the_next_start(home, reloads):
    """An open chat keeps its own mode then, so its cards are answered as before."""
    state, slot, tmp_path = await _started(home, "trust")
    chat_trust_restart.start_prompt_writer(state)
    assert await _start(slot) is True

    await asyncio.to_thread(_set_mode, tmp_path, "normal")
    await _settled()
    assert _mode(slot) == "trust"
    assert reloads == []
    assert await _start(slot) is False


@pytest.mark.asyncio
async def test_a_channel_session_of_bot_messaging_gets_no_jobs(home, reloads):
    """It is a worker of a Bot in Trust, on Normal from its creation."""
    from kiro_crew.channel_host.bot_messaging import settle_channel_seat

    state, slot, _tmp_path = await _started(home, "trust")
    chat_trust_restart.start_prompt_writer(state)
    await settle_channel_seat(state, slot.key, fresh=True)
    await _settled()
    assert _mode(slot) == "normal"
    assert await _start(slot) is False
    assert reloads == []


@pytest.mark.parametrize("mode", ["trust_reads", "normal"])
@pytest.mark.asyncio
async def test_a_worker_a_person_puts_on_trust_gets_none_while_its_bot_is_not(home, reloads, mode):
    state, slot, _tmp_path = await _started(home, mode)
    chat_trust_restart.start_prompt_writer(state)
    await _pick(state, slot, "trust")
    assert _mode(slot) == "trust"
    assert await _start(slot) is False


@pytest.mark.asyncio
async def test_a_chat_that_leaves_trust_during_its_start_gets_no_jobs(home, reloads, monkeypatch):
    """The change lands after the start read the chat and before it has a record."""
    state, slot, _tmp_path = await _started(home, "trust")
    chat_trust_restart.start_prompt_writer(state)

    def _leaves(_key: str) -> bool:
        slot._trust = False
        return True

    monkeypatch.setattr(jobs, "auto_background_on", _leaves)
    assert await _start(slot) is False
    assert bt.session_jobs_record(effective_session_key(slot)) is False


@pytest.mark.asyncio
async def test_trust_given_back_in_the_same_step_reloads_nothing(home, reloads):
    state, slot, _tmp_path = await _started(home, "trust")
    chat_trust_restart.start_prompt_writer(state)
    assert await _start(slot) is True
    slot._trust = False
    slot._trust = True
    await _settled()
    assert reloads == []


@pytest.mark.asyncio
async def test_a_session_no_open_chat_runs_on_is_not_in_trust(home):
    state, slot, _tmp_path = await _started(home, "trust")
    key = effective_session_key(slot)
    assert bot_worker_jobs.chat_in_trust(key) is False
    chat_trust_restart.start_prompt_writer(state)
    assert bot_worker_jobs.chat_in_trust(key) is True
    assert bot_worker_jobs.chat_in_trust("dashboard:chat-gone") is False


@pytest.mark.parametrize("key", ["cron:nightly", "subagent:run-1"])
@pytest.mark.asyncio
async def test_a_bots_cron_run_and_sub_agent_keep_their_jobs(reloads, monkeypatch, key):
    """They run on the worker's agent with no chat of their own, and read their own jobs."""
    from kiro_crew.agent_sdk import background_settle

    monkeypatch.setattr(bt.STORE, "watched", lambda: True)
    background_settle.admit(key)
    try:
        assert await jobs.kas_jobs_on(_RUNTIME, key, MATE_WORKER_AGENT) is True
    finally:
        background_settle.release(key)
    assert bt.session_jobs_record(key)
