"""A grant on an execution record: the record is the grant, its answer comes after.

Pinned for ``work_grant_mcp``: the worker's record is the commit and nothing takes it
back; the ``decide`` after it only answers the worker's question, and the next grant
call writes an answer a failure, a cancel or a crash lost. For
``spawn_continue(mcp_servers=)``: a cancelled dispatch takes its grant back and
re-raises, also under a second cancel; a raise still does; off, nothing is granted.
Every wait is bounded; no clock is read.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from handlers_messaging_coverage_helpers import _Req, _run, _state
from test_continue_mcp_route import _mgr
from test_continue_mcp_route import grants as _grants_fixture  # noqa: F401 - by name below
from test_work_grant_mcp import (  # noqa: F401 - the world and its fixtures
    CONDUCTOR,
    WORKER_KEY,
    _call,
    _grant,
    _granted,
    _in_the_gap,
    _open_item,
    _plant,
    _record_route,
    _with_github,
    _worker_slot,
    _world,
    delivered,
    records,
)

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_grant_mcp as grant
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished, wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "delivered")

_WAIT = 30.0  # D1: a ceiling only names a hang, never decides pass or fail


class _Gate:
    """A thread-side stop: ``hold`` blocks its thread until the test lets it go; the
    loop learns of ``hold`` and ``leave`` through loop events, never a parked thread."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._entered = asyncio.Event()
        self._left = asyncio.Event()
        self.release = threading.Event()

    def hold(self) -> None:
        self._loop.call_soon_threadsafe(self._entered.set)
        assert self.release.wait(FALLBACK_TIMEOUT_SECS), "the test never let the write go"

    def leave(self) -> None:
        self._loop.call_soon_threadsafe(self._left.set)

    async def reached(self) -> None:
        await asyncio.wait_for(self._entered.wait(), _WAIT)

    async def gone(self) -> None:
        await asyncio.wait_for(self._left.wait(), _WAIT)


@pytest_asyncio.fixture
async def gate():
    """A :class:`_Gate`, opened however the test ends."""
    held = _Gate()
    yield held
    held.release.set()


# ── the continue route: the grant's other caller ──────────────────────


@pytest.fixture
def continue_grants(request):
    """``test_continue_mcp_route``'s recorded grant and undo."""
    return request.getfixturevalue("_grants_fixture")


def _continue_cancelled(mgr: Any) -> None:
    import kiro_crew.dashboard.handlers.messaging as mod

    mgr.continue_conversation.side_effect = asyncio.CancelledError
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}
    with pytest.raises(asyncio.CancelledError):
        _run(mod.api_spawn_continue, req)


def test_a_cancel_in_the_continues_dispatch_takes_the_grant_back(continue_grants):
    _continue_cancelled(_mgr())

    assert (continue_grants["granted"], continue_grants["undone"]) == (1, 1)


def test_a_raise_in_the_continues_dispatch_still_takes_it_back_once(continue_grants):
    import kiro_crew.dashboard.handlers.messaging as mod

    mgr = _mgr()
    mgr.continue_conversation.side_effect = RuntimeError("dispatch broke")
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}

    resp = _run(mod.api_spawn_continue, req)

    assert resp.status == 503 and continue_grants["undone"] == 1


def test_with_the_switch_off_a_cancelled_continue_grants_and_undoes_nothing(
    continue_grants, monkeypatch
):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)

    _continue_cancelled(_mgr())

    assert (continue_grants["granted"], continue_grants["undone"]) == (0, 0)


@pytest.mark.asyncio
async def test_a_repeated_cancel_does_not_cut_the_continues_put_back(monkeypatch, gate):
    import kiro_crew.dashboard.handlers.messaging as mod
    from kiro_crew.dashboard import continue_mcp_grant

    undone: list[str] = []

    from kiro_crew import mcp_grant_record

    async def grant(state, raw, conv_id, parent):
        return SimpleNamespace(added=("slack",)), {"mcp_servers_added": list(raw)}, None

    def restore(conv_key: str, done: Any) -> None:
        gate.hold()
        undone.append(conv_key)
        gate.leave()

    monkeypatch.setattr(continue_mcp_grant, "grant_for_continue", grant)
    monkeypatch.setattr(mcp_grant_record, "restore", restore)
    mgr = _mgr()
    mgr.continue_conversation.side_effect = asyncio.CancelledError
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}
    task = asyncio.ensure_future(mod.api_spawn_continue(req))
    await gate.reached()
    task.cancel()  # the second cancel, while the put-back runs
    for _ in range(20):  # loop turns, no clock: a cut put-back would end the task here
        await asyncio.sleep(0)
    assert not task.done(), "the handler returned before its put-back landed"
    gate.release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, _WAIT)

    await gate.gone()
    assert task.cancelled() and undone == ["subagent:conv1"]


# ── work_grant_mcp: one store, one answer after it ───────────────────


@pytest.fixture
def recs(request):
    """``test_work_grant_mcp``'s worker records, by another name (its import is the fixture)."""
    return request.getfixturevalue("records")


def _asked() -> str:
    item_id = _open_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="need slack")
    return item_id


def _answered(item_id: str) -> bool:
    return wl._decided_after_report(wl.read_work_item(CONDUCTOR, item_id)) is not None


@pytest.mark.asyncio
async def test_a_grant_answers_the_workers_question(recs):
    item_id = _asked()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and "note" not in body, body
    assert recs.by_key[WORKER_KEY].mcp_granted == ("slack",) and _answered(item_id)


@pytest.mark.asyncio
async def test_a_lost_answer_is_not_written_by_the_next_grant_call(recs, monkeypatch):
    """G3 (r35b check): a repeat call answers ``already_granted`` and writes no decide, so
    a question the worker asked since is not read as answered by it."""
    item_id = _asked()
    with monkeypatch.context() as lost:
        lost.setattr(wl, "apply_conductor_action", _refuse_write)
        status, body = await _grant({"item_id": item_id, "servers": ["slack"]})
    assert status == 200 and "not recorded" in body["note"], body
    assert recs.by_key[WORKER_KEY].mcp_granted == ("slack",) and not _answered(item_id)
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="a newer ask")
    decision = wl.read_work_item(CONDUCTOR, item_id).decision

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["already_granted"] == ["slack"] and "note" not in body, body
    assert not _answered(item_id)
    assert wl.read_work_item(CONDUCTOR, item_id).decision == decision


@pytest.mark.asyncio
async def test_a_raise_out_of_the_answer_keeps_the_grant_and_says_so(recs, monkeypatch):
    from kiro_crew.dashboard.handlers import fabric_work_ledger_grant as grant_routes

    async def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("answer path broke")

    monkeypatch.setattr(grant_routes, "record_decision", boom)
    item_id = _asked()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == ["slack"], body
    assert "not recorded" in body["note"] and "answer path broke" in body["note"], body
    assert recs.by_key[WORKER_KEY].mcp_granted == ("slack",) and not _answered(item_id)


@pytest.mark.asyncio
async def test_an_answered_retry_writes_nothing(recs, monkeypatch):
    """A repeat of names already held writes no decide and no ``ok`` audit row."""
    item_id = _asked()
    await _grant({"item_id": item_id, "servers": ["slack"]})
    decision = wl.read_work_item(CONDUCTOR, item_id).decision
    rows = _audits(monkeypatch)

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == [], body
    assert wl.read_work_item(CONDUCTOR, item_id).decision == decision
    assert _ok_rows(rows) == [], rows


def _refuse_write(*a: Any, **k: Any) -> Any:
    raise wl.WorkLedgerError("disk full", code="io_error")


# ── the check and the record write are one step under the board lock ─


def _close_in_the_gap(monkeypatch, loop, item_id: str, then_bind: str = "") -> list[int]:
    """A close (and a bind of the worker to *then_bind*) after the grant read the item."""
    from kiro_crew.dashboard.handlers import fabric_work_ledger_grant as grant_routes

    real, done = grant_routes.read_own_item, []

    def read(key: str, item: str):
        out = real(key, item)
        for body in [{"action": "close", "item_id": item_id, "state": "abandoned"}] + (
            [{"action": "bind", "item_id": then_bind, "worker_session_key": WORKER_KEY}]
            if then_bind
            else []
        ):
            if not done or len(done) < 1 + bool(then_bind):
                f = asyncio.run_coroutine_threadsafe(_record_route(monkeypatch, body), loop)
                done.append(f.result(_WAIT).status)
        return out

    monkeypatch.setattr(grant_routes, "read_own_item", read)
    return done


@pytest.mark.asyncio
async def test_a_close_after_the_read_refuses_the_grant(recs, monkeypatch):
    """P1 (r35b check): the close is before the write, so nothing is written, and the
    refusal is audited as denied like the refusals before it."""
    from kiro_crew.dashboard.handlers import work_ledger as routes

    _with_github(monkeypatch)
    item_id = _open_item()
    audits: list[tuple] = []
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: audits.append((*a, k)))
    done = _close_in_the_gap(monkeypatch, asyncio.get_running_loop(), item_id)

    status, body = await asyncio.wait_for(_call({"item_id": item_id, "servers": ["slack"]}), _WAIT)

    assert done == [200] and (status, body["code"]) == (409, grant.ITEM_CHANGED), body
    assert recs.by_key[WORKER_KEY].mcp_granted == ()
    denied = {"resources": item_id, "error": grant.ITEM_CHANGED}
    assert (CONDUCTOR, grant.OPERATION, "denied", denied) in audits, audits


@pytest.mark.asyncio
async def test_a_close_and_a_rebind_after_the_read_refuse_the_grant(recs, monkeypatch):
    """P1b (r35b check): the name never follows the worker into its next item."""
    _with_github(monkeypatch)
    item_id, other = _open_item(), _open_item(bound=False)
    done = _close_in_the_gap(monkeypatch, asyncio.get_running_loop(), item_id, other)

    status, body = await asyncio.wait_for(_call({"item_id": item_id, "servers": ["slack"]}), _WAIT)

    assert done == [200, 200] and (status, body["code"]) == (409, grant.ITEM_CHANGED), body
    assert recs.by_key[WORKER_KEY].mcp_granted == ()
    assert wl.read_binding(WORKER_KEY) == (CONDUCTOR, other)


def _close_during_the_write(monkeypatch, loop, item_id: str) -> list:
    """A close sent while the grant writes: it waits for the board lock, then clears.

    The write goes on once the close waits there, next in line for the lock: a second
    grant of the item is still behind the item's own lock, so it comes after the close.
    """
    from kiro_crew.dashboard.handlers import work_ledger as routes

    real, closes = grant._grant_record, []

    def at_the_board_lock() -> bool:
        return routes._BOARD_LOCKS._locks[CONDUCTOR][1] == 2  # the grant, and the close

    def write(*a: Any, **k: Any):
        if not closes:
            body = {"action": "close", "item_id": item_id, "state": "abandoned"}
            closes.append(asyncio.run_coroutine_threadsafe(_record_route(monkeypatch, body), loop))
            wait_until(at_the_board_lock, describe=lambda: "the close is not at the board lock")
        return real(*a, **k)

    monkeypatch.setattr(grant, "_grant_record", write)
    return closes


@pytest.mark.asyncio
async def test_a_close_beside_a_grant_leaves_no_grant(recs, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    closes = _close_during_the_write(monkeypatch, asyncio.get_running_loop(), item_id)

    status, _body = await asyncio.wait_for(_call({"item_id": item_id, "servers": ["slack"]}), _WAIT)
    closed = await asyncio.wait_for(asyncio.wrap_future(closes[0]), _WAIT)

    assert status == 200 and closed.status == 200
    assert recs.by_key[WORKER_KEY].mcp_granted == ()


@pytest.mark.asyncio
async def test_two_grants_and_a_close_leave_no_grant(recs, monkeypatch):
    _with_github(monkeypatch)
    item_id = _open_item()
    closes = _close_during_the_write(monkeypatch, asyncio.get_running_loop(), item_id)

    out = await asyncio.wait_for(
        asyncio.gather(
            _call({"item_id": item_id, "servers": ["slack"]}),
            _call({"item_id": item_id, "servers": ["puppeteer"]}),
        ),
        _WAIT,
    )
    closed = await asyncio.wait_for(asyncio.wrap_future(closes[0]), _WAIT)

    # The one that wrote first is 200; the other, behind the item lock, finds it closed.
    assert closed.status == 200 and sorted(st for st, _b in out) == [200, 409], out
    assert recs.by_key[WORKER_KEY].mcp_granted == ()


@pytest.mark.asyncio
async def test_a_cancel_during_the_record_write_still_lets_a_close_clear_it(
    recs, monkeypatch, gate
):
    """PC (r35b check): cancelled while its record write runs in a thread under the
    board lock, the grant keeps the lock until the write lands, so the close after it
    finds the grant and drops it."""
    _with_github(monkeypatch)
    item_id = _open_item()
    real = grant._grant_record

    def held(*a: Any, **k: Any):
        gate.hold()
        try:
            return real(*a, **k)
        finally:
            gate.leave()

    monkeypatch.setattr(grant, "_grant_record", held)
    task = asyncio.ensure_future(_call({"item_id": item_id, "servers": ["slack"]}))
    await gate.reached()
    task.cancel()
    body = {"action": "close", "item_id": item_id, "state": "abandoned"}
    close = asyncio.ensure_future(_record_route(monkeypatch, body))
    gate.release.set()

    assert (await asyncio.wait_for(close, _WAIT)).status == 200
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _WAIT)
    await gate.gone()
    assert recs.by_key[WORKER_KEY].mcp_granted == ()


@pytest.mark.asyncio
async def test_a_cancel_during_the_in_lock_read_writes_nothing(recs, monkeypatch, gate):
    from kiro_crew.dashboard.handlers import fabric_work_ledger_grant as grant_routes

    _with_github(monkeypatch)
    item_id = _open_item()
    real, reads = grant_routes.read_own_item, []

    def read(key: str, item: str):
        reads.append(item)
        if len(reads) == 2:  # the read under the board lock
            gate.hold()
        return real(key, item)

    monkeypatch.setattr(grant_routes, "read_own_item", read)
    task = asyncio.ensure_future(_call({"item_id": item_id, "servers": ["slack"]}))
    await gate.reached()
    task.cancel()
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _WAIT)

    body = {"action": "close", "item_id": item_id, "state": "abandoned"}
    assert (await asyncio.wait_for(_record_route(monkeypatch, body), _WAIT)).status == 200
    assert recs.by_key[WORKER_KEY].mcp_granted == ()


@pytest.mark.asyncio
async def test_a_dirty_board_refuses_the_grant_and_writes_nothing(recs):
    """L1 (r35b5 check): under the board lock, a board flagged dirty is refused as main
    refuses every write on it, before the record write."""
    item_id = _open_item()
    wl.mark_cache_dirty(CONDUCTOR, "test")

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert (status, body["code"]) == (409, wl.CODE_CACHE_DIRTY), body
    assert recs.by_key[WORKER_KEY].mcp_granted == ()


def _audits(monkeypatch) -> list[tuple]:
    from kiro_crew.dashboard.handlers import work_ledger as routes

    rows: list[tuple] = []
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: rows.append((*a, k)))
    return rows


def _ok_rows(rows: list[tuple]) -> list[tuple]:
    """The grant's own ``ok`` rows (the answer's decide audits ``decide <item>`` apart)."""
    grants = [r for r in rows if r[1:3] == (grant.OPERATION, "ok")]
    return [r for r in grants if not r[3].get("resources", "").startswith("decide ")]


@pytest.mark.asyncio
async def test_a_cancel_during_the_write_still_audits_the_grant(recs, monkeypatch, gate):
    """L4 (r35b5 check): the ``ok`` row lands with the record write, so a cancel that
    the drain lets finish the write cannot skip it; a normal grant writes one row."""
    _with_github(monkeypatch)
    rows = _audits(monkeypatch)
    item_id = _open_item()
    assert (await _call({"item_id": item_id, "servers": ["github"]}))[0] == 200
    assert len(_ok_rows(rows)) == 1, rows
    rows.clear()
    real = grant._grant_record

    def held(*a: Any, **k: Any):
        gate.hold()
        try:
            return real(*a, **k)
        finally:
            gate.leave()

    monkeypatch.setattr(grant, "_grant_record", held)
    task = asyncio.ensure_future(_call({"item_id": item_id, "servers": ["slack"]}))
    await gate.reached()
    task.cancel()
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _WAIT)
    await gate.gone()

    assert "slack" in recs.by_key[WORKER_KEY].mcp_granted
    assert [r[3] for r in _ok_rows(rows)] == [{"resources": f"{item_id} slack"}], rows


@pytest.mark.asyncio
async def test_an_ask_recorded_before_the_locked_read_is_refused(recs, monkeypatch):
    """The ask lands while the grant waits for the board: the person answers first."""
    item_id = _open_item()
    real, reads = grant.grant_routes.read_own_item, []

    def read(key: str, wanted: str) -> Any:
        if reads:
            wl.apply_ask_record(CONDUCTOR, item_id, what="Pick one")
        reads.append(wanted)
        return real(key, wanted)

    monkeypatch.setattr(grant.grant_routes, "read_own_item", read)

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert (status, body["code"]) == (409, "item_asked"), body
    assert _granted(recs) == ()


@pytest.mark.asyncio
async def test_a_drop_never_waits_for_the_workers_reload(recs, monkeypatch):
    """The reload takes the worker's slot lock while the drop's caller holds the board
    lock; a resume of that worker takes them the other way round."""
    _plant(recs, WORKER_KEY)
    slot_lock = asyncio.Lock()
    reloaded: list[str] = []

    async def reload(state, slot, session_key, backend, notice, *, reload_row):
        async with slot_lock:
            reloaded.append(session_key)
        return grant.NOW

    monkeypatch.setattr(grant, "deliver", reload)
    monkeypatch.setattr(grant, "_live_worker", lambda state, key: (_worker_slot(), WORKER_KEY))
    state = SimpleNamespace(_background_tasks=set())
    async with slot_lock:
        await finished(grant.drop_grants(state, WORKER_KEY), "the drop")
        assert _granted(recs) == () and reloaded == []
    await finished(asyncio.gather(*state._background_tasks), "the reload")
    assert reloaded == [WORKER_KEY]


@pytest.mark.asyncio
async def test_a_grant_asked_again_after_a_failed_reload_is_delivered_again(recs, monkeypatch):
    item_id = _open_item()
    answers = [grant.NOT_DELIVERED, grant.NOW]
    told: list[str] = []

    async def deliver(state, slot, session_key, backend, notice, *, reload_row):
        told.append(notice)
        return answers.pop(0)

    monkeypatch.setattr(grant, "deliver", deliver)
    state = SimpleNamespace(_slots={WORKER_KEY: object()})
    monkeypatch.setattr(grant, "_undelivered", lambda _s, real=grant._undelivered: real(state))
    asked = {"item_id": item_id, "servers": ["puppeteer"]}
    first = (await _grant(asked))[1]
    again = (await _grant(asked))[1]
    third = (await _grant(asked))[1]
    assert (first["delivery"], again["delivery"]) == (grant.NOT_DELIVERED, grant.NOW)
    assert again["servers_added"] == [] and again["already_granted"] == ["puppeteer"]
    assert again["delivered_again"] == ["puppeteer"] and "delivered_again" not in first
    assert "delivery" not in third and told == [grant.granted_text(["puppeteer"])] * 2


@pytest.mark.asyncio
async def test_a_second_failed_grant_keeps_the_first_ones_retry(recs, monkeypatch):
    item_id = _open_item()
    told: list[str] = []

    async def deliver(state, slot, session_key, backend, notice, *, reload_row):
        told.append(notice)
        return grant.NOT_DELIVERED

    monkeypatch.setattr(grant, "deliver", deliver)
    state = SimpleNamespace(_slots={WORKER_KEY: object()})
    monkeypatch.setattr(grant, "_undelivered", lambda _s, real=grant._undelivered: real(state))
    for server in ("puppeteer", "slack", "puppeteer"):
        await _grant({"item_id": item_id, "servers": [server]})
    assert told[1:] == [grant.granted_text(["puppeteer", "slack"])] * 2


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ({"delivery": "now"}, "delivered again: it reaches the worker now"),
        ({"delivery": "not_delivered", "note": "tell the worker yourself"}, "tell the worker"),
        ({"delivery": "not_delivered"}, "it was not told"),
        ({}, "nothing changed"),
    ],
)
def test_the_tool_says_how_a_grant_asked_again_was_delivered(answer, says) -> None:
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext
    from kiro_crew.mcp_work_grant_mcp import run_work_grant_mcp

    reply = {"item_id": "it_0000abcd", "servers_added": [], "already_granted": ["slack"], **answer}
    dash = InMemoryDashboardClient({f"POST {grant.ROUTE}": lambda req: reply})
    ctx = ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
    out = run_work_grant_mcp({"item_id": "it_0000abcd", "servers": ["slack"]}, ctx)
    assert says in out and "slack" in out
    assert ("nothing changed" in out) is (not answer)


@pytest.mark.asyncio
async def test_a_failed_delivery_ends_with_the_items_grant(recs, monkeypatch):
    """The worker's next item asks for a server it holds: the old grant is not told."""
    _plant(recs, WORKER_KEY)
    slot = _worker_slot()
    state = SimpleNamespace(_slots={WORKER_KEY: slot}, _background_tasks=set())
    grant._undelivered(state)[WORKER_KEY] = ["slack"]
    monkeypatch.setattr(grant, "_live_worker", lambda _s, key: (slot, WORKER_KEY))
    await grant.drop_grants(state, WORKER_KEY)
    await asyncio.gather(*state._background_tasks)
    assert grant._undelivered(state) == {}


@pytest.mark.asyncio
async def test_a_persons_steer_is_not_answered_by_a_grant(records, monkeypatch):  # noqa: F811
    """A steer sent while the grant is delivered moves no field of the item, and a decision
    after it would read as the conductor's answer to it."""
    item_id = _open_item()
    _in_the_gap(monkeypatch, lambda: wl.apply_person_steer(CONDUCTOR, item_id, text="use blue"))

    status, body = await _grant({"item_id": item_id, "servers": ["puppeteer"]})

    assert status == 200 and "steer waits" in body["note"], body
    assert _granted(records) == ("puppeteer",)
    assert not wl.read_work_item(CONDUCTOR, item_id).decision
