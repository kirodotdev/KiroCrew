"""A wake someone asks for after a usage limit's reset sends the report batch the limit held.

An app's wake, the owner's program's wake and a Resume each ask for the Bot's flush, as a
turn end or a report in its chat does, so the held batch goes first and the wake after it. A
wake refused because the refs held through the hold fill its caller's queue asks too.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_app_bot_access import APP, SLUG, _flushed, wake_world  # noqa: F401
from test_crew_api_owner_bot_wake import _key, world  # noqa: F401
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_worker_report_usage_limit import (  # noqa: F401
    _limit_row,
    _settle_all,
    _Slot,
    _State,
    dispatched,
)

from kiro_crew import members as members_mod
from kiro_crew.dashboard import app_bot_wake, limit_continue
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard.handlers import crew_pause

NOW = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
RESET = NOW + timedelta(seconds=600)


def _hold(monkeypatch, slot) -> SimpleNamespace:
    """*slot*'s thread ends on a limit that resets at :data:`RESET`; the clock is at
    :data:`NOW` until the caller moves it."""
    clock = SimpleNamespace(time=NOW.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    slot.messages.append({**_limit_row(RESET.isoformat()), "ts": NOW.isoformat()})
    return clock


def _past_reset(clock: SimpleNamespace) -> None:
    clock.time = (RESET + timedelta(seconds=60)).timestamp


@pytest.mark.asyncio
async def test_an_app_wake_after_the_reset_sends_the_held_report_then_the_wake(
    wake_world, monkeypatch  # noqa: F811
):
    state, slot, sent, _clock = wake_world
    slot.messages, slot.display_title = [{"role": "user", "content": "Go."}], "atlas"
    slot.mcp_report_payload = lambda: None
    clock = _hold(monkeypatch, slot)
    wakes._record_report(state, slot.key, "worker-1", "Worker", "WORKER-RESULT-1.")
    await _flushed(state, slot, "the flush the hold stops")
    assert sent == []

    _past_reset(clock)
    await app_bot_wake.request_wake(state, APP, SLUG, "mail-1")
    await _flushed(state, slot, "the app wake's flush")
    assert len(sent) == 1 and "WORKER-RESULT-1." in sent[0]["prompt"]
    slot.messages.append({"role": "assistant", "content": "Noted."})
    wakes.note_turn_end(state, slot, "Noted.")
    await _flushed(state, slot, "the flush after the report's turn")
    assert [d["actor"] for d in sent] == ["gateway", "app"]
    assert "#mail-1" in sent[1]["prompt"]


@pytest.mark.asyncio
async def test_the_owners_wake_after_the_reset_sends_the_held_report_then_the_wake(
    world, monkeypatch  # noqa: F811
) -> None:
    await world.open()
    clock = _hold(monkeypatch, world.slot)
    wakes._record_report(world.state, _key(), "worker-1", "Worker", "WORKER-RESULT-1.")
    await world.held_back()
    assert world.turns == []

    _past_reset(clock)
    assert (await world.wake())[1]["status"] == "queued"
    await world.started()
    assert "WORKER-RESULT-1." in world.turns[0]["prompt"] and world.waiting == ["a"]
    wakes.note_turn_end(world.state, world.slot, "read it")
    world.end()
    await world.started(2)
    assert "#a." in world.turns[1]["prompt"]


@pytest.mark.asyncio
async def test_a_resume_after_the_reset_sends_the_held_report(
    monkeypatch, dispatched  # noqa: F811
):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    clock = _hold(monkeypatch, mate)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert dispatched == []

    _past_reset(clock)
    crew_pause._flush_bot_wakes(state, mate.key)
    await _settle_all(state)
    assert len(dispatched) == 1 and "WORKER-RESULT-1." in dispatched[0]


@pytest.mark.asyncio
async def test_an_app_wake_refused_as_queue_full_after_the_reset_still_sends_the_held_report(
    wake_world, monkeypatch  # noqa: F811
):
    """Refs that filled the app's queue during the hold leave it full at the reset: the refused
    new ref still asks, so the held report goes, then the refs."""
    state, slot, sent, _clock = wake_world
    slot.messages, slot.display_title = [{"role": "user", "content": "Go."}], "atlas"
    slot.mcp_report_payload = lambda: None
    clock = _hold(monkeypatch, slot)
    wakes._record_report(state, slot.key, "worker-1", "Worker", "WORKER-RESULT-1.")
    await _flushed(state, slot, "the flush the hold stops")
    for n in range(app_bot_wake.MAX_PENDING_REFS):
        await app_bot_wake.request_wake(state, APP, SLUG, f"mail-{n}")
        await _flushed(state, slot, "a flush in the hold")
    assert sent == []

    _past_reset(clock)
    refused = await app_bot_wake.request_wake(state, APP, SLUG, "mail-new")
    await _flushed(state, slot, "the refused wake's flush")
    assert refused == app_bot_wake.QUEUE_FULL
    assert len(sent) == 1 and "WORKER-RESULT-1." in sent[0]["prompt"]
    slot.messages.append({"role": "assistant", "content": "Noted."})
    wakes.note_turn_end(state, slot, "Noted.")
    await _flushed(state, slot, "the flush after the report's turn")
    assert [d["actor"] for d in sent] == ["gateway", "app"] and "#mail-9" in sent[1]["prompt"]


@pytest.mark.asyncio
async def test_the_owners_wake_refused_as_queue_full_after_the_reset_still_sends_the_held_report(
    world, monkeypatch  # noqa: F811
) -> None:
    await world.open()
    clock = _hold(monkeypatch, world.slot)
    wakes._record_report(world.state, _key(), "worker-1", "Worker", "WORKER-RESULT-1.")
    await world.held_back()
    for n in range(app_bot_wake.MAX_PENDING_REFS):
        assert (await world.wake(f"r{n}"))[0] == 202
        await world.held_back()
    assert world.turns == []

    _past_reset(clock)
    status, body, _ = await world.wake("one-more")
    assert (status, body["error"]["code"]) == (429, "wake_queue_full")
    await world.started()
    assert "WORKER-RESULT-1." in world.turns[0]["prompt"]
