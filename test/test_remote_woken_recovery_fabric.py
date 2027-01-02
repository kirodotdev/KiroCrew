"""With the runtime fabric on, what goes on by itself ends with the remote credential that woke
its Bot too (``dashboard.remote_woken``): the retries of a worker or a chat, and the batch items
that a restart starts again. What the Bot may start, it may start as a batch."""

from __future__ import annotations

import asyncio
import math
from typing import Any

import pytest
import test_batch_restart_resume as start_pass
import test_remote_ended
import test_remote_woken as woken
import work_ledger_helpers
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import card_send, remote_ended, remote_woken, transient_resume
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

BOT, GRANT = woken.BOT, woken.GRANT
_isolated_home, _store = work_ledger_helpers._isolated_home, woken._store
_not_stopping = start_pass._not_stopping


@pytest.mark.asyncio
async def test_a_retry_waits_until_the_credential_of_its_bot_is_known_to_work(monkeypatch) -> None:
    woken._mark(monkeypatch)
    state = woken._gateway()
    watch = remote_woken._watch(state)  # as the gateway's start makes it
    rec = wr.recovery(state)
    sent: list[str] = []

    async def resumed(name: str, *_why: Any) -> None:
        sent.append(name)

    monkeypatch.setattr(rec, "_resume", resumed)

    async def due(name: str) -> None:
        rec.due[name] = picked = (math.inf, "restart", "why")
        await rec._send_due(name, picked)

    for name in ("w1", BOT, "other"):
        await due(name)
    assert sent == ["other"]
    # Both wait for their next look, with the reason they had.
    assert {name: entry[1:] for name, entry in rec.due.items()} == {
        name: ("restart", "why") for name in ("w1", BOT)
    }
    assert all(entry[0] < math.inf for entry in rec.due.values())

    watch.standing.add(GRANT)
    await due("w1")
    assert sent == ["other", "w1"] and set(rec.due) == {BOT}


@pytest.mark.asyncio
async def test_an_end_drops_the_retries_of_the_bot_and_its_workers(monkeypatch) -> None:
    bot, worker, parked, other = (_ChatSlot(key) for key in (BOT, "w1", "w2", "other"))
    state = test_remote_ended._state_of(bot, worker, parked, other)
    state.push_slots_update = lambda: None
    rec = wr.recovery(state)
    monkeypatch.setattr(rec, "_ensure_running", lambda: None)
    saved: list[str] = []

    async def save(_state: Any, slot: Any) -> bool:
        saved.append(slot.key)
        return True

    monkeypatch.setattr(wr, "save_now", save)
    for slot in (bot, other):  # each answers a person, and waits after a fault
        transient_resume._row(slot, False, False, 1, True, {})
        transient_resume._schedule(rec, slot, 1, False, True)
    rec.schedule("w1", "error", "", 60.0)
    rec.signed_out.add("w2")

    remote_ended.drop_rest(state, [BOT], [BOT, "w1", "w2"], [])
    assert set(rec.due) == {"other"} and not rec.signed_out
    await finished(asyncio.gather(*state._background_tasks), "the ends are saved")
    assert set(rec.chat_waits) == {"other"}
    # Saved as ended: the next start schedules none of them from the chat's rows.
    assert set(saved) == {BOT} and transient_resume._pending_row(bot.messages) is None
    assert transient_resume._pending_row(other.messages) is not None


def test_an_end_where_nothing_ever_failed_starts_no_recovery() -> None:
    """Asked outside a loop, as a turn's end may be: there is nothing to save."""
    state = test_remote_ended._state_of(_ChatSlot(BOT), _ChatSlot("w1"))
    assert remote_ended.drop_rest(state, [BOT], [BOT, "w1"], []) == []
    assert getattr(state, wr._ATTR, None) is None


def test_a_restart_starts_the_items_of_such_a_bot_once_that_is_known(monkeypatch) -> None:
    gateway, writes = start_pass._Gateway(monkeypatch), start_pass._Writes()
    (item,) = start_pass._items(1)
    start_pass._stored_batch([item])
    looks: list[int] = []

    def in_doubt(_state: Any, name: str) -> bool:
        assert name == start_pass.CONDUCTOR
        looks.append(len(gateway.created))
        return len(looks) < 3

    monkeypatch.setattr(wr, "credential_in_doubt", in_doubt)
    monkeypatch.setattr(wr, "DOUBT_SECS", 0.0)
    live = start_pass._live(start_pass.CONDUCTOR)
    assert start_pass._start_pass(monkeypatch, live, writes) == 1
    assert looks == [0, 0, 0] and len(gateway.created) == 1


@pytest.mark.parametrize("path", ["/api/work-ledger/dispatch", "/api/work-ledger/grant-mcp"])
def test_such_a_bot_opens_its_own_workers_as_a_batch_too(monkeypatch, path) -> None:
    monkeypatch.setattr(card_send, "_audit", lambda *_a: None)
    woken._mark(monkeypatch)
    app = web.Application()
    app["state"] = woken._gateway()
    request, bot = make_mocked_request("POST", path, app=app), f"dashboard:{BOT}"
    assert remote_woken.limited(app["state"], bot)
    assert card_send.card_turn_queue_refusal(request, bot, "dispatch") is None
    with card_send.card_turn(bot):
        refusal = card_send.card_turn_queue_refusal(request, bot, "dispatch")
    assert refusal is not None and refusal.status == 403
