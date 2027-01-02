"""An accepted worker's chat closes by itself, once its last turn has ended.

``worker_closes_fabric`` owns the closes ``accept_eval settle=true`` hands over. The board,
the slots and ``close_target`` are the real ones here, and where the transcript is read the
turn is the real ``_run_chat`` over a fake client.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from dashboard_chat_helpers import run_chat_client, run_chat_state, wire_run_chat_sessions
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _peer_target,
    _slot,
)

from kiro_crew import session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.dashboard import board_notes_fabric as notes
from kiro_crew.dashboard import chat_handlers, run_clock
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import worker_closes_fabric as closes
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.ledger_writes_fabric import report_identity
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked

BAR = {"kind": "human_approval"}
DONE: dict[str, Any] = {"status": "done", "summary": "built", "artifacts": {"report": "r.md"}}
#: Stamps on either side of every moment a test runs at.
LONG_AGO, FAR_OFF = "2000-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"


def _folded(slot: Any) -> str:
    """*slot*'s session key as a board names it: a bind's own fold."""
    return session_ledger.ledger_key(_key(slot))


class _Crew:
    """One gateway: a conductor's chat, its board, and workers whose items it accepted."""

    def __init__(self, state: Any) -> None:
        self.state = state
        self.lead = _slot(state, "chat-1")
        self.key = _folded(self.lead)
        wl.ensure_conductor(self.key, goal="fleet")
        #: The rows of the last hand-over: the chats that stay open.
        self.stay: list[dict[str, str]] = []

    def reported(self, slot: Any) -> str:
        """An open item of the board whose worker, *slot*, reported done."""
        made = wl.apply_conductor_action(self.key, "create", title="t", acceptance=BAR)["item"]
        bind = {"item_id": made.item_id, "worker_session_key": _folded(slot)}
        wl.apply_conductor_action(self.key, "bind", **bind)
        wl.apply_worker_report(self.key, made.item_id, **DONE)
        return made.item_id

    def accepted(self, name: str) -> tuple[Any, Any]:
        """A worker's chat, and the item of it the board holds ``accepted``."""
        slot = _peer_target(self.state, name, self.lead)
        item_id = self.reported(slot)
        wl.apply_conductor_action(self.key, "verdict", item_id=item_id, verdict="pass")
        closed = wl.apply_conductor_action(self.key, "close", item_id=item_id, state="accepted")
        return slot, closed["item"]

    async def hand_over(self, *items: Any) -> int:
        async with routes._board_lock(self.key):
            begun, self.stay = await closes.hand_over(self.state, self.key, items)
        return begun

    def is_open(self, slot: Any) -> bool:
        return self.state._slots.get(slot.key) is slot

    async def gone(self, *slots: Any) -> None:
        """Wait for *slots*' chats to close, and for the closes to be settled."""
        await async_wait_until(lambda: not any(self.is_open(slot) for slot in slots))
        await self.settled()

    async def settled(self) -> None:
        """Wait until nothing is owed a close any more, and the board's file is gone."""
        owed = closes._closes(self.state).owed
        await async_wait_until(lambda: not owed and not self.file().exists())

    def file(self) -> Any:
        return wl.conductor_dir(self.key) / notes.CLOSES

    async def stops(self) -> None:
        """The gateway ends, and the closes it still owes end with it."""
        owed = closes._closes(self.state).owed
        tasks = [task for board in owed.values() for task in board.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        routes._BOARD_LOCKS._locks.clear()

    async def record(self, body: dict[str, Any]) -> dict[str, Any]:
        """*body* through the record route, as the conductor."""
        app = web.Application()
        app["state"] = self.state
        path, headers = "/api/work-ledger/record", {"X-Session-Key": _key(self.lead)}
        req = make_mocked_request("POST", path, app=app, headers=headers)
        req["internal_auth"] = True
        req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
        resp = await routes.api_work_ledger_record(req)
        assert resp.status == 200, resp.text
        return json.loads(resp.text or "")

    async def settle(self, *item_ids: str) -> dict[str, Any]:
        """``accept_eval settle=true close_workers=true`` on *item_ids*, each a pass."""
        rows = []
        for item_id in item_ids:
            item = wl.read_work_item(self.key, item_id)
            assert item is not None
            judged = report_identity(item.to_dict())
            row = {"item_id": item_id, "verdict": "pass", "acceptance": item.acceptance}
            rows.append({**row, "judged_report": judged})
        return await self.record({"action": "settle", "items": rows, "close_workers": True})


@pytest.fixture
def ended(monkeypatch) -> list[tuple[str, str, str]]:
    """The audit rows of the closes: the item, the outcome, and why its chat stays open."""
    rows: list[tuple[str, str, str]] = []
    audit = routes._audit

    def _audit(key: str, op: str, outcome: str, *, resources: str = "", error: str = "") -> None:
        if op == "work_ledger_record.close_worker":
            rows.append((resources, outcome, error))
        audit(key, op, outcome, resources=resources, error=error)

    monkeypatch.setattr(routes, "_audit", _audit)
    return rows


@pytest.fixture
def crew(tmp_path, monkeypatch, runtime_fabric_on) -> _Crew:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    routes._BOARD_LOCKS._locks.clear()

    async def _recognized(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    monkeypatch.setattr(fabric, "on_work_recorded_together", lambda unit, rows: True)
    return _Crew(run_chat_state(tmp_path, monkeypatch))


def _works(slot: Any, until: asyncio.Event) -> asyncio.Task[Any]:
    """A turn of *slot* that ends by itself once *until* is set."""
    slot.task = asyncio.ensure_future(until.wait())
    return slot.task


async def _talks(crew: _Crew, slot: Any, until: asyncio.Event) -> asyncio.Task[Any]:
    """A real turn of *slot* that has reported and says its last words once *until* is set."""
    from kiro_crew.dashboard.chat import _run_chat

    begun = asyncio.Event()

    async def _stream(_message: Any) -> Any:
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="I have reported. ")
        begun.set()
        await until.wait()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Those were my last words.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    wire_run_chat_sessions(crew.state, run_chat_client(_stream))
    slot.append("user", "do it", "msg msg-u")
    slot.task = asyncio.ensure_future(_run_chat(crew.state, slot, "do it"))
    await await_until(begun, what="the turn's first words")
    return slot.task


def _lines(slot: Any, role: str) -> list[str]:
    return [str(row.get("content")) for row in slot.messages if row.get("role") == role]


# -- the last turn --


@pytest.mark.asyncio
async def test_a_chat_closes_once_its_last_turn_has_ended(crew, ended, monkeypatch):
    """It waits alone: a chat whose turn is over closes at once beside it. No close is tried
    before, as each try takes one of the few places of the closes."""
    talking, item = crew.accepted("chat-2")
    quiet, other = crew.accepted("chat-3")
    tried: list[str] = []
    close = sc.close_target

    async def _close(state: Any, *, target: str, **kw: Any) -> Any:
        tried.append(target)
        return await close(state, target=target, **kw)

    monkeypatch.setattr(sc, "close_target", _close)
    say = asyncio.Event()
    turn = await _talks(crew, talking, say)
    assert await crew.hand_over(item, other) == 2
    await async_wait_until(lambda: not crew.is_open(quiet))
    assert crew.is_open(talking) and not turn.done()
    say.set()
    await crew.gone(talking)
    assert not turn.cancelled()
    assert "".join(_lines(talking, "assistant")).endswith("Those were my last words.")
    assert _lines(talking, "error") == []
    assert ended == [(other.item_id, "ok", ""), (item.item_id, "ok", "")]
    assert tried == [_folded(quiet), _folded(talking)]


@pytest.mark.asyncio
async def test_a_turn_that_never_ends_is_cut_at_the_limit(crew, monkeypatch):
    """Only then does the chat say it was closed over its turn."""
    monkeypatch.setattr(closes, "LAST_TURN_SECS", 0.05)  # flake-ok: it runs out on any machine
    hangs, item = crew.accepted("chat-2")
    turn = await _talks(crew, hangs, asyncio.Event())
    assert await crew.hand_over(item) == 1
    await crew.gone(hangs)
    await async_wait_until(turn.done)
    (said,) = _lines(hangs, "error")
    assert said.startswith("This turn was interrupted when its chat was closed.")


@pytest.mark.asyncio
async def test_a_turn_being_admitted_is_waited_for(crew, monkeypatch):
    """A message on its way in holds the slot before there is a turn to wait for."""
    monkeypatch.setattr(closes, "_ADMISSION_PAUSE_SECS", 0.0)
    slot, item = crew.accepted("chat-2")
    quiet, other = crew.accepted("chat-3")
    slot._turn_admission_reserved = True
    say = asyncio.Event()
    assert await crew.hand_over(item, other) == 2
    await async_wait_until(lambda: not crew.is_open(quiet))
    assert crew.is_open(slot)
    turn = _works(slot, say)
    slot._turn_admission_reserved = False
    say.set()
    await crew.gone(slot)
    assert not turn.cancelled()


def _while_closing(monkeypatch, slot: Any, happens: Any) -> asyncio.Event:
    """Run *happens* once, in the middle of a close of *slot*; the event tells it has run.

    ``close_slot`` waits for other work before the slot goes, and anything can come then.
    """
    came = asyncio.Event()
    retire = chat_handlers._retire_slot_nudge_loop

    async def _retire(name: str) -> Any:
        if name == slot.key and not came.is_set():
            happens(slot)
            came.set()
        return await retire(name)

    monkeypatch.setattr(chat_handlers, "_retire_slot_nudge_loop", _retire)
    return came


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The clock turns are measured on, which moves only when a test moves it."""
    manual = ManualClock()
    manual.install(monkeypatch, run_clock)
    return manual


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [0.0, closes.LAST_TURN_SECS + 1])
async def test_a_turn_that_begins_while_the_chat_closes_is_not_cut(crew, clock, monkeypatch, after):
    """However long ago the chat was handed over."""
    slot, item = crew.accepted("chat-2")
    say = asyncio.Event()

    def _begins(slot: Any) -> None:
        clock.advance(after)
        _works(slot, say)

    came = _while_closing(monkeypatch, slot, _begins)
    assert await crew.hand_over(item) == 1
    await await_until(came, what="the turn that begins during the close")
    # The first close is over once its fence is off again; the second waits for the turn.
    await async_wait_until(lambda: not slot.is_closing)
    assert crew.is_open(slot)
    turn = slot.task
    say.set()
    await crew.gone(slot)
    assert not turn.cancelled()


@pytest.fixture
def looks(monkeypatch) -> list[tuple[str, float]]:
    """Each look at a turn: the chat, and the seconds its turn was given."""
    seen: list[tuple[str, float]] = []
    left = closes._turn_left

    def _turn_left(slot: Any, since: float) -> float:
        seen.append((slot.key, left(slot, since)))
        return seen[-1][1]

    monkeypatch.setattr(closes, "_turn_left", _turn_left)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("old, cut", [(2.0, False), (closes.LAST_TURN_SECS, True)])
async def test_a_turn_that_follows_another_has_the_whole_time_for_itself(
    crew, clock, looks, old, cut
):
    """A worker woken once more near the limit is not one that hangs; one that then hangs
    is cut as well, at its own limit."""
    slot, item = crew.accepted("chat-2")
    go, say = asyncio.Event(), asyncio.Event()

    async def _first() -> None:
        await go.wait()
        clock.advance(closes.LAST_TURN_SECS - 1)
        _works(slot, say)  # as the queue does: the next turn begins in the one that ends
        clock.advance(old)

    slot.task = asyncio.ensure_future(_first())
    assert await crew.hand_over(item) == 1
    await async_wait_until(lambda: looks == [(slot.key, closes.LAST_TURN_SECS)])
    go.set()
    await async_wait_until(lambda: len(looks) > 1)
    turn = slot.task
    assert looks[1] == (slot.key, closes.LAST_TURN_SECS - old)
    if not cut:
        say.set()
    await crew.gone(slot)
    await async_wait_until(turn.done)
    assert turn.cancelled() is cut


@pytest.mark.parametrize(
    "running, began, now, left",
    [
        (False, None, 5.0, 0.0),
        ("admission", None, 5000.0, closes.LAST_TURN_SECS),
        (True, 20.0, 130.0, closes.LAST_TURN_SECS - 30),  # since the hand-over, at 100
        (True, 120.0, 130.0, closes.LAST_TURN_SECS - 10),  # since its own start
        (True, 20.0, 100.0 + closes.LAST_TURN_SECS, 0.0),
        (True, 120.0, 5000.0, 0.0),
    ],
)
def test_how_long_a_turn_may_go_on(monkeypatch, running, began, now, left):
    monkeypatch.setattr(run_clock, "now", lambda: now)
    turn = {"turn_running": running is True, "_task_started_at": began}
    slot = SimpleNamespace(running=bool(running), **turn)
    assert closes._turn_left(slot, 100.0) == left


@pytest.mark.asyncio
async def test_the_last_look_lets_a_turn_go_on_until_its_time_is_up(crew, clock):
    slot, item = crew.accepted("chat-2")
    turn = _works(slot, asyncio.Event())
    before = closes._CLOSING.get()
    closes._CLOSING.set((item.closed_at, run_clock.now()))
    try:
        clock.advance(closes.LAST_TURN_SECS - 1)
        with pytest.raises(chat_handlers.SlotCloseError) as refused:
            closes.last_look(slot)
        assert refused.value.code == closes._TURN_RUNNING
        clock.advance(1.0)
        closes.last_look(slot)
    finally:
        closes._CLOSING.set(before)
        turn.cancel()


@pytest.mark.asyncio
async def test_a_close_the_conductor_asks_for_still_ends_a_running_turn(crew):
    """``session_close`` is not a settle's close: it cuts the turn, as with the fabric off."""
    slot, _item = crew.accepted("chat-2")
    turn = _works(slot, asyncio.Event())
    await sc.close_target(crew.state, caller_session_key=_key(crew.lead), target=slot.key)
    assert not crew.is_open(slot)
    await async_wait_until(turn.done)
    assert turn.cancelled()


@pytest.mark.asyncio
async def test_with_the_fabric_off_a_close_asks_nothing_more(
    tmp_path, monkeypatch, runtime_fabric_off
):
    """Main's close: the seam in ``close_target`` is not taken."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    asked: list[Any] = []
    monkeypatch.setattr(closes, "last_look", asked.append)
    state = run_chat_state(tmp_path, monkeypatch)
    lead = _slot(state, "chat-1")
    slot = _peer_target(state, "chat-2", lead)
    await sc.close_target(state, caller_session_key=_key(lead), target=slot.key)
    assert slot.key not in state._slots and asked == []


# -- a person in the chat --


def _message_waits(slot: Any) -> None:
    slot._queue.append({"id": "q1", "content": "one more", "_directive_user_origin": True})


def _steer_waits(slot: Any) -> None:
    slot._pending_steers.append("one more")
    slot._steer_user_origin["one more"] = True


def _is_answered(slot: Any) -> None:
    _works(slot, asyncio.Event())
    slot._turn_person_asked = True


def _was_answered(slot: Any) -> None:
    """Typed after the item closed, and answered: the person is reading the reply."""
    slot.append("user", "one more", "msg msg-u", FAR_OFF, meta={HUMAN_TURN_META_KEY: True})
    slot.append("assistant", "done", "msg msg-a")


_PERSON = [_message_waits, _steer_waits, _is_answered, _was_answered]


@pytest.mark.asyncio
@pytest.mark.parametrize("person", _PERSON)
async def test_a_chat_a_person_is_talking_in_stays_open(crew, ended, person):
    slot, item = crew.accepted("chat-2")
    other, closed = crew.accepted("chat-3")
    person(slot)
    assert await crew.hand_over(item, closed) == 1  # it is not one of those that close
    await crew.gone(other)
    assert crew.is_open(slot)
    row = {"id": item.item_id, "worker_session_key": _folded(slot), "code": "person_message_open"}
    assert crew.stay == [row]
    stays = (item.item_id, "failure", "person_message_open")
    assert ended == [stays, (closed.item_id, "ok", "")]


@pytest.mark.asyncio
@pytest.mark.parametrize("person", _PERSON)
async def test_a_person_who_starts_talking_while_the_chat_waits_keeps_it_open(crew, ended, person):
    slot, item = crew.accepted("chat-2")
    say = asyncio.Event()
    turn = _works(slot, say)
    assert await crew.hand_over(item) == 1
    person(slot)
    say.set()
    await async_wait_until(turn.done)
    await crew.settled()
    assert crew.is_open(slot) and not turn.cancelled()
    assert ended == [(item.item_id, "failure", "person_message_open")]


@pytest.mark.asyncio
@pytest.mark.parametrize("person", _PERSON)
async def test_a_person_who_starts_talking_while_the_chat_closes_keeps_it_open(
    crew, ended, monkeypatch, person
):
    slot, item = crew.accepted("chat-2")
    _while_closing(monkeypatch, slot, person)
    assert await crew.hand_over(item) == 1
    await crew.settled()
    assert crew.is_open(slot) and not slot.is_closing
    assert ended == [(item.item_id, "failure", "person_message_open")]


@pytest.mark.asyncio
async def test_what_a_person_typed_before_the_item_closed_does_not_hold_its_chat(crew):
    """Nor does a message of the conductor, however late."""
    slot, item = crew.accepted("chat-2")
    slot.append("user", "how is it going", "msg msg-u", LONG_AGO, meta={HUMAN_TURN_META_KEY: True})
    slot.append("user", "from the conductor", "msg msg-u", FAR_OFF)
    assert await crew.hand_over(item) == 1
    await crew.gone(slot)


# -- one owner, a few at a time --


@pytest.mark.asyncio
async def test_only_a_few_chats_close_at_once_and_all_of_them_close(crew, monkeypatch):
    workers = [crew.accepted(f"chat-{n}") for n in range(2, 2 + 2 * closes.CLOSES_AT_ONCE + 1)]
    go = asyncio.Event()
    now, most = set(), []
    close = sc.close_target

    async def _close(state: Any, *, target: str, **kw: Any) -> Any:
        now.add(target)
        most.append(len(now))
        await go.wait()
        try:
            return await close(state, target=target, **kw)
        finally:
            now.discard(target)

    monkeypatch.setattr(sc, "close_target", _close)
    assert await crew.hand_over(*(item for _slot, item in workers)) == len(workers)
    await until_parked(closes._closes(crew.state).gate, count=len(workers) - closes.CLOSES_AT_ONCE)
    await async_wait_until(lambda: len(now) == closes.CLOSES_AT_ONCE)
    go.set()
    await crew.gone(*(slot for slot, _item in workers))
    assert max(most) == closes.CLOSES_AT_ONCE


@pytest.mark.asyncio
async def test_an_item_handed_over_twice_is_closed_once(crew, monkeypatch):
    slot, item = crew.accepted("chat-2")
    say = asyncio.Event()
    _works(slot, say)
    closed: list[str] = []
    close = sc.close_target

    async def _close(state: Any, *, target: str, **kw: Any) -> Any:
        closed.append(target)
        return await close(state, target=target, **kw)

    monkeypatch.setattr(sc, "close_target", _close)
    assert [await crew.hand_over(item), await crew.hand_over(item)] == [1, 0]
    say.set()
    await crew.gone(slot)
    assert closed == [_folded(slot)]


@pytest.mark.asyncio
async def test_a_worker_that_took_another_item_keeps_its_chat(crew, ended):
    slot, item = crew.accepted("chat-2")
    crew.reported(slot)
    assert await crew.hand_over(item) == 1
    await crew.settled()
    assert crew.is_open(slot)
    assert ended == [(item.item_id, "failure", "worker_rebound")]


@pytest.mark.asyncio
async def test_a_bind_waits_for_the_close_of_the_same_worker(crew, monkeypatch):
    """The binding is read inside the lock a bind takes, so none lands before the close."""
    slot, item = crew.accepted("chat-2")
    closing, go = asyncio.Event(), asyncio.Event()
    order: list[str] = []
    close = sc.close_target

    async def _close(state: Any, **kw: Any) -> Any:
        closing.set()
        await go.wait()
        answer = await close(state, **kw)
        order.append("close")
        return answer

    monkeypatch.setattr(sc, "close_target", _close)

    async def _bind() -> None:
        async with fabric.bind_guard(_key(slot), asyncio.Lock()):
            order.append("bind")

    await crew.hand_over(item)
    await await_until(closing, what="the close")
    bind = asyncio.ensure_future(_bind())
    await until_parked(fabric._WORKER_ACTS[_folded(slot)])
    go.set()
    await finished(bind, "the bind")
    await crew.gone(slot)
    assert order == ["close", "bind"]


def _conducts(crew: _Crew, slot: Any) -> _Crew:
    """The board *slot*, a worker of *crew*, conducts itself."""
    below = _Crew.__new__(_Crew)
    below.state, below.lead = crew.state, slot
    below.key = _folded(slot)
    wl.ensure_conductor(below.key, goal="part")
    return below


@pytest.mark.asyncio
async def test_a_worker_that_conducts_closes_after_its_own_workers(crew, ended):
    """Its chat closes theirs, so it goes last, whatever the order they end in."""
    middle, item = crew.accepted("chat-2")
    below = _conducts(crew, middle)
    leaf, part = below.accepted("chat-3")
    quiet, other = crew.accepted("chat-4")
    say = asyncio.Event()
    _works(leaf, say)
    assert await below.hand_over(part) == 1
    assert await crew.hand_over(item, other) == 2
    await async_wait_until(lambda: not crew.is_open(quiet))
    assert crew.is_open(middle) and crew.is_open(leaf)
    say.set()
    await crew.gone(leaf, middle)
    assert ended == [(i.item_id, "ok", "") for i in (other, part, item)]


@pytest.mark.asyncio
async def test_a_worker_that_waited_long_for_its_own_workers_ends_its_turn(crew, clock, looks):
    """What it says once they are gone is no turn that hangs, however late it says it."""
    middle, item = crew.accepted("chat-2")
    below = _conducts(crew, middle)
    leaf, part = below.accepted("chat-3")
    say, words = asyncio.Event(), asyncio.Event()
    _works(leaf, say)
    assert await below.hand_over(part) == 1
    assert await crew.hand_over(item) == 1
    await async_wait_until(lambda: looks == [(leaf.key, closes.LAST_TURN_SECS)])
    clock.advance(closes.LAST_TURN_SECS + 1)
    turn = _works(middle, words)
    say.set()
    await async_wait_until(lambda: (middle.key, closes.LAST_TURN_SECS) in looks)
    words.set()
    await crew.gone(leaf, middle)
    assert not turn.cancelled()


@pytest.mark.asyncio
async def test_a_close_that_fails_leaves_the_chat_and_is_recorded(crew, ended, monkeypatch):
    slot, item = crew.accepted("chat-2")
    other, closed = crew.accepted("chat-3")
    close = sc.close_target

    async def _close(state: Any, *, target: str, **kw: Any) -> Any:
        if target == _folded(slot):
            raise RuntimeError("a fault of the close's own")
        return await close(state, target=target, **kw)

    monkeypatch.setattr(sc, "close_target", _close)
    await crew.hand_over(item, closed)
    await crew.gone(other)
    assert crew.is_open(slot)
    assert sorted(ended) == sorted(
        [(item.item_id, "failure", "close_failed"), (closed.item_id, "ok", "")]
    )


@pytest.mark.asyncio
async def test_an_item_with_no_chat_here_is_owed_nothing(crew):
    """A chat already closed, a worker on another machine, and an item nobody took."""
    slot, closed_already = crew.accepted("chat-2")
    await sc.close_target(crew.state, caller_session_key=_key(crew.lead), target=slot.key)
    far = SimpleNamespace(item_id="it_0000000a", worker_session_key="x", worker_instance_id="peer")
    nobody = SimpleNamespace(item_id="it_0000000b", worker_session_key="", worker_instance_id="")
    assert await crew.hand_over(closed_already, far, nobody) == 0
    assert closes._closes(crew.state).owed == {}


@pytest.mark.asyncio
async def test_a_close_does_not_wait_for_the_boards_lock(crew, monkeypatch):
    """Hundreds of reports may: a close neither waits behind them nor makes them wait."""
    rewritten: list[Any] = []
    monkeypatch.setattr(notes, "atomic_write", lambda *a, **_k: rewritten.append(a))
    slot, item = crew.accepted("chat-2")
    notes.add(crew.key, notes.CLOSES, [item.item_id])
    say = asyncio.Event()
    _works(slot, say)
    assert await crew.hand_over(item) == 1
    assert rewritten == []  # all that the file names is owed a close
    async with routes._board_lock(crew.key):
        say.set()
        await crew.gone(slot)


def test_a_file_is_changed_by_one_at_a_time(crew, monkeypatch):
    """A close that ends comes without the board's lock, so the file has one of its own."""
    steps: list[tuple[str, bool]] = []

    def _watched(name: str) -> Any:
        step = getattr(notes, name)

        def _step(*args: Any, **kwargs: Any) -> Any:
            steps.append((name, notes._WRITING.locked()))
            return step(*args, **kwargs)

        return _step

    for name in ("append_line", "read", "atomic_write"):
        monkeypatch.setattr(notes, name, _watched(name))
    notes.add(crew.key, notes.CLOSES, ["it_0000000a", "it_0000000b"])
    notes.strike(crew.key, notes.CLOSES, "it_0000000a")
    assert steps == [("append_line", True), ("read", True), ("atomic_write", True)]


# -- through the settle, and over a restart --


@pytest.mark.asyncio
async def test_a_settle_answers_while_the_last_turn_still_runs(crew):
    """The board says accepted at once; the chat follows, and its name is off the file."""
    slot = _peer_target(crew.state, "chat-2", crew.lead)
    item_id = crew.reported(slot)
    say = asyncio.Event()
    turn = _works(slot, say)
    reply = await crew.settle(item_id)
    assert (reply["refused"], reply["worker_closing"]) == ([], 1) and "worker_open" not in reply
    item = wl.read_work_item(crew.key, item_id)
    assert item is not None and item.state == "accepted"
    assert crew.is_open(slot) and not turn.done()
    assert crew.file().read_text(encoding="utf-8").split() == [item_id]
    say.set()
    await crew.gone(slot)
    assert not turn.cancelled() and not crew.file().exists()


@pytest.mark.asyncio
async def test_a_settle_names_only_the_chats_of_its_own_a_person_is_talking_in(crew):
    """A chat kept open after the reply is not named by a later one: by then the person
    may have closed it."""
    names = ("chat-2", "chat-3", "chat-4")
    slots = [_peer_target(crew.state, name, crew.lead) for name in names]
    talks, first, second = [crew.reported(slot) for slot in slots]
    _message_waits(slots[0])
    say = asyncio.Event()
    _works(slots[1], say)
    reply = await crew.settle(talks, first)
    row = {"id": talks, "worker_session_key": _folded(slots[0]), "code": "person_message_open"}
    assert (reply["worker_open"], reply["worker_closing"]) == ([row], 1)
    _message_waits(slots[1])
    say.set()
    await crew.settled()
    reply = await crew.settle(second)
    assert "worker_open" not in reply and reply["worker_closing"] == 1
    await crew.gone(slots[2])
    assert crew.is_open(slots[0]) and crew.is_open(slots[1])


class _GatewayExit(BaseException):
    """The gateway stopping between the write and the closes: not an error it answers."""


def _stops_after_the_write(monkeypatch) -> None:
    write = routes._write

    def _write(key: str, action: str, fields: dict[str, Any]) -> Any:
        done = write(key, action, fields)
        if action == "close":
            raise _GatewayExit
        return done

    monkeypatch.setattr(routes, "_write", _write)


def _stops_before_the_hand_over(monkeypatch) -> None:
    async def _exits(*_a: Any) -> Any:
        raise _GatewayExit

    monkeypatch.setattr(closes, "hand_over", _exits)


@pytest.mark.asyncio
@pytest.mark.parametrize("stops", [_stops_after_the_write, _stops_before_the_hand_over])
async def test_a_start_closes_the_chats_the_last_gateway_accepted_and_did_not_close(
    crew, tmp_path, monkeypatch, stops
):
    """Through the start's own hook, and nothing but what was accepted."""
    from kiro_crew.dashboard import chat_resume_all, worker_recovery

    names = ("chat-2", "chat-3")
    slots = [_peer_target(crew.state, name, crew.lead) for name in names]
    ids = [crew.reported(slot) for slot in slots]
    with monkeypatch.context() as last_moments, pytest.raises(_GatewayExit):
        stops(last_moments)
        await crew.settle(ids[0])

    routes._BOARD_LOCKS._locks.clear()
    started = _Crew(run_chat_state(tmp_path, monkeypatch))
    accepted, still_open = (_peer_target(started.state, n, started.lead) for n in names)

    async def _not_ready(_state: Any) -> None:
        raise RuntimeError("memory is not ready, which a close does not wait for")

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", _not_ready)
    await worker_recovery.resume_after_start(started.state)
    await started.gone(accepted)
    assert started.is_open(still_open) and started.is_open(started.lead)
    assert not started.file().exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [_message_waits, None], ids=["talks there", "opened it again"])
async def test_a_start_closes_only_the_chats_still_owed_a_close(
    crew, tmp_path, monkeypatch, person
):
    """Not one that stayed open for a person, nor one they opened again from History."""
    names = ("chat-2", "chat-3")
    slot, later = (_peer_target(crew.state, name, crew.lead) for name in names)
    first, second = crew.reported(slot), crew.reported(later)
    _works(later, asyncio.Event())
    if person is not None:
        person(slot)
    await crew.settle(first, second)
    await async_wait_until(lambda: crew.file().read_text(encoding="utf-8").split() == [second])
    assert crew.is_open(slot) is (person is not None)
    await crew.stops()

    started = _Crew(run_chat_state(tmp_path, monkeypatch))
    his, owed = (_peer_target(started.state, name, started.lead) for name in names)
    await closes.resume(started.state)
    await started.gone(owed)
    assert started.is_open(his) and not started.file().exists()


@pytest.mark.asyncio
async def test_a_settle_before_the_starts_look_drops_no_close_owed_from_before(
    crew, tmp_path, monkeypatch
):
    """The start may still wait for another board's log while this conductor settles more."""
    names = ("chat-2", "chat-3")
    slots = [_peer_target(crew.state, name, crew.lead) for name in names]
    owed, next_one = (crew.reported(slot) for slot in slots)
    _works(slots[0], asyncio.Event())
    await crew.settle(owed)
    await crew.stops()

    started = _Crew(run_chat_state(tmp_path, monkeypatch))
    chats = [_peer_target(started.state, name, started.lead) for name in names]
    reply = await started.settle(next_one)
    assert reply["worker_closing"] == 1  # its own alone
    await started.gone(*chats)


@pytest.mark.asyncio
async def test_a_start_with_the_fabric_off_closes_nothing(
    tmp_path, monkeypatch, runtime_fabric_off
):
    from kiro_crew.dashboard import worker_recovery

    asked: list[Any] = []
    monkeypatch.setattr(closes, "resume", asked.append)
    await worker_recovery.resume_after_start(SimpleNamespace(_slots={}))
    assert asked == []


@pytest.mark.asyncio
async def test_a_start_drops_what_names_no_accepted_item(crew):
    """A torn line, an unknown id, and an item the write then did not close."""
    slot = _peer_target(crew.state, "chat-2", crew.lead)
    item_id = crew.reported(slot)
    notes.add(crew.key, notes.CLOSES, [item_id, "it_ffffffff"])
    with crew.file().open("a", encoding="utf-8") as torn:
        torn.write("it_00")
    await closes.resume(crew.state)
    assert crew.is_open(slot) and not crew.file().exists()
    assert closes._closes(crew.state).owed == {}


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_written_does_not_stop_the_settle(crew, monkeypatch):
    def _full(*_a: Any, **_k: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(notes, "append_line", _full)
    slot = _peer_target(crew.state, "chat-2", crew.lead)
    reply = await crew.settle(crew.reported(slot))
    assert (reply["refused"], reply["worker_closing"]) == ([], 1)
    await crew.gone(slot)
