"""What the recovery remembers of a chat goes when the chat, or the wait it is for, does.

A Stop's turn count, the misses in a row and a taken start are the chat's: they sit on its
slot. The session's Stop count a retry is compared with is the wait's: a retry can outlast
a close and a reopen of its chat, and a Stop before the close still holds it back.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_recovery as wr

NAME = "chat-x"


class _Slot(SimpleNamespace):
    """A slot a weak reference can name, as ``_ChatSlot`` is."""


def _slot() -> Any:
    return _Slot(key=NAME, _turns_started=0, messages=[], running=False, _queue=[])


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A recovery over one chat, its session's Stop count, and no loop of its own."""
    stops = [3]
    slot = _slot()
    state = SimpleNamespace(
        _slots={NAME: slot},
        _background_tasks=set(),
        sessions=SimpleNamespace(stop_generation=lambda _key: stops[0]),
    )
    rec = wr._Recovery(state)
    setattr(state, wr._ATTR, rec)
    monkeypatch.setattr(rec, "_ensure_running", lambda: None)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)
    return SimpleNamespace(rec=rec, state=state, slot=slot, stops=stops)


def _named(rec: Any) -> list[str]:
    """The recovery's tables that still hold the chat's name."""
    return [k for k, v in vars(rec).items() if isinstance(v, (dict, set)) and NAME in v]


async def _settled(state: Any) -> None:
    while tasks := list(state._background_tasks):
        await asyncio.gather(*tasks)
        await asyncio.sleep(0)


def test_a_stop_on_an_idle_unbound_chat_leaves_nothing_by_its_name(world) -> None:
    async def main() -> None:
        assert await wr.stop_held(world.state, world.slot) is None
        await _settled(world.state)

    asyncio.run(main())
    assert _named(world.rec) == []
    assert wr.notes(world.slot).stop_turns == 0  # a resume scheduled after it reads this


def test_an_unbound_chats_wait_leaves_nothing_once_it_fired(world, monkeypatch) -> None:
    monkeypatch.setattr(tr, "_continue", AsyncMock(return_value=""))

    async def main() -> None:
        tr._schedule(world.rec, world.slot, 1, True, True)
        world.rec.due[NAME] = picked = (wr.math.inf, tr.REASON, "")
        await world.rec._send_due(NAME, picked)

    asyncio.run(main())
    assert _named(world.rec) == []


@pytest.mark.parametrize("end", ["stopped", "chat closed", "item closed"])
def test_a_workers_wait_leaves_nothing_once_it_ended(world, monkeypatch, end) -> None:
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: None)

    async def main() -> None:
        world.rec.schedule(NAME, "error", "", 0.0)
        assert world.rec.stops_before == {NAME: 3}
        if end == "stopped":
            world.rec.stop_waits(world.slot, False)
            await _settled(world.state)
            return
        if end == "chat closed":
            del world.state._slots[NAME]
        world.rec.due[NAME] = picked = (wr.math.inf, "error", "")
        await world.rec._send_due(NAME, picked)

    asyncio.run(main())
    assert _named(world.rec) == []


def test_a_dead_turn_that_schedules_nothing_leaves_nothing(world, monkeypatch) -> None:
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: None)
    turn = SimpleNamespace(state=world.state, slot=world.slot, session_key="s")
    asyncio.run(world.rec.on_dead_turn(turn, "error", "", None))
    assert _named(world.rec) == []


@pytest.mark.parametrize("wait", ["due", "signed out"])
@pytest.mark.parametrize("stopped", [True, False])
def test_a_retry_over_a_reopened_chat_reads_the_stop_before_the_close(
    world, monkeypatch, wait, stopped
) -> None:
    """The dead turn began at the session's third Stop. A linked channel's Stop moves that
    count alone; the chat is then closed and opened again before its retry is due."""
    rec = world.rec
    item = SimpleNamespace(summary="", status="progress")
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: ("c", "i", item))
    monkeypatch.setattr(wr, "_conductor_live", lambda *_a: True)
    monkeypatch.setattr(rec, "_trace", AsyncMock(return_value=True))
    rec.noticed_sign_out = True  # its bell is another test's
    turn = SimpleNamespace(
        state=world.state, slot=world.slot, session_key="s", _session_stop_gen_at_entry=3
    )

    async def main() -> bool:
        await rec.on_dead_turn(turn, "error" if wait == "due" else "signed_out", "", None)
        world.stops[0] += stopped
        reopened = world.state._slots[NAME] = _slot()
        told = AsyncMock()
        monkeypatch.setattr(rec, "_resume", told)
        if wait == "signed out":
            rec._send_signed_out(NAME).close()  # picked into ``due`` as the poll does
            rec.signed_out.discard(NAME)
        claimed = rec._claim(NAME, rec.due[NAME], reopened)
        await _settled(world.state)
        assert told.await_count == int(stopped)
        return claimed

    assert asyncio.run(main()) is not stopped
    assert _named(rec) == []


def test_a_new_chat_under_the_name_does_not_read_the_old_ones_stop(world) -> None:
    async def main() -> bool:
        await wr.stop_held(world.state, world.slot)
        await _settled(world.state)
        new = world.state._slots[NAME] = _slot()
        world.rec.schedule(NAME, "restart", "", 0.0)
        return world.rec._claim(NAME, world.rec.due[NAME], new)

    assert asyncio.run(main()) is True


def test_a_failed_start_and_its_misses_go_with_the_chat(world, monkeypatch) -> None:
    monkeypatch.setattr(world.rec, "on_dead_turn", AsyncMock())
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: ("c", "i", None))
    turn = SimpleNamespace(
        state=world.state, slot=world.slot, died_notice="chat_stopped_error", worker_bound=True
    )

    async def main() -> None:
        assert wr.retries_start(turn, "") is True
        await world.rec._missed(NAME, "error", "")
        world.rec.due.clear()  # the retry's end is another test's
        world.rec.stops_before.clear()
        await _settled(world.state)

    asyncio.run(main())
    assert _named(world.rec) == []
    kept = wr.notes(world.slot)
    assert kept.start_taken and kept.trace_misses == 1


@pytest.fixture
def rung(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The chats whose dead-turn bell went out."""
    from kiro_crew.dashboard import chat_runner

    names: list[str] = []
    monkeypatch.setattr(
        chat_runner, "_ring_turn_died", lambda turn, _note: names.append(turn.slot.key)
    )
    return names


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("how", ["item gone", "start not filed", "resume off"])
def test_a_dead_turn_rings_only_for_a_chat_that_is_open(
    world, monkeypatch, rung, how, closed
) -> None:
    """The bell's link opens the chat. A chat closed while its turn ended has none to
    open, so nothing rings; its item hears of the death either way."""
    from kiro_crew.dashboard import setup_failure_report as sfr

    item = SimpleNamespace(summary="", status="progress", last_report_at=0.0)
    found = ("c", "i", item) if how == "resume off" else None
    told = AsyncMock()
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: found)
    monkeypatch.setattr(wr, "_conductor_live", lambda *_a: True)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    monkeypatch.setattr(sfr, "record_setup_failure", AsyncMock(return_value=""))
    monkeypatch.setattr(world.rec, "_give_up", told)
    turn = SimpleNamespace(state=world.state, slot=world.slot, session_key="s")
    if closed:
        world.state._slots.clear()
    reason = "start_failed" if how == "start not filed" else "error"
    asyncio.run(world.rec.on_dead_turn(turn, reason, "", "chat_stopped_error"))
    assert rung == ([] if closed else [NAME])
    assert told.await_count == (how == "resume off")


def test_a_closed_chats_sign_out_leaves_the_bell_to_the_next_worker(world, rung) -> None:
    """One bell for the whole sign-out: a first worker whose chat is closed rings
    nothing, so the first one with an open chat rings, and only that one."""
    rec, other = world.rec, _slot()
    other.key = "chat-y"
    world.state._slots = {"chat-y": other}
    for slot in (world.slot, other, other):
        rec.park_signed_out(
            SimpleNamespace(state=world.state, slot=slot), "chat_stopped_signed_out"
        )
    assert rung == ["chat-y"] and rec.noticed_sign_out
