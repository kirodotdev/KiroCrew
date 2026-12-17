"""A batch start tries a refused-and-undone write again and names every start it could not finish.

Covers ``work_dispatch_batch._start_one`` and ``fabric_work_ledger_conductor._record_retrying``:
a write main refused as ``crew_log_unrecorded`` with "has been undone" is repeated (5 tries, the
bind only after reading that it did not land), "could not be undone" and every other refusal
is not, a stop ends the waits at once, and an item whose start failed carries why: on the
board by its decide, else in the gateway's memory for ``retry_unbound``'s reply.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from pace_helpers import instant_pace
from test_batch_restart_resume import _Gateway, _items, _stored_batch
from work_ledger_helpers import CONDUCTOR

from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import setup_failure_report
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_ledger as routes

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home

UNDONE = {
    "ok": False,
    "error": "the write was not recorded and has been undone; retry it",
    "code": "crew_log_unrecorded",
}
STUCK = {
    "ok": False,
    "error": "the write was not recorded and could not be undone; read the board before retrying",
    "code": "crew_log_unrecorded",
}
BOUND = {"ok": False, "error": "item is already bound", "code": "already_bound"}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch):
    instant_pace(_floor_monkeypatch)
    shutdown_event.clear()
    batch.STARTS.failed.clear()
    yield
    shutdown_event.clear()
    batch.STARTS.failed.clear()


class _Board:
    """The conductor's writes through the real retry: each try answers from a plan.

    A plan step is ``"ok"`` (the ledger write lands), ``"lost"`` (it lands, and the answer
    is still the undone refusal), or a refusal body. The plan's end answers ``"ok"``.
    """

    def __init__(self, monkeypatch, **plans: list[Any]) -> None:
        self.plans = plans
        self.tries: list[dict[str, Any]] = []
        self.landed: list[dict[str, Any]] = []
        self.sleeps: list[float] = []
        self.on_sleep: Any = None
        monkeypatch.setattr(fabric, "_batch_record", self.record)
        monkeypatch.setattr(batch, "_sleep", self.sleep, raising=False)
        self.write, self.bind = fabric._batch_writers(SimpleNamespace(), CONDUCTOR)

    async def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        if self.on_sleep is not None:
            self.on_sleep()

    async def record(self, state, key, body, **_kw) -> tuple[int, dict[str, Any]]:
        self.tries.append(body)
        plan = self.plans.get(body["action"]) or []
        step = plan.pop(0) if plan else "ok"
        if step in ("ok", "lost"):
            fields = {k: v for k, v in body.items() if k != "action"}
            wl.apply_conductor_action(CONDUCTOR, body["action"], **fields)
            self.landed.append(body)
            return (200, {}) if step == "ok" else (503, dict(UNDONE))
        return 503, dict(step)

    def of(self, action: str, *, landed: bool = False) -> list[dict[str, Any]]:
        return [b for b in (self.landed if landed else self.tries) if b["action"] == action]


def _item(item_id: str):
    return wl.read_work_item(CONDUCTOR, item_id)


def _start(gateway: _Gateway, board: _Board, ids: list[str]) -> None:
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)
    batch.STARTS.add(CONDUCTOR, ids)
    asyncio.run(
        batch.start_items(
            SimpleNamespace(),
            CONDUCTOR,
            {},
            [(i, {"title": "w", "seed": "go"}) for i in ids],
            fence=None,
            write=board.write,
            bind=board.bind,
        )
    )


def test_a_refused_bind_is_tried_again_until_it_lands(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE, UNDONE]
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 3 and len(board.of("bind", landed=True)) == 1
    assert _item(item).worker_session_key and len(gateway.sent) == 1
    assert board.of("decide") == [] and gateway.closed == []
    assert sum(board.sleeps) == 1.5  # 0.5 s then 1 s, in slices


def test_a_bind_that_landed_is_not_bound_or_sent_twice(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = ["lost"]  # written, then answered as refused
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1 and len(board.of("bind", landed=True)) == 1
    assert _item(item).worker_session_key and len(gateway.sent) == 1
    assert board.of("decide") == []


def test_an_item_that_cannot_be_bound_names_why_and_its_session_is_closed(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 5 and sum(board.sleeps) == 7.5
    assert gateway.sent == [] and gateway.closed == ["chat-100-w"]
    assert not _item(item).worker_session_key
    assert "stopped at step bind" in _item(item).decision
    assert batch.STARTS.failed == {}  # the board has the reason


def test_a_bind_that_could_not_be_undone_is_tried_once_and_reported(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [STUCK] * 9
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1 and board.sleeps == []
    assert "could not be undone" in _item(item).decision and gateway.sent == []


def test_another_code_is_not_tried_again(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [{"ok": False, "error": "has been undone", "code": "ledger_busy"}]
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1 and "has been undone" in _item(item).decision


def test_a_stop_during_the_wait_ends_the_tries_at_once(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9
    board.on_sleep = shutdown_event.set
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1 and board.sleeps == [0.25]


def test_a_bind_landing_on_the_last_try_is_kept(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 4
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 5 and len(gateway.sent) == 1 and gateway.closed == []
    assert _item(item).worker_session_key and not _item(item).decision


def test_an_item_bound_to_another_worker_is_refused_not_adopted(monkeypatch) -> None:
    _Gateway(monkeypatch)
    board = _Board(monkeypatch)
    (item,) = _items(1)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-9-x")
    board.plans["bind"] = [BOUND]
    refusal = asyncio.run(board.bind(item, "chat-100-w"))
    assert refusal == BOUND["error"] and len(board.of("bind")) == 1 and board.sleeps == []
    assert _item(item).worker_session_key == "chat-9-x"
    board.plans["bind"] = [BOUND]  # and bound to this worker already: it landed
    assert asyncio.run(board.bind(item, "chat-9-x")) == ""


def test_a_close_that_fails_after_the_last_try_is_named(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9

    async def broken(*_a, **_k) -> None:
        raise RuntimeError("gone")

    monkeypatch.setattr(sc, "close_target", broken)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "chat-100-w could not be closed" in _item(item).decision


def test_two_batches_of_one_conductor_bind_and_seed_each_item_once(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = ["lost", UNDONE, "lost", UNDONE]
    first, second = _items(2), _items(2)
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)

    async def both() -> None:
        await asyncio.gather(
            *(
                batch.start_items(
                    SimpleNamespace(),
                    CONDUCTOR,
                    {},
                    [(i, {"title": "w", "seed": "go"}) for i in ids],
                    fence=None,
                    write=board.write,
                    bind=board.bind,
                )
                for ids in (first, second)
            )
        )

    asyncio.run(both())
    assert all(_item(i).worker_session_key for i in (*first, *second))
    assert len(gateway.sent) == 4 and len(board.of("bind", landed=True)) == 4


# -- every decide on the start path leaves a reason --------------------------------


def _refuse_decides(board: _Board) -> None:
    board.plans["decide"] = [UNDONE] * 99


def _reason(item: str) -> str:
    return batch.STARTS.failed.get(CONDUCTOR, {}).get(item, "")


def test_a_refused_decide_after_a_refused_bind_keeps_the_reason(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9
    _refuse_decides(board)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "stopped at step bind" in _reason(item) and not _item(item).decision


def test_a_refused_decide_after_a_failed_create_keeps_the_reason(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    _refuse_decides(board)

    async def refused(*_a, **_k) -> dict:
        raise sc.SessionControlError("no room", code="x", status=409)

    monkeypatch.setattr(sc, "create_session", refused)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "session_create" in _reason(item)


def test_a_refused_decide_after_a_reply_with_no_session_keeps_the_reason(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    _refuse_decides(board)

    async def nameless(*_a, **_k) -> dict:
        return {}

    monkeypatch.setattr(sc, "create_session", nameless)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "the reply named no session" in _reason(item)


def test_a_refused_decide_after_an_internal_error_keeps_the_reason(monkeypatch) -> None:
    from kiro_crew import cpu_lane

    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    _refuse_decides(board)

    async def broken() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(cpu_lane, "pace_background_start", broken)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "an internal error" in _reason(item)


def test_a_bound_item_whose_seed_and_report_both_fail_ends_with_a_reason(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)

    async def unsent(*_a, **_k) -> None:
        raise RuntimeError("no engine")

    async def unreported(*_a, **_k) -> str:
        return ""  # the report did not land

    monkeypatch.setattr(sc, "send_to_target", unsent)
    monkeypatch.setattr(setup_failure_report, "record_setup_failure", unreported)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert _item(item).worker_session_key and "seed was not delivered" in _item(item).decision
    board2 = _Board(monkeypatch)
    _refuse_decides(board2)
    (other,) = _items(1)
    _start(gateway, board2, [other])
    assert "seed was not delivered" in _reason(other)


def test_a_spent_start_whose_decide_is_refused_shows_in_the_retry_reply(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    _refuse_decides(board)
    (item,) = _items(1)
    _stored_batch([item])
    batch.note_start(wl.conductor_dir(CONDUCTOR), item)
    monkeypatch.setattr(fabric, "_batch_writers", lambda *a, **k: (board.write, board.bind))
    asyncio.run(
        fabric.retry_unbound_as(SimpleNamespace(), CONDUCTOR, None, "restart", max_starts=1)
    )
    assert _reason(item)
    assert gateway.created == []


def _retry_reply(monkeypatch, key: str = CONDUCTOR, retried: Any = None) -> dict:
    """``retry_unbound``'s reply as *key*; *retried* is what the retry queues (none)."""
    from kiro_crew import conductor_patrol

    async def caller(request, op):
        return key, None

    async def body(request):
        return {"retry_unbound": True}, None

    async def nobody(request, state):
        return ""

    async def queue(state, k, *_a, **_k):
        ids = list(retried or [])
        batch.STARTS.add(k, ids)  # what the real retry does to the ids it queues
        return len(ids), 0

    monkeypatch.setattr(routes, "_caller_key", caller)
    monkeypatch.setattr(routes, "_json_object", body)
    monkeypatch.setattr(routes, "_code_channel_caller", lambda request: False)
    monkeypatch.setattr(conductor_patrol, "attested_caller_slot", nobody)
    monkeypatch.setattr(batch, "scope_fence", lambda k: (None, ""))
    monkeypatch.setattr(fabric, "retry_unbound_as", queue)
    wl.ensure_conductor(key, goal="drive the fleet")
    request = SimpleNamespace(app={"state": SimpleNamespace()})
    return json.loads(asyncio.run(fabric.api_work_dispatch_batch(request)).text)


def test_the_retry_reply_names_the_unfinished_items(monkeypatch) -> None:
    assert _retry_reply(monkeypatch) == {"retried": 0, "queued_before": 0}  # nothing new
    batch.STARTS.failed[CONDUCTOR] = {"it_a": "stopped at step bind", "it_b": "no session"}
    got = _retry_reply(monkeypatch, retried=["it_a"])
    # (a) retried by this call and (b) not: both reasons, read before the queue drops it_a
    assert got["unfinished"] == {"it_a": "stopped at step bind", "it_b": "no session"}
    assert got["unfinished_total"] == 2
    assert _retry_reply(monkeypatch)["unfinished"] == {"it_b": "no session"}


def test_one_conductor_never_reads_anothers_reasons(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    batch.STARTS.failed["chat-2-other"] = {"it_o": "theirs"}
    assert "unfinished" not in _retry_reply(monkeypatch)
    item = _items(1)[0]
    batch.STARTS.failed[CONDUCTOR] = {item: "ours"}
    page = _summary(read)
    assert page["unfinished"] == {item: "ours"}
    assert _retry_reply(monkeypatch, key="chat-2-other")["unfinished"] == {"it_o": "theirs"}


def _summary(read: Any) -> dict:
    items = wl.list_work_items(CONDUCTOR)
    record = wl.read_conductor(CONDUCTOR)
    return read.summary_page(SimpleNamespace(), CONDUCTOR, record, items, [], [], {}, {})


def test_the_summary_names_kept_reasons_bounded_and_fitted(monkeypatch) -> None:
    from kiro_crew import work_board_summary
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    ids = _items(3)
    before = _summary(read)
    assert "unfinished" not in before and "unfinished_total" not in before  # none kept
    many = {f"it_{n:05d}": "x" * 2000 for n in range(1000)}
    batch.STARTS.failed[CONDUCTOR] = dict(many)
    reply = batch.unfinished(CONDUCTOR)
    assert reply["unfinished_total"] == 1000 and len(reply["unfinished"]) == 20
    assert {len(v) for v in reply["unfinished"].values()} == {300}
    batch.STARTS.failed[CONDUCTOR] = {i: "x" * 2000 for i in ids} | many
    page = _summary(read)  # the board has 3 of them: the other 1000 name no open item
    assert page["unfinished_total"] == 3
    batch.STARTS.failed[CONDUCTOR] = dict(many)
    doc = before | batch.unfinished(CONDUCTOR) | {"read_budget": KAS_SKILL_READ_CAPACITY}
    text = work_board_summary.fit_summary(doc)
    assert len(text) <= KAS_SKILL_READ_CAPACITY and '"unfinished_total": 1000' in text


def test_a_kept_reason_ends_when_its_item_is_bound_or_closed(monkeypatch) -> None:
    _Gateway(monkeypatch)
    board = _Board(monkeypatch)
    bound, closed = _items(2)
    batch.STARTS.failed[CONDUCTOR] = {bound: "old", closed: "old"}
    assert asyncio.run(board.bind(bound, "chat-7-w")) == ""
    assert bound not in batch.STARTS.failed[CONDUCTOR]
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=closed, state="abandoned")
    monkeypatch.setattr(fabric, "_batch_writers", lambda *a, **k: (board.write, board.bind))
    asyncio.run(fabric.retry_unbound_as(SimpleNamespace(), CONDUCTOR, None, "retry"))
    assert closed not in batch.STARTS.failed[CONDUCTOR]


# -- main's refusal text -----------------------------------------------------------


def test_main_still_words_the_put_back_refusal_with_the_marker(monkeypatch) -> None:
    """The retry matches this code and text; a reworded refusal on main fails here."""
    monkeypatch.setattr(wl, "current_bytes", lambda snapshot: {})
    monkeypatch.setattr(wl, "restore_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(wl, "cache_dirty", lambda slot: False)
    response = asyncio.run(routes._refuse_unrecorded("k", "op", None, CONDUCTOR, {}))
    body = json.loads(response.text)
    assert response.status == 503 and body["code"] == fabric._UNDONE_CODE
    assert fabric._UNDONE_MARK in body["error"]
    monkeypatch.setattr(wl, "cache_dirty", lambda slot: True)
    stuck = json.loads(asyncio.run(routes._refuse_unrecorded("k", "op", None, CONDUCTOR, {})).text)
    assert fabric._UNDONE_MARK not in stuck["error"]
