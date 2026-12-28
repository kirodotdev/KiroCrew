"""A removed Bot's held worker reports go with it, and only when no crew still claims its slug.

The gateway's delete drops the reports it holds for the Bot's threads, in memory and in
the kept record. A start drops the kept reports of a thread whose slug no crew on disk
derives (a delete while no gateway held them), and keeps every report when the roster
cannot be read whole. The models of a gateway are ``test_mate_pending_reports_restart``'s.
"""

from __future__ import annotations

import pytest
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _settle,
    _State,
    woken,
)

from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard.handlers import agents as agents_mod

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
