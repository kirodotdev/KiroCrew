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
from unittest.mock import AsyncMock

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
from kiro_crew.dashboard.handlers import _shared as shared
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
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    monkeypatch.setattr(fabric, "retry_unbound_as", queue)
    monkeypatch.setattr(shared, "member_request_scope", AsyncMock(return_value=None))
    wl.ensure_conductor(key, goal="drive the fleet")
    request = SimpleNamespace(app={"state": SimpleNamespace()}, headers={})
    return json.loads(asyncio.run(fabric.api_work_dispatch_batch(request)).text)


def test_the_retry_reply_names_the_unfinished_items(monkeypatch) -> None:
    assert _retry_reply(monkeypatch) == {"retried": 0, "queued_before": 0}  # nothing new
    it_a, it_b = _items(2)
    batch.STARTS.failed[CONDUCTOR] = {it_a: "stopped at step bind", it_b: "no session"}
    got = _retry_reply(monkeypatch, retried=[it_a])
    # (a) retried by this call and (b) not: both reasons, read before the queue drops it_a
    assert got["unfinished"] == {it_a: "stopped at step bind", it_b: "no session"}
    assert got["unfinished_total"] == 2
    assert _retry_reply(monkeypatch)["unfinished"] == {it_b: "no session"}


def test_the_retry_reply_counts_no_purged_items_reason(monkeypatch) -> None:
    (item,) = _items(1)
    batch.STARTS.failed[CONDUCTOR] = {item: "ours", "it_purged0": "gone from the board"}
    got = _retry_reply(monkeypatch)
    assert got["unfinished"] == {item: "ours"} and got["unfinished_total"] == 1


def test_one_conductor_never_reads_anothers_reasons(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    wl.ensure_conductor("chat-2-other", goal="theirs")
    theirs = wl.apply_conductor_action(
        "chat-2-other", "create", title="t", acceptance={"kind": "human_approval"}
    )["item"].item_id
    batch.STARTS.failed["chat-2-other"] = {theirs: "theirs"}
    assert "unfinished" not in _retry_reply(monkeypatch)
    item = _items(1)[0]
    batch.STARTS.failed[CONDUCTOR] = {item: "ours"}
    page = _summary(read)
    assert page["unfinished"] == {item: "ours"}
    assert _retry_reply(monkeypatch, key="chat-2-other")["unfinished"] == {theirs: "theirs"}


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
    assert closed not in batch.STARTS.failed.get(CONDUCTOR, {})


def test_a_stale_snapshot_keeps_a_newer_items_reason(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    _Gateway(monkeypatch)
    board = _Board(monkeypatch)
    _items(1)
    stale, record = wl.list_work_items(CONDUCTOR), wl.read_conductor(CONDUCTOR)
    (new,) = _items(1)  # made and failed after both readers took their snapshot
    batch.STARTS.failed[CONDUCTOR] = {new: "its decide was refused"}
    page = read.summary_page(SimpleNamespace(), CONDUCTOR, record, stale, [], [], {}, {})
    assert "unfinished" not in page  # the reply shows open ids only
    monkeypatch.setattr(fabric, "_batch_writers", lambda *a, **k: (board.write, board.bind))
    with monkeypatch.context() as patch:
        patch.setattr(fabric.work_ledger, "list_work_items", lambda key: stale)
        asyncio.run(fabric.retry_unbound_as(SimpleNamespace(), CONDUCTOR, None, "retry"))
    assert batch.STARTS.failed[CONDUCTOR] == {new: "its decide was refused"}
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=new, state="abandoned")
    assert "unfinished" not in _summary(read) and CONDUCTOR not in batch.STARTS.failed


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


# -- a bound item's reason, the tool text, the create loop, no empty entry --


def test_a_bound_items_unsent_seed_reason_stays_until_the_item_closes(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    _refuse_decides(board)

    async def unsent(*_a, **_k) -> None:
        raise RuntimeError("no engine")

    async def unreported(*_a, **_k) -> str:
        return ""

    monkeypatch.setattr(sc, "send_to_target", unsent)
    monkeypatch.setattr(setup_failure_report, "record_setup_failure", unreported)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert _item(item).worker_session_key  # bound, never seeded
    for _ in range(2):  # a read does not use it up
        assert "seed was not delivered" in _summary(read)["unfinished"][item]
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item, state="abandoned")
    assert "unfinished" not in _summary(read)
    assert CONDUCTOR not in batch.STARTS.failed  # and no empty entry is left


def test_a_conductor_with_no_kept_reason_holds_no_entry(monkeypatch) -> None:
    _Gateway(monkeypatch)
    board = _Board(monkeypatch)
    queued, bound, pruned = _items(3)
    batch.STARTS.failed[CONDUCTOR] = {queued: "q"}
    batch.STARTS.add(CONDUCTOR, [queued])
    assert CONDUCTOR not in batch.STARTS.failed
    batch.STARTS.failed[CONDUCTOR] = {bound: "b"}
    assert asyncio.run(board.bind(bound, "chat-7-w")) == ""
    assert CONDUCTOR not in batch.STARTS.failed
    batch.STARTS.failed[CONDUCTOR] = {pruned: "p"}
    assert batch.unfinished(CONDUCTOR, set(), frozenset({pruned})) == {}
    assert CONDUCTOR not in batch.STARTS.failed


def _tool_text(reply: dict) -> str:
    from kiro_crew.dispatch_batch_tool_fabric import run_work_dispatch_batch

    ctx = SimpleNamespace(client=SimpleNamespace(post=lambda *a, **k: reply), caller_key="k")
    return run_work_dispatch_batch({"retry_unbound": True}, ctx)


def test_the_tool_text_names_the_unfinished_starts_bounded() -> None:
    plain = "Queued 1 unbound item(s) to start again (0 start(s) were already queued)."
    assert _tool_text({"retried": 1, "queued_before": 0}) == plain
    many = {f"it_{n:03d}": "why " + "x" * 900 for n in range(30)}
    text = _tool_text(
        {"retried": 1, "queued_before": 0, "unfinished_total": 30} | {"unfinished": many}
    )
    lines = text.splitlines()
    assert lines[0] == plain and lines[1].endswith(": 30")
    assert len(lines) == 22 and lines[2].startswith("- it_000: why ")
    assert max(len(line) for line in lines[2:]) <= len("- it_000: ") + 300


def test_the_tool_text_says_the_total_not_the_shown_count() -> None:
    shown = {f"it_{n:03d}": "why" for n in range(20)}  # the route cut 30 to 20
    text = _tool_text(
        {"retried": 0, "queued_before": 0, "unfinished_total": 30, "unfinished": shown}
    )
    assert text.splitlines()[1] == "Unfinished starts, reason not on the item: 30"


def test_the_tool_text_masks_a_credential_in_a_reason() -> None:
    from kiro_crew.testing.synthetic_credentials import synth

    value = synth(32, seed=29)
    reason = {"it_001": f"bind refused: api_key={value}"}
    text = _tool_text(
        {"retried": 0, "queued_before": 0, "unfinished_total": 1, "unfinished": reason}
    )
    assert "- it_001: bind refused: api_key=" in text and value not in text


def test_a_create_refused_and_undone_is_tried_again(monkeypatch) -> None:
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
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    monkeypatch.setattr(batch, "spawn", lambda coro: coro.close())  # the starts never run
    monkeypatch.setattr(batch, "_sleep", lambda secs: asyncio.sleep(0))
    real, refusals, creates = fabric._batch_record, {"n": 2}, []

    async def record(state, key, body, **kw):
        if body["action"] == "create":
            creates.append(body["title"])
            if body["title"] == "w 2" and refusals["n"]:
                refusals["n"] -= 1
                return 503, dict(UNDONE)
        return await real(state, key, body, **kw)

    monkeypatch.setattr(fabric, "_batch_record", record)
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
    answer = json.loads(asyncio.run(fabric.api_work_dispatch_batch(req)).text)
    assert answer["created"] == 3 and answer["not_created_total"] == 0, answer
    assert creates == ["w 1", "w 2", "w 2", "w 2", "w 3"]
