"""After a restart the start pass binds and decides through the real record path.

The shape a test host showed: a conductor dispatches a batch, the gateway stops while the batch is
starting, and at the next start the pass runs before the conductor's session is loaded,
so the session registry names no crew-log unit for it. Every write the pass makes as
the conductor goes through ``_batch_record`` into a real crew log on a temp data home.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_log as lg
from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.ledger_writes_fabric import PRESET_ITEM_ID

#: The agent budget and the start pass are the runtime fabric's (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CONDUCTOR = "chat-restart-lead"
UNIT = "u-restart-lead"


@pytest.fixture(autouse=True)
def _live_crew_log(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    shutdown_event.clear()

    async def recognized(*_a: Any, **_k: Any) -> None:
        return None

    async def admitted(state, sk) -> str:
        return ""

    _floor_monkeypatch.setattr(routes, "_recognize_session", recognized)
    _floor_monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    _floor_monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    # The entry gate's own suites (and test_batch_restart_gate_pairing.py) cover it.
    _floor_monkeypatch.setattr(
        routes, "caller_admission_with_route", lambda state, sk: ("", None, None, False)
    )

    async def passes(state, slot, sk, *, answers=None) -> str:
        return ""

    _floor_monkeypatch.setattr(batch, "_session_refusal", admitted)
    _floor_monkeypatch.setattr(batch, "_tool_gate_refusal", passes)
    _floor_monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    yield
    shutdown_event.clear()
    crew_log_emit.flush()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    crew_log_emit.reset_caches()


class _Slot:
    def __init__(self, key: str, created_by: str = "") -> None:
        self.key, self._created_by, self.workspace, self.running = key, created_by, "default", False


class _Gateway:
    """The gateway's slot table and session verbs; the record path stays real."""

    def __init__(self, monkeypatch) -> None:
        self.slots: dict[str, _Slot] = {CONDUCTOR: _Slot(CONDUCTOR)}
        self.sent: list[str] = []
        self.outside: list[Any] = []
        self.closed: list[str] = []
        self.live_unit = UNIT
        sc = routes.session_control
        monkeypatch.setattr(sc, "create_session", self.create)
        monkeypatch.setattr(sc, "send_to_target", self.send)
        monkeypatch.setattr(sc, "close_target", self.close)
        monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
        monkeypatch.setattr(batch, "_seat_refusal", lambda *a, **k: None)
        monkeypatch.setattr(routes, "unit_for_session_key", self.unit)
        self.state = MagicMock()
        self.state._slots = self.slots
        self.state.get_slot = MagicMock(side_effect=lambda key: self.slots.get(key))

    def unit(self, sessions, key: str) -> str:
        return self.live_unit if key == CONDUCTOR else ""

    async def create(self, state, *, caller_session_key: str, ledger_item_id: str, **_kw):
        worker = f"chat-{len(self.slots) + 100}-w"
        self.slots[worker] = _Slot(worker, created_by=caller_session_key)
        return {"target": worker}

    async def send(self, state, *, target: str, outside_text: Any = None, **_kw) -> None:
        self.sent.append(target)
        self.outside.append(outside_text)

    async def close(self, state, *, caller_session_key: str, target: str) -> None:
        self.closed.append(target)


def _dispatch(gateway: _Gateway, n: int, *, stop: bool = True, seed: str = "do") -> list[str]:
    """The conductor's batch call, made while its session is live; the stop starts none.

    With *stop* false the gateway keeps running and the batch's starts run.
    """
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=CONDUCTOR)
    app = web.Application()
    app["state"] = gateway.state

    def req(path: str, body: dict) -> web.Request:
        r = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": CONDUCTOR})
        r["internal_auth"] = True
        r.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
        return r

    async def run() -> None:
        resp = await routes.api_work_ledger_record(
            req("/api/work-ledger/record", {"action": "goal", "goal": "fleet", "round": 1})
        )
        assert resp.status == 200, resp.text
        if stop:
            shutdown_event.set()
        resp = await routes.api_work_dispatch_batch(
            req(
                "/api/work-ledger/dispatch",
                {
                    "title": "w {{n}}",
                    "acceptance": {"kind": "human_approval"},
                    "agent": "kirocrew-worker",
                    "seed": seed + " {{n}}",
                    "items": [{"n": str(i)} for i in range(n)],
                },
            )
        )
        assert resp.status == 200, resp.text
        await asyncio.gather(*list(batch._TASKS))

    try:
        asyncio.run(run())
    finally:  # a start cut by a gateway exit still leaves its writes on disk
        crew_log_emit.flush()
    return [item.item_id for item in wl.list_work_items(CONDUCTOR)]


def _restart(gateway: _Gateway) -> int:
    """The next start: no stop signal, the conductor's session not loaded yet."""
    shutdown_event.clear()
    gateway.live_unit = ""

    async def run() -> int:
        queued = await batch.restart_unstarted(gateway.state)
        await asyncio.gather(*list(batch._TASKS))
        return queued

    queued = asyncio.run(run())
    crew_log_emit.flush()
    return queued


def test_the_start_pass_binds_and_seeds_before_the_conductor_is_loaded(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 3)
    assert all(not wl.read_work_item(CONDUCTOR, i).worker_session_key for i in ids)
    assert _restart(gateway) == 3
    items = [wl.read_work_item(CONDUCTOR, i) for i in ids]
    assert all(item.worker_session_key for item in items)
    assert sorted(gateway.sent) == sorted(item.worker_session_key for item in items)
    assert gateway.closed == []


def test_a_refused_bind_is_logged_and_leaves_the_item_unstarted(monkeypatch, caplog) -> None:
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    monkeypatch.setattr("kiro_crew.session_ledger.newest_work_unit", lambda slot: "", raising=True)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.work_dispatch_batch"):
        _restart(gateway)
    assert all(not wl.read_work_item(CONDUCTOR, i).worker_session_key for i in ids)
    assert gateway.sent == [] and len(gateway.closed) == 2
    refused = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.dashboard.work_dispatch_batch" and "was refused" in r.getMessage()
    ]
    assert len(refused) == 4  # each item's bind, then its decide
    assert all("crew log unit is not known" in r.getMessage() for r in refused)


class _GatewayExit(BaseException):
    """The gateway stopping between two writes of the batch call: not an error the
    call answers, so it is no ``Exception``."""


def _dispatch_until_exit(gateway: _Gateway, n: int, *, exit_after_creates: int) -> list[str]:
    """The batch call, cut by a gateway exit once *exit_after_creates* items are committed."""
    real = batch_fabric._batch_record
    made = {"creates": 0}

    async def record(state, key, body, **kw):
        if body.get("action") != "create":
            return await real(state, key, body, **kw)
        if made["creates"] == exit_after_creates:
            raise _GatewayExit  # before this create
        answer = await real(state, key, body, **kw)
        made["creates"] += 1
        if made["creates"] == exit_after_creates == n:
            raise _GatewayExit  # after the last create, before anything else
        return answer

    routes_mod = batch_fabric
    original = routes_mod._batch_record
    routes_mod._batch_record = record
    try:
        with pytest.raises(_GatewayExit):
            _dispatch(gateway, n)
    finally:
        routes_mod._batch_record = original
    return [item.item_id for item in wl.list_work_items(CONDUCTOR)]


def test_an_exit_after_the_items_are_committed_leaves_each_one_startable(monkeypatch) -> None:
    """The specs are stored before the items: every committed item has its seed, and
    the restart pass (the same rule as retry_unbound) starts each one."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch_until_exit(gateway, 3, exit_after_creates=3)
    assert len(ids) == 3
    stored = batch.stored_specs(wl.conductor_dir(CONDUCTOR))
    assert set(ids) <= set(stored)
    assert _restart(gateway) == 3


def test_an_exit_before_any_item_is_created_dispatches_nothing(monkeypatch) -> None:
    """The reverse order: specs stored, no item. Nothing is started for a spec no item
    records, and the leftover is the batch's own one file."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch_until_exit(gateway, 3, exit_after_creates=0)
    assert ids == []
    assert len(batch.stored_specs(wl.conductor_dir(CONDUCTOR))) == 3
    assert len(list((wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).glob("*.json"))) == 1
    assert _restart(gateway) == 0
    assert gateway.sent == [] and wl.list_work_items(CONDUCTOR) == []


def test_a_created_item_takes_the_id_its_spec_was_stored_under(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    assert set(batch.stored_specs(wl.conductor_dir(CONDUCTOR))) == set(ids)


def test_a_preset_id_that_is_taken_or_malformed_is_refused() -> None:
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    first = wl.apply_conductor_action(
        CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
    )["item"].item_id
    for bad in (first, "it_NOTHEX!", "../x"):
        previous = PRESET_ITEM_ID.get()
        PRESET_ITEM_ID.set(bad)
        try:
            with pytest.raises(wl.WorkLedgerError):
                wl.apply_conductor_action(
                    CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
                )
        finally:
            PRESET_ITEM_ID.set(previous)


def test_a_caller_cannot_choose_a_created_items_id() -> None:
    """The record route's create mints its own id: an ``item_id`` in the call is not used."""
    wl.ensure_conductor(CONDUCTOR, depth=0, parent_item=None)
    made = wl.apply_conductor_action(
        CONDUCTOR, "create", item_id="it_00000000", title="t", acceptance={"kind": "human_approval"}
    )
    assert made["item"].item_id != "it_00000000"


def test_a_refused_restart_skips_an_ask_recorded_after_its_read(monkeypatch) -> None:
    """The ask lands after the pass read the items: the decide re-checks under the board lock."""
    import dataclasses

    gateway = _Gateway(monkeypatch)
    asked, plain = _dispatch(gateway, 2)
    wl.apply_ask_record(CONDUCTOR, asked, what="answer the worker")
    real = wl.list_work_items
    monkeypatch.setattr(
        wl, "list_work_items", lambda key: [dataclasses.replace(i, ask=None) for i in real(key)]
    )

    async def refused(state, slot, sk, *, answers=None) -> str:
        return "needs a person"

    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)
    _restart(gateway)
    assert wl.read_work_item(CONDUCTOR, asked).ask is not None
    assert "(needs a person)" in (wl.read_work_item(CONDUCTOR, plain).decision or "")


def test_a_decide_whose_ask_check_cannot_read_the_item_keeps_the_ask(monkeypatch) -> None:
    """The under-lock ask check's read fails once: the decide is refused, the ask kept."""
    gateway = _Gateway(monkeypatch)
    (asked,) = _dispatch(gateway, 1)
    wl.apply_ask_record(CONDUCTOR, asked, what="answer the worker")
    real, failed = wl.read_work_item, []

    def fails_once(key: str, item_id: str, *, strict: bool = False):  # the store's two answers
        dirty_check = sys._getframe(1).f_code.co_name == "_current_item_and_board"
        if item_id == asked and not failed and not dirty_check:  # the ask check's read
            failed.append(strict)
            if strict:
                raise PermissionError("the item cannot be read right now")
            return None
        return real(key, item_id, strict=strict)

    monkeypatch.setattr(wl, "read_work_item", fails_once)
    write, _bind = batch_fabric._batch_writers(gateway.state, CONDUCTOR)
    why = asyncio.run(write("decide", {"item_id": asked, "decision": "work_dispatch: x"}))
    crew_log_emit.flush()
    assert failed and wl.read_work_item(CONDUCTOR, asked).ask is not None
    assert "could not be read" in why  # named, and kept for retry_unbound's reply
    assert batch.STARTS.failed[CONDUCTOR][asked] == "work_dispatch: x"


def test_a_decide_whose_ask_check_reads_a_torn_item_keeps_the_ask(monkeypatch) -> None:
    """The item file is torn for the ask check's read only: present, so not decided."""
    gateway = _Gateway(monkeypatch)
    (asked,) = _dispatch(gateway, 1)
    wl.apply_ask_record(CONDUCTOR, asked, what="answer the worker")
    real, path, seen = wl.read_work_item, wl.item_path(CONDUCTOR, asked), []

    def torn_once(key: str, item_id: str, *, strict: bool = False):
        dirty_check = sys._getframe(1).f_code.co_name == "_current_item_and_board"
        if item_id != asked or seen or dirty_check:
            return real(key, item_id, strict=strict)
        whole = path.read_bytes()
        path.write_bytes(whole[: len(whole) // 2])  # a writer cut off midway
        try:
            seen.append(real(key, item_id, strict=strict))
        finally:
            path.write_bytes(whole)
        return seen[-1]

    monkeypatch.setattr(wl, "read_work_item", torn_once)
    write, _bind = batch_fabric._batch_writers(gateway.state, CONDUCTOR)
    why = asyncio.run(write("decide", {"item_id": asked, "decision": "work_dispatch: x"}))
    crew_log_emit.flush()
    assert seen == [None] and wl.read_work_item(CONDUCTOR, asked).ask is not None
    assert "could not be read" in why


def test_a_decide_on_an_item_that_never_existed_is_answered_unknown(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 1)
    body = {"action": "decide", "item_id": "it_00000000", "decision": "work_dispatch: x"}
    status, payload = asyncio.run(batch_fabric._batch_record(gateway.state, CONDUCTOR, body))
    assert payload.get("code") == wl.CODE_UNKNOWN_ITEM, (status, payload)


def test_a_minted_id_already_taken_is_never_given_to_a_batch_item(monkeypatch) -> None:
    """Two items on one id would start the second seed under the first one's title."""
    gateway = _Gateway(monkeypatch)
    wl.ensure_conductor(CONDUCTOR, goal="fleet")
    taken = wl.apply_conductor_action(
        CONDUCTOR, "create", title="already here", acceptance={"kind": "human_approval"}
    )["item"].item_id
    minted = iter(["it_000000b0", taken, "it_00000001", "it_00000001", "it_00000002"])
    monkeypatch.setattr(wl, "mint_item_id", lambda: next(minted))
    assert set(_dispatch(gateway, 2)) == {taken, "it_00000001", "it_00000002"}
    stored = batch.stored_specs(wl.conductor_dir(CONDUCTOR))
    assert {i: spec["seed"] for i, (_s, spec) in stored.items()} == {
        "it_00000001": "do 0",
        "it_00000002": "do 1",
    }


def test_the_stored_batch_holds_no_credential(monkeypatch) -> None:
    from kiro_crew.dashboard.chat_delivery import sanitize_outbound
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    assert token not in sanitize_outbound(f"use {token}")
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 1, seed=f"use {token}")
    (path,) = (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).glob("*.json")
    text = path.read_text(encoding="utf-8")
    assert token not in text and "use " in text and "acceptance" not in text


@pytest.mark.parametrize("rebound", [False, True], ids=["free", "on a new item"])
def test_a_settle_closes_only_a_worker_still_its_own(monkeypatch, rebound) -> None:
    """The close landed and the worker took a new item before its chat was closed."""
    import json

    gateway = _Gateway(monkeypatch)
    wl.ensure_conductor(CONDUCTOR, goal="fleet")

    def item() -> str:
        made = wl.apply_conductor_action(
            CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
        )["item"].item_id
        wl.apply_conductor_action(CONDUCTOR, "bind", item_id=made, worker_session_key="chat-101-w")
        return made

    old = item()
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=old, state="abandoned")
    if rebound:
        item()
    reply = web.json_response({"item": wl.read_work_item(CONDUCTOR, old).to_dict()})
    resp = asyncio.run(batch_fabric._close_worker_chat(gateway.state, CONDUCTOR, old, reply))
    assert json.loads(resp.text)["worker_closed"] == ("worker_rebound" if rebound else True)
    assert gateway.closed == ([] if rebound else ["chat-101-w"])


def _worker_item(worker: str = "chat-101-w") -> str:
    made = wl.apply_conductor_action(
        CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
    )["item"].item_id
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=made, worker_session_key=worker)
    return made


@pytest.mark.parametrize("act", ["close", "seed"])
def test_a_bind_waits_for_an_act_on_the_same_worker(monkeypatch, act) -> None:
    """The binding is read inside the lock a bind takes, so none lands before the act."""
    from kiro_crew.testing.wait import async_wait_until, finished

    gateway = _Gateway(monkeypatch)
    wl.ensure_conductor(CONDUCTOR, goal="fleet")
    old = _worker_item()
    order: list[str] = []

    async def run() -> None:
        acting, go = asyncio.Event(), asyncio.Event()

        async def verb(state, *, target: str, **_kw) -> None:
            acting.set()
            await go.wait()
            order.append(act)

        monkeypatch.setattr(routes.session_control, "close_target", verb)
        monkeypatch.setattr(routes.session_control, "send_to_target", verb)
        if act == "close":
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=old, state="abandoned")
            reply = web.json_response({"item": wl.read_work_item(CONDUCTOR, old).to_dict()})
            step = batch_fabric._close_worker_chat(gateway.state, CONDUCTOR, old, reply)
        else:
            step = batch_fabric.send_seed(
                gateway.state, CONDUCTOR, old, "chat-101-w", "do it", None
            )

        async def bind() -> None:
            guard = batch_fabric.bind_guard("chat-101-w", asyncio.Lock())
            async with guard:
                order.append("bind")

        acted = asyncio.ensure_future(step)
        await async_wait_until(acting.is_set)
        bound = asyncio.ensure_future(bind())
        for _ in range(5):
            await asyncio.sleep(0)
        go.set()
        await finished(asyncio.gather(acted, bound), "both")

    asyncio.run(run())
    assert order == [act, "bind"]


@pytest.mark.parametrize("then", ["closed", "rebound"])
def test_a_seed_is_not_sent_to_a_worker_its_item_no_longer_holds(monkeypatch, then) -> None:
    gateway = _Gateway(monkeypatch)
    wl.ensure_conductor(CONDUCTOR, goal="fleet")
    old = _worker_item()
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=old, state="abandoned")
    if then == "rebound":
        _worker_item()
    sent = asyncio.run(
        batch_fabric.send_seed(gateway.state, CONDUCTOR, old, "chat-101-w", "do it", None)
    )
    assert sent is False and gateway.sent == []


def test_a_batch_binds_only_a_worker_its_conductor_may_still_bind(monkeypatch) -> None:
    """A handoff with ``bind=true`` moved the right after the batch opened the session."""
    from kiro_crew.dashboard import session_managers

    gateway = _Gateway(monkeypatch)
    monkeypatch.setattr(session_managers, "bind_holder", lambda slot: "chat-other-lead")
    (item_id,) = _dispatch(gateway, 1, stop=False)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert not item.worker_session_key and gateway.sent == []
    assert "right to bind" in item.decision


def test_a_create_refused_for_a_taken_id_claims_no_other_batchs_item(monkeypatch) -> None:
    """Another batch created the same id between this one's mint and its create."""
    gateway = _Gateway(monkeypatch)
    real = batch_fabric._mint_ids

    def raced(key, board, count):
        batch_id, ids = real(key, board, count)
        previous = PRESET_ITEM_ID.get()
        PRESET_ITEM_ID.set(ids[0])
        try:
            wl.apply_conductor_action(
                key, "create", title="theirs", acceptance={"kind": "human_approval"}
            )
        finally:
            PRESET_ITEM_ID.set(previous)
        return batch_id, ids

    monkeypatch.setattr(batch_fabric, "_mint_ids", raced)
    (item_id,) = _dispatch(gateway, 1, stop=False)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.title == "theirs" and not item.worker_session_key and gateway.sent == []


def test_an_unreadable_ledger_is_a_retry_not_a_missing_ledger(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    real = wl.read_conductor

    def read(key: str, *, strict: bool = False):
        if strict:
            raise OSError("eio")
        return real(key)

    app = web.Application()
    app["state"] = gateway.state
    path = "/api/work-ledger/dispatch"
    request = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": CONDUCTOR})
    request["internal_auth"] = True
    request.json = AsyncMock(return_value={"items": [{}]})  # type: ignore[method-assign]
    monkeypatch.setattr(wl, "read_conductor", read)
    resp = asyncio.run(routes.api_work_dispatch_batch(request))
    assert resp.status == 503 and "ledger_unreadable" in resp.text


def test_a_start_cut_before_its_bind_binds_the_session_it_opened(monkeypatch) -> None:
    """The gateway exits between the worker's birth and its bind: one item, one chat."""
    gateway = _Gateway(monkeypatch)
    real, armed = batch_fabric._batch_record, [True]

    async def record(state, key, body, **kw):
        if body.get("action") == "bind" and armed[0]:
            armed[0] = False
            raise _GatewayExit
        return await real(state, key, body, **kw)

    monkeypatch.setattr(batch_fabric, "_batch_record", record)
    with pytest.raises(_GatewayExit):
        _dispatch(gateway, 1, stop=False)
    (item,) = wl.list_work_items(CONDUCTOR)
    opened = [key for key in gateway.slots if key != CONDUCTOR]
    assert len(opened) == 1 and not item.worker_session_key
    monkeypatch.setattr(batch, "STARTS", batch._Starts())
    batch._TASKS.clear()
    monkeypatch.setattr("kiro_crew.dashboard.worker_recovery._never_seeded", lambda slot: True)

    async def full(*_a: Any) -> bool:  # the session it opened holds the last seat
        raise AssertionError("it waited for a seat to bind a session it already has")

    monkeypatch.setattr(batch, "_wait_for_a_seat", full)
    assert _restart(gateway) == 1
    assert [key for key in gateway.slots if key != CONDUCTOR] == opened
    assert wl.read_work_item(CONDUCTOR, item.item_id).worker_session_key == opened[0]
    assert gateway.sent == opened


def test_a_batch_of_an_unreadable_lineage_creates_nothing(monkeypatch) -> None:
    """As the one-item dispatch: refused before any item, not at each session's create."""
    gateway = _Gateway(monkeypatch)
    sc = routes.session_control
    monkeypatch.setattr(
        routes, "_is_code_channel_worker", lambda state, sk: sk and sc.LINEAGE_UNAVAILABLE
    )
    wl.ensure_conductor(CONDUCTOR, goal="fleet")
    app = web.Application()
    app["state"] = gateway.state
    path = "/api/work-ledger/dispatch"
    request = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": CONDUCTOR})
    request["internal_auth"] = True
    body = {
        "title": "w",
        "acceptance": {"kind": "human_approval"},
        "agent": "kirocrew-worker",
        "seed": "go",
        "items": [{}],
    }
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    resp = asyncio.run(routes.api_work_dispatch_batch(request))
    assert resp.status == 409 and "slack-code-channels.json" in resp.text
    assert wl.list_work_items(CONDUCTOR) == []


@pytest.mark.parametrize("step", ["close", "tell", "seed again"])
def test_a_starts_late_step_leaves_a_worker_that_moved_on(monkeypatch, step) -> None:
    """The conductor bound the worker to B, or gave it work, between a start's read of it
    and the step: nothing of A's start reaches it."""
    gateway = _Gateway(monkeypatch)
    wl.ensure_conductor(CONDUCTOR, goal="fleet")
    old = _worker_item()
    told: list[str] = []

    async def record(state, worker, text) -> str:
        told.append(worker)
        return "it"

    args = (gateway.state, CONDUCTOR, old, "chat-101-w")
    if step == "seed again":
        slot = gateway.slots["chat-101-w"] = _Slot("chat-101-w", created_by=CONDUCTOR)
        slot.messages = []
        slot.running = True
        assert asyncio.run(batch_fabric.send_seed(*args, "go", None, again=True)) is False
        assert gateway.sent == []
        slot.running = False
        assert asyncio.run(batch_fabric.send_seed(*args, "go", None, again=True)) is True
        return
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=old, state="abandoned")
    _worker_item()
    if step == "close":
        asyncio.run(batch_fabric.close_unused(gateway.state, CONDUCTOR, "chat-101-w"))
        assert gateway.closed == []
        asyncio.run(batch_fabric.close_unused(gateway.state, CONDUCTOR, "chat-102-w"))
        assert gateway.closed == ["chat-102-w"]
    else:
        assert asyncio.run(batch_fabric.tell_unsent(*args, "x", record)) is True and told == []


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("outside", [False, True])
def test_a_batchs_seeds_keep_the_dispatching_turns_answer(monkeypatch, outside, restarted) -> None:
    """A start sends its seed after the turn that dispatched it may have ended, so whose
    words it is was asked then and is stored with the batch."""
    gateway = _Gateway(monkeypatch)
    with monkeypatch.context() as turn:
        turn.setattr(batch_fabric, "sender_is_outside", lambda _state, _key: outside)
        _dispatch(gateway, 1, stop=restarted)
    if restarted:
        assert _restart(gateway) == 1
    assert gateway.outside == [outside]


def test_a_retry_an_outside_turn_asks_for_sends_outside_text(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    _dispatch(gateway, 1)
    shutdown_event.clear()

    async def retry() -> None:
        await batch_fabric.retry_unbound_as(
            gateway.state, CONDUCTOR, None, "retry", outside_text=True
        )
        await asyncio.gather(*list(batch._TASKS))

    asyncio.run(retry())
    assert gateway.outside == [True]


def test_the_seeds_are_on_disk_before_the_first_item_is(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    steps: list[Any] = []
    write, sync, record = batch.atomic_write, batch.fsync_dir, batch_fabric._batch_record

    def written(path, content, **kw) -> None:
        write(path, content, **kw)
        steps.append(("plan", kw.get("fsync")))

    def synced(path, **kw) -> None:
        sync(path, **kw)
        steps.append(path.name)

    async def recorded(state, key, body, **kw):
        steps.append(body["action"])
        return await record(state, key, body, **kw)

    monkeypatch.setattr(batch, "atomic_write", written)
    monkeypatch.setattr(batch, "fsync_dir", synced)
    monkeypatch.setattr(batch_fabric, "_batch_record", recorded)
    _dispatch(gateway, 1)
    board = wl.conductor_dir(CONDUCTOR).name
    assert steps[:4] == [("plan", True), batch.BATCH_DIR, board, "create"]


def test_a_session_whose_binding_cannot_be_read_is_named_not_forgotten(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    real = wl.read_binding

    def unreadable(key: str, *, strict: bool = False):
        if strict and key != CONDUCTOR:
            raise OSError(5, "Input/output error")
        return real(key)

    monkeypatch.setattr(wl, "read_binding", unreadable)
    with pytest.raises(OSError):
        asyncio.run(batch_fabric.close_unused(gateway.state, CONDUCTOR, "chat-101-w"))
    assert gateway.closed == []
