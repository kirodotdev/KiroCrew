"""A batch start writes each step once and names every start it could not finish.

Covers ``work_dispatch_batch._start_one`` and ``fabric_work_ledger_conductor._batch_writers``:
an item whose start failed carries why, on the board by its decide, else in the gateway's
memory for the summary read and ``retry_unbound``'s reply.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import work_ledger_helpers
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
    shutdown_event.clear()
    batch.STARTS.failed.clear()
    yield
    shutdown_event.clear()
    batch.STARTS.failed.clear()


class _Board:
    """The conductor's writes through the real writers: each write answers from a plan.

    A plan step is ``"ok"`` (the ledger write lands), ``"lost"`` (it lands, and the answer
    is still the undone refusal), or a refusal body. The plan's end answers ``"ok"``.
    """

    def __init__(self, monkeypatch, **plans: list[Any]) -> None:
        self.plans = plans
        self.tries: list[dict[str, Any]] = []
        self.landed: list[dict[str, Any]] = []
        monkeypatch.setattr(fabric, "_batch_record", self.record)
        self.write, self.bind = fabric._batch_writers(SimpleNamespace(), CONDUCTOR)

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


def test_an_item_that_cannot_be_bound_names_why_and_its_session_is_closed(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1
    assert gateway.sent == [] and gateway.closed == ["chat-100-w"]
    assert not _item(item).worker_session_key
    assert "stopped at step bind" in _item(item).decision
    assert batch.STARTS.failed == {}  # the board has the reason


def test_an_item_bound_to_another_worker_is_refused_not_adopted(monkeypatch) -> None:
    _Gateway(monkeypatch)
    board = _Board(monkeypatch)
    (item,) = _items(1)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-9-x")
    board.plans["bind"] = [BOUND]
    refusal = asyncio.run(board.bind(item, "chat-100-w"))
    assert refusal == BOUND["error"] and len(board.of("bind")) == 1
    assert _item(item).worker_session_key == "chat-9-x"


def test_a_close_that_fails_after_a_refused_bind_is_named(monkeypatch) -> None:
    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9

    async def broken(*_a, **_k) -> None:
        raise RuntimeError("gone")

    monkeypatch.setattr(sc, "close_target", broken)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert "chat-100-w could not be closed" in _item(item).decision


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


def test_a_failed_start_is_tried_once_and_its_refused_decide_keeps_the_reason(
    monkeypatch,
) -> None:
    """A refused bind and its refused decide are each written once; the item stays
    open with no worker, and its reason is in the summary read and the retry reply."""
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    gateway, board = _Gateway(monkeypatch), _Board(monkeypatch)
    board.plans["bind"] = [UNDONE] * 9
    _refuse_decides(board)
    (item,) = _items(1)
    _start(gateway, board, [item])
    assert len(board.of("bind")) == 1 and len(board.of("decide")) == 1
    assert _item(item).state == "open" and not _item(item).worker_session_key
    assert "stopped at step bind" in _reason(item)
    assert "stopped at step bind" in _summary(read)["unfinished"][item]
    assert "stopped at step bind" in _retry_reply(monkeypatch)["unfinished"][item]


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

    monkeypatch.setattr(cpu_lane, "background_place", broken)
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
    app = {"state": SimpleNamespace(_slots={})}
    path = "/api/work-ledger/dispatch"
    request = SimpleNamespace(app=app, path=path, headers={}, get=lambda _key: None)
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
    from kiro_crew.mcp_reply_limit import KAS_ANSWER_LIMIT, REPLY_LIMIT_ENV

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
    monkeypatch.setenv(REPLY_LIMIT_ENV, str(KAS_ANSWER_LIMIT))
    text = work_board_summary.fit_summary(before | batch.unfinished(CONDUCTOR))
    assert len(text) <= KAS_ANSWER_LIMIT and '"unfinished_total": 1000' in text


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
    assert text.splitlines()[1] == "Failed starts, reason not on the item: 30"


def test_the_tool_text_masks_a_credential_in_a_reason() -> None:
    from kiro_crew.testing.synthetic_credentials import synth

    value = synth(32, seed=29)
    reason = {"it_001": f"bind refused: api_key={value}"}
    text = _tool_text(
        {"retried": 0, "queued_before": 0, "unfinished_total": 1, "unfinished": reason}
    )
    assert "- it_001: bind refused: api_key=" in text and value not in text


def _needs(item: str) -> list[str]:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    items, record = [wl.read_work_item(CONDUCTOR, item)], wl.read_conductor(CONDUCTOR)
    state = SimpleNamespace(_slots={}, sessions=None)
    tails = read.open_tails(CONDUCTOR, items)
    page = read.summary_page(
        state, CONDUCTOR, record, items, items, [items[0].to_dict()], tails, {}
    )
    return page["needs_you"][0]["needs"] if page["needs_you"] else []


def test_a_question_a_person_answered_in_the_worker_is_not_asked_again() -> None:
    (item,) = _items(1)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-7-w")
    wl.apply_worker_report(CONDUCTOR, item, status="question", summary="which?")
    assert "question" in _needs(item)
    wl.apply_person_steer(CONDUCTOR, item, "that one")
    assert "question" not in _needs(item) and "steer" in _needs(item)


@pytest.mark.parametrize("answered", [False, True])
def test_a_decision_filed_before_a_question_in_one_second_does_not_hide_it(answered) -> None:
    from kiro_crew.dashboard.handlers import fabric_work_ledger_read as read

    (item,) = _items(1)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-7-w")

    def decide() -> None:
        wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="go on")

    def ask() -> None:
        wl.apply_worker_report(CONDUCTOR, item, status="question", summary="which?")

    for step in (ask, decide) if answered else (decide, ask):
        step()
    stamped = wl.read_work_item(CONDUCTOR, item)
    stamped.decided_at = stamped.last_report_at  # one second holds both
    items, record = [stamped], wl.read_conductor(CONDUCTOR)
    rows = [stamped.to_dict()]
    tails = read.open_tails(CONDUCTOR, items)
    state = SimpleNamespace(_slots={}, sessions=None)
    page = read.summary_page(state, CONDUCTOR, record, items, items, rows, tails, {})
    listed = [row["needs"][0] for row in page["needs_you"]]
    assert listed == ([] if answered else ["question"])
