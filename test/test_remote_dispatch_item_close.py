"""Closing a crew-bound item closes its peer worker, owner-safe (rfc-conductor-remote-dispatch §5c).

A write that closes a remote item ends the worker's grant (``PATCH trust: false``)
and moves the binding into ``retired_bindings`` as ``retired``, the durable
pending close the close sweep drains. Pinned here:

* a close in a turn the owner sent DELETEs the peer slot and reads ``destroyed``;
* a close in any other turn (a patrol wake) sends the PATCH and no DELETE while the
  worker is running, or idle without a ``done``; the row counts it ``close_pending``;
* once the crew lists that slot not running and its copy last reported ``done``,
  the next sweep past the backoff DELETEs it;
* after a hub restart (no backoff, no dispatch record in memory) the boot sweep
  drains an owner close, still holds a wake close on a running worker, and the
  owner's ``session_close(crew=)`` may still name the slot;
* a closed item left bound with no ``retired`` entry is retired, then freed, by a sweep
  while its crew reads connected; that retire never holds back a close ready on the
  same board, a board whose crews are all down or removed takes no place in the sweep,
  a sweep keeps no earlier board's items while it retires, and a try is forgotten once
  its hour has passed;
* the store admits a close reason only on a closed item, and only a close reason.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import weakref
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_remote_dispatch_hub_ingest as hub
import work_ledger_projection_helpers as helpers
from test_remote_dispatch_hub_ingest import (
    CREW,
    PEER_SLOT,
    StubCrew,
    _read,
    _record_via,
    _remote_item,
    _row,
    _state,
)
from test_remote_dispatch_retire import _closes_done, _no_background_puller, clock
from work_ledger_projection_helpers import CONDUCTOR

from kiro_crew import remote_dispatch_mailbox as mailbox
from kiro_crew import work_ledger
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew_routes
from kiro_crew.dashboard.handlers import remote_ingest, remote_puller
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.work_ledger_records import ConductorRecord, WorkItem
from kiro_crew.work_ledger_store import _write_record, conductor_lock

_isolated = helpers._isolated
recorded = hub.recorded
__all__ = ["_isolated", "_no_background_puller", "clock", "recorded"]

_DELETE = f"api/chat/slots/{PEER_SLOT}"
_PATCH = f"api/chat/slots/{PEER_SLOT}/work-item"

#: The verbs the stand-in gate was asked for, newest last.
GATED: list[str] = []


@pytest.fixture
def peer(monkeypatch, clock) -> StubCrew:
    stub = StubCrew()
    stub.clock = clock  # type: ignore[attr-defined]
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: True)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    GATED.clear()
    return stub


@pytest.fixture
def owner_turn(monkeypatch) -> None:
    async def _admit(request: Any, verb: str) -> str:
        GATED.append(verb)
        return CONDUCTOR

    monkeypatch.setattr(crew_routes, "authorize_remote_dispatch", _admit)


@pytest.fixture
def wake_turn(monkeypatch) -> None:
    async def _refuse(request: Any, verb: str) -> str:
        GATED.append(verb)
        raise crew_routes.CrewCallError(
            403, crew_routes.OWNER_UNVERIFIABLE, "crew= is open only to a turn the owner sent"
        )

    monkeypatch.setattr(crew_routes, "authorize_remote_dispatch", _refuse)


def _calls(peer: StubCrew) -> list[tuple[str, str, Any]]:
    return [
        (c["method"], c["path"], c["body"])
        for c in peer.calls
        if c["method"] in ("PATCH", "DELETE")
    ]


def _deletes(peer: StubCrew) -> list[str]:
    return [c["path"] for c in peer.calls if c["method"] == "DELETE"]


def _item(item_id: str) -> work_ledger.WorkItem:
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    return item


def _entry(item_id: str) -> dict[str, Any]:
    (entry,) = _item(item_id).retired_bindings
    return entry


async def _close(peer: StubCrew, item_id: str) -> None:
    status, body = await _record_via(
        peer, {"action": "close", "item_id": item_id, "state": "abandoned"}
    )
    assert status == 200, body
    await _closes_done()


async def _sweep(peer: StubCrew) -> None:
    state = _state(peer)
    state.start_time = getattr(peer, "started", 0.0)  # epoch seconds this hub started
    await remote_puller.sweep_closes(state)
    await _closes_done()


def test_an_owner_close_deletes_the_peer_slot(recorded, peer, owner_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        peer.calls.clear()
        await _close(peer, item_id)
        assert GATED == ["item_close"]
        assert _calls(peer)[0] == ("PATCH", _PATCH, {"trust": False})
        assert _deletes(peer) == [_DELETE]
        item = _item(item_id)
        assert item.state == "abandoned" and item.worker_session_key is None
        entry = _entry(item_id)
        assert entry["reason"] == "owner_closed" and entry["state"] == "destroyed"
        kinds = [e.kind for e in work_ledger.read_events(CONDUCTOR, item_id)]
        assert kinds[-2:] == ["retire", "destroy"]
        assert _row(await _read(peer, "compact=true"), item_id)["close_pending"] == 0

    asyncio.run(go())


@pytest.mark.parametrize(
    ("running", "status"), [(True, "done"), (True, "progress"), (False, "progress")]
)
def test_a_wake_close_never_deletes_a_worker_not_idle_and_done(
    recorded, peer, wake_turn, running, status
):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": running}]
        peer.work_item["status"] = status
        peer.calls.clear()
        await _close(peer, item_id)
        assert GATED == ["item_close"]
        calls = _calls(peer)
        assert calls and all(c == ("PATCH", _PATCH, {"trust": False}) for c in calls)
        assert _deletes(peer) == []
        entry = _entry(item_id)
        assert entry["reason"] == "item_closed" and entry["state"] == "retired"
        assert _row(await _read(peer, "compact=true"), item_id)["close_pending"] == 1
        # Later sweeps, past every backoff, still send no DELETE.
        for _ in range(3):
            peer.clock.now += remote_ingest.CLOSE_RETRY_MAX_SECS  # type: ignore[attr-defined]
            await _sweep(peer)
        assert _deletes(peer) == []
        assert _entry(item_id)["state"] == "retired"

    asyncio.run(go())


def test_a_wake_close_deletes_once_the_worker_is_idle_and_done(recorded, peer, wake_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        await _close(peer, item_id)
        assert _deletes(peer) == []
        # The worker finishes on its crew after the hub closed the item.
        peer.slots = [{"key": PEER_SLOT, "running": False}]
        peer.report("done", "pushed", "2026-11-18T12:00:00+00:00")
        # Inside the backoff nothing is sent.
        peer.calls.clear()
        await _sweep(peer)
        assert peer.calls == []
        peer.clock.now += remote_ingest.CLOSE_RETRY_SECS  # type: ignore[attr-defined]
        await _sweep(peer)
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"
        assert _row(await _read(peer, "compact=true"), item_id)["close_pending"] == 0

    asyncio.run(go())


def test_a_wake_close_of_an_idle_done_worker_deletes_at_once(recorded, peer, wake_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.report("done", "pushed", "2026-11-18T12:00:00+00:00")
        await _read(peer)
        peer.calls.clear()
        await _close(peer, item_id)
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"

    asyncio.run(go())


def _restart() -> None:
    """A new hub process: no backoff in memory. Each request already builds a fresh
    gateway state, so no dispatch record carries over either."""
    remote_ingest._CLOSE_RETRY.clear()


def test_a_restart_drains_an_owner_close_made_while_the_crew_was_down(recorded, peer, owner_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.state = "disconnected"
        await _close(peer, item_id)
        entry = _entry(item_id)
        assert entry["reason"] == "owner_closed" and entry["state"] == "retired"
        assert work_ledger.boards_with_pending_close() == [CONDUCTOR]
        # The owner may still name the slot to close it.
        assert await remote_ingest.holds_retired_slot(CONDUCTOR, CREW, PEER_SLOT) is True
        _restart()
        peer.state = "connected"
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        await _sweep(peer)
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"
        assert work_ledger.boards_with_pending_close() == []

    asyncio.run(go())


def test_a_restart_keeps_a_wake_close_pending_until_idle_and_done(recorded, peer, wake_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.state = "disconnected"
        await _close(peer, item_id)
        _restart()
        peer.state = "connected"
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        await _sweep(peer)
        assert _deletes(peer) == []
        assert work_ledger.boards_with_pending_close() == [CONDUCTOR]
        _restart()
        peer.slots = [{"key": PEER_SLOT, "running": False}]
        peer.report("done", "pushed", "2026-11-18T12:00:00+00:00")
        await _sweep(peer)
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"

    asyncio.run(go())


def test_the_store_admits_a_close_reason_only_on_a_closed_item(recorded, peer):
    async def go() -> None:
        item_id = await _remote_item(peer)
        pair = {"worker_session_key": PEER_SLOT, "worker_instance_id": CREW}
        with pytest.raises(work_ledger.WorkLedgerError) as opened:
            work_ledger.apply_remote_retire(CONDUCTOR, item_id, reason="item_closed", **pair)
        assert opened.value.code == work_ledger.CODE_ITEM_CLOSED
        work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        with pytest.raises(work_ledger.WorkLedgerError) as closed:
            work_ledger.apply_remote_retire(CONDUCTOR, item_id, reason="crew_unreachable", **pair)
        assert closed.value.code == work_ledger.CODE_ITEM_CLOSED
        result = work_ledger.apply_remote_retire(CONDUCTOR, item_id, reason="owner_closed", **pair)
        assert result["item"].retired_bindings[0]["state"] == "retired"

    asyncio.run(go())


def test_the_conductor_cannot_name_a_close_reason_on_retire():
    from kiro_crew.validation_parts.opt_in_server_schemas import WORK_LEDGER_RECORD_SCHEMA

    spec = next(f for f in WORK_LEDGER_RECORD_SCHEMA.fields if f.name == "reason")
    assert isinstance(spec.allowed, frozenset)
    assert not spec.allowed & work_ledger.CLOSE_RETIRE_REASONS


def _peer_answers(peer: StubCrew, fn: Any) -> None:
    real = peer._answer
    peer._answer = lambda m, p, b: fn(m, p, b) or real(m, p, b)  # type: ignore[method-assign,assignment]


@pytest.mark.parametrize(
    "case",
    [
        "pending_approval",
        "running_missing",
        "slots_unreadable",
        "slots_over_cap",
        "item_read_fails",
    ],
)
def test_a_wake_close_fails_closed_on_any_doubt(recorded, peer, wake_turn, monkeypatch, case):
    from kiro_crew.dashboard import handlers_instances_peer as peer_slots

    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.report("done", "pushed", "2026-11-18T12:00:00+00:00")
        peer.slots = [{"key": PEER_SLOT, "running": False}]
        if case == "pending_approval":
            peer.slots = [{"key": PEER_SLOT, "running": False, "pending_approval": True}]
        elif case == "running_missing":
            peer.slots = [{"key": PEER_SLOT}]
        elif case == "slots_unreadable":

            async def _down(*a: Any, **k: Any) -> Any:
                raise peer_slots.PeerSlotsUnavailable("down", "down", 503, "down")

            monkeypatch.setattr(peer_slots, "read_peer_slots", _down)
        elif case == "slots_over_cap":
            real = peer_slots.read_peer_slots

            async def _capped(*a: Any, **k: Any) -> Any:
                read = await real(*a, **k)
                return read._replace(over_cap=1)

            monkeypatch.setattr(peer_slots, "read_peer_slots", _capped)
        else:
            _peer_answers(
                peer,
                lambda m, p, b: (
                    (500, {"code": "boom"}) if m == "GET" and p.endswith("/work-item") else None
                ),
            )
        peer.calls.clear()
        await _close(peer, item_id)
        assert _deletes(peer) == []
        assert _entry(item_id)["state"] == "retired"

    asyncio.run(go())


def test_a_wake_close_of_a_slot_the_crew_no_longer_lists_destroys_it(recorded, peer, wake_turn):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = []
        _peer_answers(
            peer, lambda m, p, b: (404, {"code": "slot_not_found"}) if m == "DELETE" else None
        )
        await _close(peer, item_id)
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"

    asyncio.run(go())


@pytest.mark.parametrize("gate", ["session_control_off", "gate_raises"])
def test_an_owner_gate_that_does_not_pass_reads_as_a_wake(recorded, peer, monkeypatch, gate):
    async def go() -> None:
        if gate == "session_control_off":
            monkeypatch.setattr(sc, "session_control_enabled", lambda: False)
            monkeypatch.setattr(crew_routes, "authorize_remote_dispatch", _never)
        else:

            async def _boom(request: Any, verb: str) -> str:
                raise RuntimeError("resolver fault")

            monkeypatch.setattr(crew_routes, "authorize_remote_dispatch", _boom)
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        await _close(peer, item_id)
        assert _deletes(peer) == []
        assert _entry(item_id)["reason"] == "item_closed"

    async def _never(request: Any, verb: str) -> str:
        raise AssertionError("the gate must not run with session control off")

    asyncio.run(go())


def test_an_unknown_retire_reason_never_closes_a_running_worker(recorded, peer):
    async def go() -> None:
        item_id = await _remote_item(peer)
        work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        item = _item(item_id)
        entry = {
            "worker_session_key": PEER_SLOT,
            "worker_instance_id": CREW,
            "state": "retired",
            "reason": None,
        }
        item.retired_bindings = [entry]
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        remote_ingest._schedule_closes(_state(peer), CONDUCTOR, [item])
        await _closes_done()
        assert _deletes(peer) == []

    asyncio.run(go())


def test_a_close_whose_retire_does_not_land_still_ends_the_grant(recorded, peer, monkeypatch):
    async def go() -> None:
        item_id = await _remote_item(peer)

        async def _refused(*a: Any, **k: Any) -> None:
            return None

        monkeypatch.setattr(remote_ingest, "_record_retire", _refused)
        peer.calls.clear()
        await _close(peer, item_id)
        assert _calls(peer) == [("PATCH", _PATCH, {"trust": False})]
        assert _item(item_id).worker_session_key == PEER_SLOT

    asyncio.run(go())


# ── a closed item frees its crew worker ──────────────────────────────────────


def _crew_copy(peer: StubCrew, item_id: str) -> None:
    """The crew's ``hub:`` copy of *item_id*; a DELETE of its slot closes it (``close_mailbox``)."""
    request = mailbox.parse_work_item(
        {"item_id": item_id, "title": "t", "acceptance": {"kind": "manual"}}
        | {"decision": "", "conductor_key": CONDUCTOR}
    )
    mailbox.open_mailbox(request, PEER_SLOT)

    def _delete(method: str, path: str, body: Any) -> None:
        if method == "DELETE" and path == _DELETE:
            mailbox.close_mailbox(PEER_SLOT)

    _peer_answers(peer, _delete)


async def _done_and_read(peer: StubCrew, *, running: bool) -> None:
    peer.report("done", "pushed", "2026-11-18T12:00:00+00:00")
    await _read(peer)
    peer.slots = [{"key": PEER_SLOT, "running": running}]


async def _finish(peer: StubCrew, item_id: str, state: str) -> None:
    """A patrol wake closes the item: accepted after a pass verdict, or *state*."""
    if state == "accepted":
        status, body = await _record_via(
            peer, {"action": "verdict", "item_id": item_id, "verdict": "pass"}
        )
        assert status == 200, body
    status, body = await _record_via(peer, {"action": "close", "item_id": item_id, "state": state})
    assert status == 200, body
    await _closes_done()


def _rewrite(item_id: str, **fields: Any) -> None:
    """Set *fields* on the item's stored record, as the store writes a record."""
    path = work_ledger.item_path(CONDUCTOR, item_id)
    record = json.loads(path.read_text(encoding="utf-8"))
    _write_record(path, record | fields)


async def _left_bound(peer: StubCrew, monkeypatch, item_id: str, how: str) -> None:
    """Close *item_id* accepted with no ``retired`` entry behind it, as *how* leaves it."""
    with monkeypatch.context() as m:
        if how == "retire_not_recorded":
            m.setattr(remote_ingest, "_record_retire", AsyncMock(return_value=None))
        else:  # the hub stopped between the close and its close step
            m.setattr(remote_ingest, "close_remote_item", AsyncMock(return_value=None))
        await _finish(peer, item_id, "accepted")
    item = _item(item_id)
    assert item.is_terminal and item.worker_session_key == PEER_SLOT and not item.retired_bindings
    _restart()
    if how == "retire_not_recorded":  # this process closed it, past the grace
        _rewrite(item_id, closed_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    else:  # a hub back at once, well inside the grace
        peer.started = datetime.now(timezone.utc).timestamp() + 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("how", ["retire_not_recorded", "restart_before_retire", "crew_down"])
def test_a_closed_item_left_bound_is_retired_and_freed_by_the_next_sweep(
    recorded, peer, wake_turn, monkeypatch, how
):
    async def go() -> None:
        item_id = await _remote_item(peer)
        _crew_copy(peer, item_id)
        await _done_and_read(peer, running=False)
        await _left_bound(peer, monkeypatch, item_id, how)
        assert mailbox.open_mailbox_workers() == 1
        assert work_ledger.boards_with_pending_close() == [CONDUCTOR]
        if how == "crew_down":  # found while its crew is down: left as it is until it is back
            peer.state = "disconnected"
            await _sweep(peer)
            assert not _item(item_id).retired_bindings and _deletes(peer) == []
            peer.state = "connected"
        await _sweep(peer)
        assert _deletes(peer) == [_DELETE]
        entry = _entry(item_id)
        assert entry["reason"] == "item_closed" and entry["state"] == "destroyed"
        kinds = [e.kind for e in work_ledger.read_events(CONDUCTOR, item_id)]
        assert kinds[-3:] == ["close", "retire", "destroy"]
        assert mailbox.open_mailbox_workers() == 0
        assert work_ledger.boards_with_pending_close() == []

    asyncio.run(go())


def test_a_left_bound_item_of_a_crew_removed_from_this_hub_is_left_as_it_was(
    recorded, peer, wake_turn, monkeypatch
):
    async def go() -> None:
        item_id = await _remote_item(peer)
        await _done_and_read(peer, running=False)
        await _left_bound(peer, monkeypatch, item_id, "restart_before_retire")
        # A removed crew has no tunnel, so its manager reads no status for it.
        monkeypatch.setattr(peer, "status", lambda instance_id: None)
        await _sweep(peer)
        item = _item(item_id)
        assert item.worker_session_key == PEER_SLOT and not item.retired_bindings
        assert _deletes(peer) == []
        assert "close_pending" not in _row(await _read(peer, "compact=true"), item_id)

    asyncio.run(go())


def test_a_left_bound_retire_the_store_refuses_is_tried_again_an_hour_later(
    recorded, peer, wake_turn, monkeypatch
):
    async def go() -> None:
        item_id = await _remote_item(peer)
        await _done_and_read(peer, running=False)
        await _left_bound(peer, monkeypatch, item_id, "restart_before_retire")
        old = [f"chat-78-17930000{i:02d}" for i in range(work_ledger.MAX_RETIRED_BINDINGS)]
        entry = {"worker_instance_id": CREW, "state": "retired", "reason": "item_closed"}
        _rewrite(item_id, retired_bindings=[entry | {"worker_session_key": s} for s in old])
        peer.slots = [{"key": s, "running": s != PEER_SLOT} for s in [PEER_SLOT, *old]]
        tried = AsyncMock(side_effect=remote_ingest._record_retire)
        monkeypatch.setattr(remote_ingest, "_record_retire", tried)
        await _sweep(peer)
        await _sweep(peer)
        # Refused once (``retired_history_full``, the older eight still in a turn).
        assert tried.await_count == 1 and _item(item_id).worker_session_key == PEER_SLOT
        pair = {"worker_session_key": old[0], "worker_instance_id": CREW}
        work_ledger.apply_remote_destroy(CONDUCTOR, item_id, **pair)
        peer.clock.now += remote_ingest.CLOSE_RETRY_MAX_SECS  # type: ignore[attr-defined]
        await _sweep(peer)
        assert tried.await_count == 2
        assert _deletes(peer) == [_DELETE]

    asyncio.run(go())


def test_two_sweeps_at_once_retire_a_left_bound_item_once(recorded, peer, wake_turn, monkeypatch):
    async def go() -> None:
        item_id = await _remote_item(peer)
        await _done_and_read(peer, running=False)
        await _left_bound(peer, monkeypatch, item_id, "restart_before_retire")
        await asyncio.gather(_sweep(peer), _sweep(peer))
        kinds = [e.kind for e in work_ledger.read_events(CONDUCTOR, item_id)]
        assert kinds.count("retire") == 1 and kinds.count("destroy") == 1
        assert _deletes(peer) == [_DELETE]

    asyncio.run(go())


@pytest.mark.parametrize("stalled", [False, True])
def test_a_sweep_leaves_a_just_closed_item_to_its_own_close_step(
    recorded, peer, owner_turn, monkeypatch, stalled
):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        # The close is written; the owner turn's close step has not run yet.
        work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        if stalled:  # past the grace: a sweep's own retire starts, then lands second
            _rewrite(item_id, closed_at="2026-11-18T12:00:00+00:00")
        real, entered, stepped = remote_ingest._record_retire, asyncio.Event(), asyncio.Event()

        async def _held(*a: Any, **k: Any) -> Any:
            if a[3:] == (remote_ingest.CLOSE_BY_WAKE,):
                entered.set()
                await stepped.wait()
            return await real(*a, **k)

        monkeypatch.setattr(remote_ingest, "_record_retire", _held)
        sweep = asyncio.ensure_future(_sweep(peer))
        await (async_wait_until(entered.is_set) if stalled else sweep)
        assert entered.is_set() is stalled
        assert not _item(item_id).retired_bindings
        await remote_ingest.close_remote_item(_state(peer), CONDUCTOR, item_id, owner_turn=True)
        await _closes_done()
        stepped.set()
        await sweep
        assert _entry(item_id)["reason"] == "owner_closed"
        assert _deletes(peer) == [_DELETE]

    asyncio.run(go())


def test_a_held_left_bound_retire_never_holds_back_a_close_ready_on_its_board(
    recorded, peer, wake_turn, monkeypatch
):
    old = "chat-78-1793000000"

    async def go() -> None:
        item_id = await _remote_item(peer)
        await _done_and_read(peer, running=False)
        await _left_bound(peer, monkeypatch, item_id, "restart_before_retire")
        # A slot retired while the item was open, whose close may start at once.
        entry = {"worker_session_key": old, "worker_instance_id": CREW, "state": "retired"}
        _rewrite(item_id, retired_bindings=[entry | {"reason": "crew_unreachable"}])
        peer.slots = [{"key": s, "running": False} for s in (PEER_SLOT, old)]
        entered, release = asyncio.Event(), asyncio.Event()

        async def _held(*a: Any, **k: Any) -> None:
            entered.set()
            await release.wait()

        monkeypatch.setattr(remote_ingest, "_record_retire", _held)
        state = _state(peer)
        state.start_time = peer.started  # type: ignore[attr-defined]
        sweep = asyncio.ensure_future(remote_puller.sweep_closes(state))
        try:
            await await_until(entered, what="the sweep's own retire started")
            sweep.cancel()  # as the sweep's time limit cuts it off inside that retire
            with contextlib.suppress(asyncio.CancelledError):
                await sweep
        finally:
            release.set()
        await _closes_done()
        assert _deletes(peer) == [f"api/chat/slots/{old}"]
        assert _entry(item_id)["state"] == "destroyed"
        assert _item(item_id).worker_session_key == PEER_SLOT

    asyncio.run(go())


def _board_left_bound_to(key: str, crew: str) -> None:
    """A board whose one item closed long ago, still bound to *crew*, with no retire."""
    directory = work_ledger.conductor_dir(key)
    (directory / "items").mkdir(parents=True)
    _write_record(directory / "conductor.json", ConductorRecord(slot_key=key).to_dict())
    with conductor_lock(key):  # the lock file a store's writers refuse without
        pass
    item = WorkItem(
        item_id="it_00000001",
        title="t",
        state="abandoned",
        created_at="2026-11-18T11:00:00+00:00",
        closed_at="2026-11-18T12:00:00+00:00",
        worker_session_key="chat-1-1793000000",
        worker_instance_id=crew,
    )
    _write_record(directory / "items" / f"{item.item_id}.json", item.to_dict())


@pytest.mark.parametrize("gone", ["removed", "down"])
def test_a_board_that_can_close_nothing_now_takes_no_place_in_the_sweep(
    recorded, peer, owner_turn, monkeypatch, gone
):
    first = "chat-1-left-bound"  # sorts before CONDUCTOR

    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.state = "disconnected"
        await _close(peer, item_id)
        assert _entry(item_id)["state"] == "retired"
        _restart()
        peer.state = "connected"
        _board_left_bound_to(first, "inst-gone")
        # A removed crew has no tunnel, so no status; a crew that is down reads so.
        down = SimpleNamespace(state=SimpleNamespace(value="disconnected"))
        unreachable = None if gone == "removed" else down
        crew_status = peer.status
        monkeypatch.setattr(peer, "status", lambda i: crew_status(i) if i == CREW else unreachable)
        monkeypatch.setattr(remote_puller, "MAX_CLOSE_BOARDS_PER_SWEEP", 1)
        monkeypatch.setattr(remote_puller, "_close_cursor", 0)
        assert work_ledger.boards_with_pending_close() == [first, CONDUCTOR]
        state = _state(peer)
        state.start_time = 0.0
        assert await remote_puller.sweep_closes(state) == [CONDUCTOR]
        await _closes_done()
        assert _deletes(peer) == [_DELETE]
        assert _entry(item_id)["state"] == "destroyed"

    asyncio.run(go())


def test_a_sweep_keeps_no_earlier_board_items_while_it_retires(recorded, peer, monkeypatch):
    boards = ["chat-1-left-bound", "chat-2-left-bound"]
    listed: dict[str, list[weakref.ref[WorkItem]]] = {}
    alive: list[int] = []
    real_list, real_retire = work_ledger.list_work_items, remote_ingest._record_retire

    def _list(board: str) -> list[WorkItem]:
        items = real_list(board)
        if board not in listed:  # the sweep's own read; a landed close lists the board again
            listed[board] = [weakref.ref(item) for item in items]
        return items

    async def _retire(*a: Any, **k: Any) -> Any:
        gc.collect()
        alive.append(sum(ref() is not None for ref in listed.get(boards[0], [])))
        return await real_retire(*a, **k)

    async def go() -> None:
        for board in boards:
            _board_left_bound_to(board, CREW)
        monkeypatch.setattr(work_ledger, "list_work_items", _list)
        monkeypatch.setattr(remote_ingest, "_record_retire", _retire)
        await _sweep(peer)
        assert listed.get(boards[0])
        # The first retire lands and frees its slot's hour, so the second board's starts too.
        assert alive == [0, 0]

    asyncio.run(go())


def test_a_left_bound_try_is_forgotten_after_its_hour(recorded, peer, owner_turn, monkeypatch):
    async def go() -> None:
        item_id = await _remote_item(peer)
        peer.slots = [{"key": PEER_SLOT, "running": True}]
        work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        _rewrite(item_id, closed_at="2026-11-18T12:00:00+00:00")
        real, entered, stepped = remote_ingest._record_retire, asyncio.Event(), asyncio.Event()

        async def _held(*a: Any, **k: Any) -> Any:
            if a[3:] == (remote_ingest.CLOSE_BY_WAKE,):
                entered.set()
                await stepped.wait()
            return await real(*a, **k)

        monkeypatch.setattr(remote_ingest, "_record_retire", _held)
        sweep = asyncio.ensure_future(_sweep(peer))
        await async_wait_until(entered.is_set)
        # The close's own step retires the binding first, so the sweep's try is refused.
        await remote_ingest.close_remote_item(_state(peer), CONDUCTOR, item_id, owner_turn=True)
        await _closes_done()
        stepped.set()
        await sweep
        key = (CREW, PEER_SLOT)
        assert key in remote_puller._LEFT_BOUND_DUE
        assert work_ledger.boards_with_pending_close() == []
        peer.clock.now += remote_ingest.CLOSE_RETRY_MAX_SECS  # type: ignore[attr-defined]
        await _sweep(peer)
        assert key not in remote_puller._LEFT_BOUND_DUE

    asyncio.run(go())
