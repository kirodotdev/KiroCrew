"""Every failure on a batch start leaves its item started or startable, and says so.

Covers ``work_dispatch_batch._start_one``, ``restart_unstarted`` and the dispatch route
(``fabric_work_ledger_conductor``): after a failure at any step an item is either
unbound and picked by ``retry_unbound`` with a decide that names the step, or bound to
an open worker that was sent its seed. No session made for it is left open unnamed.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_batch_restart_resume import _admit, _Gateway, _items, _live, _stored_batch, _Writes
from test_batch_start_retry import STUCK, _Board, _item, _start
from work_ledger_helpers import CONDUCTOR

from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
from kiro_crew.dashboard.handlers import work_ledger as routes

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch):
    shutdown_event.clear()
    batch.STARTS.failed.clear()
    batch.STARTS._queued.clear()
    yield
    shutdown_event.clear()
    batch.STARTS.failed.clear()
    batch.STARTS._queued.clear()


def _retried(item_id: str) -> bool:
    """Whether the conductor's ``retry_unbound`` would start *item_id* now."""
    todo, _ = asyncio.run(fabric.retry_unbound_as(None, CONDUCTOR, None, "t", dry_run=True))
    return todo == 1 and not _item(item_id).worker_session_key


def _state(gateway: _Gateway, item_id: str) -> str:
    """``"1"`` (unbound, retried, a decide or kept reason), ``"2"`` (bound, open, seeded)."""
    item = _item(item_id)
    if item.worker_session_key:
        worker = item.worker_session_key
        ok = worker not in gateway.closed and worker in gateway.sent
        return "2" if ok else f"NEITHER bound to {worker}"
    made = [f"chat-{100 + n}-w" for n in range(len(gateway.created))]
    why = item.decision or batch.STARTS.failed.get(CONDUCTOR, {}).get(item_id, "")
    untold = [w for w in made if w not in gateway.closed and w not in why]
    if _retried(item_id) and why and not untold:
        return "1"
    return f"NEITHER unbound: reason={why!r} untold={untold}"


def _raise(exc: BaseException):
    async def raised(*_a: Any, **_k: Any):
        raise exc

    return raised


def test_a_start_whose_made_session_the_restart_could_not_read_opens_no_second(
    monkeypatch,
) -> None:
    """Its chat is still open and on disk: it is read again, bound and seeded."""
    from kiro_crew.dashboard import owed_tabs, worker_orphans

    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    monkeypatch.setattr(worker_orphans, "_never_seeded", lambda slot: True)
    state = SimpleNamespace(_slots={}, unrestored_slot_keys={"chat-7-w"})

    async def again(_state: Any, key: str, _timeout: float) -> str:
        state._slots[key] = SimpleNamespace(key=key)
        return owed_tabs.BUILT

    monkeypatch.setattr(owed_tabs, "wait_for_tab", again)
    (item,) = _items(1)
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)
    batch.STARTS.add(CONDUCTOR, [item])
    spec = {"title": "w", "seed": "go", batch.MADE_FIELD: "chat-7-w"}
    asyncio.run(
        batch.start_items(
            state,
            CONDUCTOR,
            {},
            [(item, spec)],
            fence=None,
            write=board.write,
            bind=board.bind,
        )
    )
    assert gateway.created == [] and gateway.sent == ["chat-7-w"]
    assert _item(item).worker_session_key == "chat-7-w"


def test_a_start_that_cannot_be_recorded_names_it_and_stays_startable(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])
    monkeypatch.setattr(fabric, "batch_note_start", lambda key, item_id: False)
    _start(gateway, board, [item])
    assert gateway.created == [] and "step note_start" in _item(item).decision
    assert _state(gateway, item) == "1"


def test_a_bind_that_raises_closes_its_session_and_says_why(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])

    async def broken(item_id: str, worker: str) -> str:
        raise OSError("the board volume answered EIO")

    board.bind = broken
    _start(gateway, board, [item])
    assert _state(gateway, item) == "1"
    assert gateway.closed == ["chat-100-w"] and "step bind" in _item(item).decision


def test_a_stop_whose_close_fails_names_the_session_left_open(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])
    gateway.on_create = shutdown_event.set
    monkeypatch.setattr(sc, "close_target", _raise(RuntimeError("stopping")))
    _start(gateway, board, [item])
    shutdown_event.clear()
    assert "chat-100-w" in _item(item).decision
    assert _state(gateway, item) == "1"


#: Each step a start can fail at, as a change to the gateway or the board.
_FAILURES = {
    "note_start": lambda mp, g, b: mp.setattr(fabric, "batch_note_start", lambda k, i: False),
    "item_unreadable": lambda mp, g, b: _unreadable_once(mp),
    "create_raises": lambda mp, g, b: mp.setattr(sc, "create_session", _raise(OSError("eio"))),
    "create_no_target": lambda mp, g, b: mp.setattr(sc, "create_session", _no_target),
    "bind_refused": lambda mp, g, b: b.plans.update(bind=[{"ok": False, "code": "x"}] * 9),
    "bind_raises": lambda mp, g, b: setattr(b, "bind", _raise(OSError("eio"))),
    "bind_close_fails": lambda mp, g, b: (
        b.plans.update(bind=[{"ok": False, "code": "x"}]),
        mp.setattr(sc, "close_target", _raise(RuntimeError("no"))),
    ),
}


def _unreadable_once(mp) -> None:
    """The start's own read of its item meets an I/O fault; every later read is fine."""
    real, left = wl.read_work_item, [1]

    def read(*args: Any, strict: bool = False, **kw: Any) -> Any:
        if left[0]:
            left[0] = 0
            if strict:
                raise OSError("eio")
            return None
        return real(*args, strict=strict, **kw)

    mp.setattr(wl, "read_work_item", read)


async def _no_target(*_a: Any, **_k: Any) -> dict:
    return {}


@pytest.mark.parametrize("failure", sorted(_FAILURES))
@pytest.mark.parametrize("decides", ["kept", "refused"])
def test_every_failure_leaves_the_item_started_or_startable_with_its_reason(
    monkeypatch, failure, decides
) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])
    if decides == "refused":
        board.plans["decide"] = [{"ok": False, "error": "board full", "code": "x"}] * 9
    _FAILURES[failure](monkeypatch, gateway, board)
    _start(gateway, board, [item])
    assert _state(gateway, item) in ("1", "2"), (failure, _state(gateway, item))


def test_a_restart_the_tool_gate_refuses_says_so_on_each_item_once(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    _admit(monkeypatch, writes)

    async def refused(state, slot, sk, *, answers=None) -> str:
        return "needs a person"

    async def decide_for_real(action: str, fields: dict) -> str:
        writes.writes.append((action, fields))
        await asyncio.to_thread(wl.apply_conductor_action, CONDUCTOR, action, **fields)
        return ""

    writes.write = decide_for_real  # type: ignore[method-assign]
    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: None)
    for _ in range(2):
        assert asyncio.run(batch.restart_unstarted(_live(CONDUCTOR))) == 0
    assert gateway.created == [] and [a for a, _f in writes.writes] == ["decide", "decide"]
    for item_id in ids:
        assert "needs a person" in _item(item_id).decision
        assert "retry_unbound=true" in _item(item_id).decision


def test_a_restart_the_fence_refuses_says_so_on_the_item(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    _stored_batch([item])
    _admit(monkeypatch, writes)
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, "member_scope_denied"))
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: None)
    asyncio.run(batch.restart_unstarted(_live(CONDUCTOR)))
    assert gateway.created == []
    ((action, fields),) = writes.writes
    assert action == "decide" and "member_scope_denied" in fields["decision"]


def _dispatch(monkeypatch, commit: Any = None, store: Any = None) -> tuple[dict, list[Any]]:
    """POST /api/work-ledger/dispatch of 3 items, *commit* writing each to the store."""
    from unittest.mock import AsyncMock, MagicMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    async def recognized(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(
        routes, "caller_admission_with_route", lambda state, sk: ("", None, None, False)
    )
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    monkeypatch.setattr(fabric, "on_work_recorded_together", lambda unit, entries: True)
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    spawned: list[Any] = []
    monkeypatch.setattr(
        batch, "spawn", lambda coro, *_a, **_k: (spawned.append(coro), coro.close())
    )
    if commit is not None:
        monkeypatch.setattr(wl, "_commit_item_locked", commit)
    if store is not None:
        monkeypatch.setattr(batch, "store_specs", store)
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    app = web.Application()
    app["state"] = MagicMock(_slots={}, get_slot=MagicMock(return_value=None))
    req = make_mocked_request(
        "POST", "/api/work-ledger/dispatch", app=app, headers={"X-Session-Key": CONDUCTOR}
    )
    req["internal_auth"] = True
    body = {
        "title": "w {{n}}",
        "acceptance": {"kind": "human_approval"},
        "agent": "kirocrew-worker",
        "seed": "do {{n}}",
        "items": [{"n": "1"}, {"n": "2"}, {"n": "3"}],
    }
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    reply = asyncio.run(fabric.api_work_dispatch_batch(req))
    return {"status": reply.status, **json.loads(reply.text)}, spawned


def _commit_of_w2(handler: Any):
    """The store's item write, with *handler* in its place for the item "w 2"."""
    real = wl._commit_item_locked

    def commit(key, item, *args, **kw):
        return (handler if item.title == "w 2" else real)(key, item, *args, **kw)

    return commit


def _stored_ids() -> set[str]:
    return set(batch.stored_specs(wl.conductor_dir(CONDUCTOR)))


def test_a_create_that_landed_but_was_answered_refused_is_counted_and_kept(monkeypatch) -> None:
    """The log takes none of them, and "w 2" cannot be taken back: it is on the board."""
    undo, asked = wl.restore_snapshot, []

    def restore(key, snapshot, **kw):
        asked.append(kw["created_item"])
        if wl.read_work_item(key, kw["created_item"]).title == "w 2":
            raise OSError("eio")
        undo(key, snapshot, **kw)

    monkeypatch.setattr(wl, "restore_snapshot", restore)
    with monkeypatch.context() as patch:
        real = fabric.record_rows

        async def unrecorded(*args):
            patch.setattr(fabric, "on_work_recorded_together", lambda unit, entries: False)
            await real(*args)

        patch.setattr(creates, "record_rows", unrecorded)
        reply, _spawned = _dispatch(monkeypatch)
    (item,) = wl.list_work_items(CONDUCTOR)
    assert item.title == "w 2" and len(asked) == 3
    assert (reply["created"], reply["not_created_total"]) == (1, 2), reply
    assert reply["first_item_id"] == item.item_id
    assert {row["code"] for row in reply["not_created"]} == {"crew_log_unrecorded"}
    assert _stored_ids() == set(batch.queued_item_ids(CONDUCTOR)) == {item.item_id}


def test_a_create_that_raises_is_named_not_a_500(monkeypatch) -> None:
    def full(*_a: Any, **_k: Any):
        raise OSError("eio")

    reply, _spawned = _dispatch(monkeypatch, _commit_of_w2(full))
    assert reply["status"] == 200 and reply["created"] == 2, reply
    (refused,) = reply["not_created"]
    assert (refused["index"], refused["code"]) == (1, "ledger_write_failed")


def test_a_failed_trim_of_the_stored_plan_still_queues_the_created_items(monkeypatch) -> None:
    real_store, calls = batch.store_specs, []

    def store(board, batch_id, template, specs):
        calls.append(len(specs))
        if len(calls) == 2:
            raise OSError("the board volume is full")
        real_store(board, batch_id, template, specs)

    def refused(*_a: Any, **_k: Any):
        raise RuntimeError("refused")

    reply, spawned = _dispatch(monkeypatch, _commit_of_w2(refused), store=store)
    assert reply["status"] == 200 and reply["created"] == 2 and calls == [3, 2], reply
    assert len(spawned) == 1 and len(batch.queued_item_ids(CONDUCTOR)) == 2


def test_the_restart_pass_uses_the_configured_start_limit(monkeypatch) -> None:
    from kiro_crew.dashboard import worker_recovery as wr

    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    _stored_batch([item])
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    path.write_text(f"{item}\n" * 2, encoding="utf-8")
    monkeypatch.setattr(wr, "max_tries", lambda: 2)  # an operator's lower limit
    _admit(monkeypatch, writes)
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: None)
    assert asyncio.run(batch.restart_unstarted(_live(CONDUCTOR))) == 0
    assert gateway.created == []
    ((action, fields),) = writes.writes
    assert action == "decide" and "was started 2 times" in fields["decision"]


def test_a_bound_item_left_without_its_seed_names_the_steps_that_work() -> None:
    """A bound item is never rebound (``already_bound``) and ``retry_unbound`` skips
    it, so "dispatch it again" is no step; the texts name the ones that are."""
    from kiro_crew.dashboard import worker_orphans

    for text in (worker_orphans.UNSEEDED_SUMMARY, worker_orphans.ORPHAN_SUMMARY):
        assert "Dispatch this item again" not in text
        assert "close this item and dispatch a new one" in text
        assert "retry_unbound does not start a bound item" in text
    assert (
        "session_send" in worker_orphans.UNSEEDED_SUMMARY
    )  # its session is open: send it the seed
    assert "session_send" not in worker_orphans.ORPHAN_SUMMARY  # no session to send to


def test_a_create_whose_outcome_cannot_be_read_keeps_its_spec(monkeypatch) -> None:
    """Landed, then raised, and the read-back fails too: not known, so not trimmed."""
    real = wl._commit_item_locked

    def landed_then_raised(*args: Any, **kw: Any):
        real(*args, **kw)
        raise OSError("the answer was lost")

    def unreadable(key: str, item_id: str, *, strict: bool = False) -> bool:
        if strict:  # as the store answers it: a non-strict read reads it as not there
            raise OSError("the board cannot be read")
        return False

    monkeypatch.setattr(fabric, "batch_item_unstarted", unreadable)
    reply, _spawned = _dispatch(monkeypatch, _commit_of_w2(landed_then_raised))
    items = {i.item_id for i in wl.list_work_items(CONDUCTOR)}
    assert len(items) == 3 and items <= _stored_ids(), reply  # no item without its spec
    assert reply["not_created"] == [] and reply["not_created_total"] == 0
    (row,) = reply["not_known"]
    assert row["item_id"] in items and "could not be read" in row["error"]


@pytest.mark.parametrize(
    "why",
    [
        "code channel",
        "channel session",
        "not recognised",
        "restricted",
        "denied",
        "member_scope_denied",
    ],
)
def test_a_restart_refusal_the_conductors_retry_meets_too_names_no_retry(why) -> None:
    text = batch.unstarted_decision(why)
    assert f"({why}); close it." in text and "retry_unbound" not in text
    assert "retry_unbound=true" in batch.unstarted_decision("needs a person")


@pytest.mark.parametrize("caller_folder", ["fld-team", "", "cleared"])
def test_batch_workers_are_filed_in_the_callers_folder(monkeypatch, caller_folder) -> None:
    """As a one-item ``work_dispatch`` is, per the creator-folder decision: the
    caller's own folder, inherited; an unfiled caller's workers open at the top level."""
    from types import SimpleNamespace

    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    asked: list[dict[str, Any]] = []
    made = gateway.create

    async def create(state, **kw):
        asked.append({k: kw.get(k) for k in ("folder_id", "folder_inherited")})
        if caller_folder == "cleared":  # its folder is deleted after the first start
            conductor.folder_id = ""
        return await made(state, **kw)

    monkeypatch.setattr(sc, "create_session", create)
    conductor = SimpleNamespace(
        folder_id="fld-team" if caller_folder == "cleared" else caller_folder
    )
    monkeypatch.setattr(sc, "caller_slot_key", lambda _s, k: "chat-1" if k == CONDUCTOR else "")
    state = SimpleNamespace(get_slot=lambda name: conductor if name == "chat-1" else None)
    ids = _items(2)
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)
    batch.STARTS.add(CONDUCTOR, ids)
    asyncio.run(
        batch.start_items(
            state,
            CONDUCTOR,
            {},
            [(i, {"title": "w", "seed": "go"}) for i in ids],
            fence=None,
            write=board.write,
            bind=board.bind,
        )
    )
    if caller_folder == "cleared":  # read at each create: the second opens unfiled
        filed, unfiled = {"folder_id": "fld-team", "folder_inherited": True}, {
            "folder_id": "",
            "folder_inherited": False,
        }
        assert asked == [filed, unfiled] and len(gateway.created) == 2
        return
    want = {"folder_id": caller_folder, "folder_inherited": bool(caller_folder)}
    assert asked == [want, want]


# -- a bind answered refused, or that raised, is read back before it is undone ---------


def _bind_lands_then(monkeypatch, board, answer: str, *, decides_refused: bool = False):
    """The bind lands on the board, then answers *answer*: STUCK, or an OSError."""
    real = fabric._batch_record

    async def record(state, key, body, **kw):
        if body["action"] == "decide" and decides_refused:
            return 503, {"ok": False, "error": "board full", "code": "x"}
        if body["action"] != "bind":
            return await real(state, key, body, **kw)
        fields = {k: v for k, v in body.items() if k != "action"}
        wl.apply_conductor_action(CONDUCTOR, "bind", **fields)
        if answer == "raised":
            raise OSError("the answer was lost")
        return 503, dict(STUCK)

    monkeypatch.setattr(fabric, "_batch_record", record)


@pytest.mark.parametrize("decides", ["kept", "refused"])
@pytest.mark.parametrize("answer", ["refused", "raised"])
def test_a_bind_that_landed_but_answered_refused_or_raised_is_seeded_once(
    monkeypatch, answer, decides
) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])
    _bind_lands_then(monkeypatch, board, answer, decides_refused=decides == "refused")
    _start(gateway, board, [item])
    assert gateway.closed == [] and gateway.sent == ["chat-100-w"]
    assert len(gateway.created) == 1 and _state(gateway, item) == "2"
    assert not _item(item).decision and CONDUCTOR not in batch.STARTS.failed


def test_a_bind_truly_refused_still_closes_its_session_and_says_why(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [dict(STUCK)]
    (item,) = _items(1)
    _stored_batch([item])
    _start(gateway, board, [item])
    assert gateway.closed == ["chat-100-w"] and gateway.sent == []
    assert "stopped at step bind" in _item(item).decision and _state(gateway, item) == "1"


@pytest.mark.parametrize("decides", ["kept", "refused"])
def test_a_bind_whose_outcome_cannot_be_read_leaves_its_session_open(monkeypatch, decides) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    (item,) = _items(1)
    _stored_batch([item])
    _bind_lands_then(monkeypatch, board, "raised", decides_refused=decides == "refused")
    real_read = wl.read_work_item

    def read(*a: Any, strict: bool = False, **k: Any):
        if strict and gateway.created:  # from the bind on
            raise OSError("the board cannot be read")
        return real_read(*a, **k)

    monkeypatch.setattr(fabric.work_ledger, "read_work_item", read)
    _start(gateway, board, [item])
    assert gateway.closed == [] and gateway.sent == []
    decision = _item(item).decision or batch.STARTS.failed[CONDUCTOR][item]
    assert "could not be read" in decision and "chat-100-w" in decision
