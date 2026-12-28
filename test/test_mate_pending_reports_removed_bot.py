"""A removed Bot's held worker reports go with it, and only when no crew still claims its slug.

The gateway's delete drops the reports it holds for the Bot's threads, in memory and in
the kept record. A start drops the kept reports of a thread whose slug no crew on disk
derives (a delete while no gateway held them), and keeps every report when the roster
cannot be read whole. The models of a gateway are ``test_mate_pending_reports_restart``'s.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _settle,
    _State,
    woken,
)

from kiro_crew import members as members_mod
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_pending_writer
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard.handlers import agents as agents_mod
from kiro_crew.dashboard.handlers import members_thread

_KEPT = {"key": "chat-w9", "title": "worker 9", "reply": "deploy finished", "cut": False}


def _keep(*threads: str) -> None:
    store.save(
        store.record_path(),
        {key: {"chat-w9": {**_KEPT, "turns": 1, "unusable": {}}} for key in threads},
    )


def _config():
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agents = {"alpha": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    return cfg


async def _held_for_a_busy_bot() -> _State:
    busy = _State(running=True)
    _report(busy)
    await _settle()
    assert list(_kept()[THREAD]) == ["chat-w1"]
    return busy


@pytest.mark.asyncio
async def test_deleting_a_bot_drops_the_reports_held_for_its_threads(
    woken, monkeypatch  # noqa: F811
):
    busy = await _held_for_a_busy_bot()
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda slug: False)

    rows = await agents_mod._remove_member_leftovers("alpha", _config(), "", None, "t", state=busy)
    await _settle()

    assert ("removed", "worker report", THREAD) in rows
    assert wakes._pending(busy) == {}
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_slug_another_live_crew_claims_keeps_its_reports(woken):  # noqa: F811
    # The roster (``woken``) still holds a crew deriving the slug alpha.
    busy = await _held_for_a_busy_bot()

    rows = await agents_mod._remove_member_leftovers("alpha", _config(), "", None, "t", state=busy)
    await _settle()

    assert not [row for row in rows if row[1] == "worker report"]
    assert list(wakes._pending(busy)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_batch_out_for_delivery_when_its_thread_is_handed_over_is_not_put_back(
    woken,  # noqa: F811
):
    # The deleted Bot's batch left pending for delivery; the adopt hands the thread
    # over; then that delivery is declined, which returns a batch to pending. The
    # thread is busy, so nothing delivers what is pending before the test reads it.
    gateway = _State(running=True)
    _report(gateway)
    batch = wakes._pending(gateway).pop(THREAD)
    wakes._delivering(gateway)[THREAD] = batch

    assert await wakes.hand_over_thread(gateway, THREAD)
    mate_pending_writer.return_from_delivery(gateway, THREAD, batch)
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)
    assert THREAD not in _kept()


async def _adopt(gateway, monkeypatch) -> bool:
    """The adopt's hand-over of THREAD (``retire_stale_member_slot``), as a create runs it."""
    monkeypatch.setattr("kiro_crew.member_memory_adopt.ownerless_defect", lambda cfg, s: None)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._end_trust_scopes", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", AsyncMock())
    monkeypatch.setattr(members_mod, "member_slot_key", lambda member, store: THREAD)
    gateway.sessions = SimpleNamespace(set_approval_policy=lambda key, policy: None)
    cfg = SimpleNamespace(memory_stores={"kept-1": SimpleNamespace(owner_member_id="alpha")})
    return await members_thread.retire_stale_member_slot(gateway, cfg, "kept-1")


@pytest.mark.asyncio
async def test_an_adopt_before_the_record_is_read_takes_none_of_the_kept_reports(
    woken, monkeypatch  # noqa: F811
):
    # The deleted Bot's report is only in the kept record: this gateway has not read
    # it yet when the adopt hands the thread over.
    _keep(THREAD)
    gateway = _State(running=True)

    assert await _adopt(gateway, monkeypatch)
    await _settle()

    assert not wakes._pending(gateway).get(THREAD)
    assert THREAD not in _kept()


@pytest.mark.asyncio
async def test_a_scheduled_run_reports_to_the_adopting_bot_after_the_handover(
    woken, monkeypatch  # noqa: F811
):
    # The schedule outlives the delete under the same member id, so its next run is
    # the adopting Bot's; what it held at the handover is dropped.
    gateway = _State(running=True)
    wakes._record_report(gateway, THREAD, "cron:job1", "run", "old result", worker="cron:job1")
    await _settle()

    assert await _adopt(gateway, monkeypatch)
    assert not wakes._pending(gateway).get(THREAD)
    wakes._record_report(gateway, THREAD, "cron:job1", "run", "next result", worker="cron:job1")
    await _settle()

    assert list(wakes._pending(gateway)[THREAD]) == ["cron:job1"]


@pytest.mark.asyncio
async def test_a_start_drops_the_kept_reports_of_a_bot_no_crew_claims(woken):  # noqa: F811
    # The roster (``woken``) holds alpha and beta; gamma was deleted with no gateway up.
    _keep(THREAD, "member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert [(key, "deploy finished" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_start_takes_a_removed_bots_kept_reports_off_the_disk(woken):  # noqa: F811
    # Nothing else changes the record, so a Bot made again under the slug before the
    # next start would find them there.
    _keep("member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert woken == []
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_start_keeps_every_kept_report_when_the_roster_is_not_whole(
    woken, monkeypatch  # noqa: F811
):
    monkeypatch.setattr("kiro_crew.member_roster.roster_slugs", lambda: ({}, False))
    _keep("member-gamma")

    await wakes.restore_pending_reports(_State())
    await _settle()

    assert woken == []
    assert list(_kept()) == ["member-gamma"]
