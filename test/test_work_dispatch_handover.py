"""A one-item ``work_dispatch`` whose MCP process died between its steps is finished here.

The item and the session are made by the real routes' own code on a temp data home, as
the tool's first calls make them; then the tool goes silent. ``dispatch_handover_fabric``
binds and seeds that worker through the real record and send paths. Only the delivery
into the worker's chat, which would start a model turn, is recorded instead.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    UNIT,
    _live_crew_log,
)

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import dispatch_handover_fabric as handover
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import session_control as session_control_route
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.history_files import _sessions_dir

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

SEED = "do the one thing"


class _Cut:
    """A dispatch cut after *steps* of: item created, session opened, bound, seeded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = _make_state(_sessions_dir())
        slot = self.state.get_or_create_slot(CONDUCTOR)
        slot.messages.append({"role": "user", "content": "run it"})
        self.key = _key(slot)
        self.lead = slot
        self.delivered: list[tuple[str, str]] = []
        self.outside: list[bool] = []
        monkeypatch.setattr(session_deliver, "deliver", self._deliver)
        monkeypatch.setattr(
            routes,
            "unit_for_session_key",
            lambda sessions, k: UNIT if session_ledger.ledger_key(k) == CONDUCTOR else "",
        )
        _agent_resolves(monkeypatch, slot.workspace)
        CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=CONDUCTOR)

    async def _deliver(self, state: Any, slot: Any, text: str, origin: Any, **_kw: Any) -> str:
        self.delivered.append((slot.key, text.rsplit("\n", 1)[-1]))  # past the sender line
        self.outside.append(origin.outside_text)
        slot.messages.append({"role": "user", "content": text})
        return session_deliver.DELIVERED_TURN

    async def record(self, action: str, **fields: Any) -> dict[str, Any]:
        status, payload = await fabric._batch_record(
            self.state, CONDUCTOR, {"action": action, **fields}
        )
        assert status == 200, payload
        return payload

    async def open(self) -> tuple[str, str]:
        await self.record("goal", goal="g", round=1)
        made = await self.record("create", title="w", acceptance={"kind": "human_approval"})
        item_id = made["item"]["item_id"]
        await sc.prewarm_enabled_check()
        opened = await sc.create_session(
            self.state,
            caller_session_key=self.key,
            title="w",
            agent="kirocrew-worker",
            ledger_item_id=item_id,
        )
        return item_id, opened["target"]

    async def finish(self, item_id: str, worker: str) -> bool:
        return await handover.finish(self.state, self.key, item_id, worker, SEED, None)


@pytest.fixture()
def cut(monkeypatch: pytest.MonkeyPatch, _live_crew_log: None) -> Any:  # noqa: F811
    yield _Cut(monkeypatch)
    crew_log_emit.flush()


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True], ids=["cut-before-bind", "cut-before-seed"])
async def test_the_worker_a_dead_dispatch_left_gets_its_task_once(cut: _Cut, bound: bool) -> None:
    item_id, worker = await cut.open()
    if bound:
        await cut.record("bind", item_id=item_id, worker_session_key=worker)
    assert await cut.finish(item_id, worker) is True
    assert cut.delivered == [(worker, SEED)]
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.worker_session_key == session_ledger.ledger_key(worker)
    assert await cut.finish(item_id, worker) is False
    assert len(cut.delivered) == 1


@pytest.mark.asyncio
async def test_a_worker_its_conductor_already_wrote_to_is_left_alone(cut: _Cut) -> None:
    item_id, worker = await cut.open()
    await cut.record("bind", item_id=item_id, worker_session_key=worker)
    await sc.send_to_target(
        cut.state, caller_session_key=cut.key, target=worker, message="mine", caller_fenced=None
    )
    assert await cut.finish(item_id, worker) is False
    assert cut.delivered == [(worker, "mine")]


@pytest.mark.asyncio
async def test_a_closed_item_and_one_with_another_worker_get_nothing(cut: _Cut) -> None:
    item_id, worker = await cut.open()
    await cut.record("close", item_id=item_id, state="abandoned", decision="no longer needed")
    assert await cut.finish(item_id, worker) is False
    second = await cut.record("create", title="w2", acceptance={"kind": "human_approval"})
    other_id = second["item"]["item_id"]
    other = await sc.create_session(
        cut.state, caller_session_key=cut.key, title="w2", agent="kirocrew-worker"
    )
    await cut.record("bind", item_id=other_id, worker_session_key=other["target"])
    assert await cut.finish(other_id, worker) is False
    assert cut.delivered == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True], ids=["cut-before-bind", "cut-before-seed"])
async def test_the_restart_passes_carry_it_on_when_the_gateway_died_too(
    cut: _Cut, bound: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watch is in memory; the stored batch of one is what the next start reads."""
    item_id, worker = await cut.open()
    body = {
        "title": "w",
        "agent": "kirocrew-worker",
        "ledger_item_id": item_id,
        "dispatch_seed": SEED,
    }
    with monkeypatch.context() as patched:
        patched.setattr(
            batch, "spawn", lambda coro, clean=False: coro.close()
        )  # the watch dies here
        await handover.watch(cut.state, cut.key, body, {"target": worker}, fence=None, attested="")
    batch.STARTS.done(CONDUCTOR, item_id)  # the queue is in memory: it dies with the gateway
    # The worker is in the plan's own write, so no stop between two writes loses it.
    assert not (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / batch.STARTS_FILE).exists()
    if bound:
        await cut.record("bind", item_id=item_id, worker_session_key=worker)
        assert await batch.carry_on(cut.state, worker, CONDUCTOR, item_id) == ""
    else:
        assert await batch.restart_unstarted(cut.state) == 1
        await asyncio.gather(*list(batch._TASKS))
    assert cut.delivered == [(worker, SEED)]  # the session it had opened, once
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.worker_session_key == session_ledger.ledger_key(worker)


@pytest.mark.asyncio
async def test_an_id_that_names_no_item_is_not_stored(cut: _Cut) -> None:
    await cut.open()
    handover._keep(CONDUCTOR, "it_00000000", "chat-1", SEED, {"title": "w"})
    with pytest.raises(wl.WorkLedgerError):
        handover._keep(CONDUCTOR, "../../escape", "chat-1", SEED, {"title": "w"})
    assert not (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).exists()


@pytest.mark.asyncio
async def test_only_a_create_that_carries_an_item_and_its_seed_is_looked_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[Any] = []

    async def finish(*args: Any) -> bool:
        looked.append(args[2:5])
        return True

    monkeypatch.setattr(handover, "finish", finish)
    monkeypatch.setattr(handover, "HANDOVER_SECS", 0)
    for body, result in (
        ({"ledger_item_id": "it_1"}, {"target": "chat-1"}),
        ({"dispatch_seed": SEED}, {"target": "chat-1"}),
        ({"ledger_item_id": "it_1", "dispatch_seed": SEED}, {}),
        ({"ledger_item_id": "it_1", "dispatch_seed": SEED}, {"target": "chat-1"}),
    ):
        await handover.watch(object(), "chat-lead", body, result, fence=None, attested="")
    await asyncio.gather(*list(batch._TASKS))
    assert looked == [("it_1", "chat-1", SEED)]


async def _own_seed(cut: _Cut, item_id: str, worker: str) -> dict[str, Any]:
    """The dispatch's own last step, as its tool posts it."""
    app = web.Application()
    app["state"] = cut.state
    request = make_mocked_request(
        "POST", "/api/session-control/send", app=app, headers={"X-Session-Key": cut.key}
    )
    request["internal_auth"] = True
    body = {"target": worker, "message": SEED, "steer": False, "ledger_item_id": item_id}
    request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    response = await session_control_route._send(request)
    return json.loads(response.text or "")


@pytest.mark.asyncio
async def test_a_dispatch_that_was_only_late_sends_its_task_no_second_time(cut: _Cut) -> None:
    item_id, worker = await cut.open()
    assert await cut.finish(item_id, worker) is True
    # Its bind comes late too: refused under a code its tool goes on from.
    status, late = await fabric._batch_record(
        cut.state,
        CONDUCTOR,
        {"action": "bind", "item_id": item_id, "worker_session_key": worker},
    )
    assert (status, late["code"]) == (409, "worker_already_dispatched")
    told = await _own_seed(cut, item_id, worker)
    assert cut.delivered == [(worker, SEED)]
    assert told["ok"] is True and told["target"] == worker and told["already_sent"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["hand-over", "dispatch"])
async def test_a_dispatch_and_its_hand_over_at_once_send_the_task_once(
    cut: _Cut, first: str
) -> None:
    item_id, worker = await cut.open()
    await cut.record("bind", item_id=item_id, worker_session_key=worker)
    both = [cut.finish(item_id, worker), _own_seed(cut, item_id, worker)]
    await asyncio.gather(*(both if first == "hand-over" else reversed(both)))
    assert cut.delivered == [(worker, SEED)]


@pytest.mark.asyncio
async def test_the_same_words_for_another_item_are_another_task(cut: _Cut) -> None:
    item_id, worker = await cut.open()
    assert await cut.finish(item_id, worker) is True
    await cut.record("close", item_id=item_id, state="abandoned", decision="again")
    again = await cut.record("create", title="w", acceptance={"kind": "human_approval"})
    second = again["item"]["item_id"]
    await cut.record("bind", item_id=second, worker_session_key=worker)
    told = await _own_seed(cut, second, worker)
    assert told["ok"] is True and "already_sent" not in told
    assert cut.delivered == [(worker, SEED)] * 2


@pytest.mark.asyncio
async def test_a_late_seed_for_a_chat_that_is_gone_is_refused(cut: _Cut) -> None:
    told = await _own_seed(cut, "it_00000000", "chat-99-1")
    assert told["code"] == "target_not_found" and cut.delivered == []


def _body(item_id: str, **picks: Any) -> dict[str, Any]:
    return {
        "title": "w",
        "agent": "kirocrew-worker",
        "ledger_item_id": item_id,
        "dispatch_seed": SEED,
        **picks,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True], ids=["the-crews-turn", "a-cards-turn"])
@pytest.mark.parametrize("path", ["hand-over", "restart-unbound", "restart-bound"])
async def test_a_late_seed_keeps_the_dispatching_turns_answer(
    cut: _Cut, path: str, card: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seed goes out after the turn that wrote it ended; what that turn may lend the
    worker is asked while it runs, never of the conductor's idle chat."""
    item_id, worker = await cut.open()
    body = _body(item_id)
    lead = cut.lead
    lead._turn_admission_reserved, lead._turn_mode_opener = True, True
    lead._turn_foreign_steered = card
    outside = handover.outside_of(cut.state, cut.key, body)
    lead._turn_admission_reserved = lead._turn_mode_opener = lead._turn_foreign_steered = False
    if path == "hand-over":
        monkeypatch.setattr(handover, "HANDOVER_SECS", 0)
    await handover.watch(
        cut.state, cut.key, body, {"target": worker}, fence=None, attested="", outside_text=outside
    )
    if path != "hand-over":
        for task in list(batch._TASKS):  # the gateway stops inside the window
            task.cancel()
        await asyncio.gather(*list(batch._TASKS), return_exceptions=True)
        batch.STARTS.done(CONDUCTOR, item_id)  # and its memory with it
    if path == "restart-bound":
        await cut.record("bind", item_id=item_id, worker_session_key=worker)
        assert await batch.carry_on(cut.state, worker, CONDUCTOR, item_id) == ""
    elif path == "restart-unbound":
        assert await batch.restart_unstarted(cut.state) == 1
    await asyncio.gather(*list(batch._TASKS))
    assert (cut.delivered, cut.outside) == ([(worker, SEED)], [card])


@pytest.mark.asyncio
async def test_a_retry_leaves_an_item_to_its_own_dispatch(cut: _Cut) -> None:
    """Between its create and its bind the dispatch's item is open, unbound and stored."""
    item_id, worker = await cut.open()
    await handover.watch(
        cut.state, cut.key, _body(item_id), {"target": worker}, fence=None, attested=""
    )
    assert await fabric.retry_unbound_as(cut.state, CONDUCTOR, None, "retry") == (0, 1)
    await cut.record("bind", item_id=item_id, worker_session_key=worker)  # the dispatch's own
    for task in list(batch._TASKS):
        task.cancel()
    await asyncio.gather(*list(batch._TASKS), return_exceptions=True)
    assert batch.queued_item_ids(CONDUCTOR) == frozenset()


@pytest.mark.asyncio
async def test_a_worker_opened_again_keeps_the_dispatchs_harness_and_folder(
    cut: _Cut, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id, worker = await cut.open()
    body = _body(item_id, folder_id="f-picked")
    with monkeypatch.context() as patched:
        patched.setattr(batch, "spawn", lambda coro, clean=False: coro.close())
        await handover.watch(
            cut.state,
            cut.key,
            body,
            {"target": worker},
            fence=None,
            attested="",
            backend="picked-harness",
        )
    batch.STARTS.done(CONDUCTOR, item_id)
    cut.state._slots.pop(worker)  # left in History by the restart
    asked: list[dict[str, Any]] = []

    async def create(state: Any, **kw: Any) -> dict[str, Any]:
        asked.append(kw)
        raise sc.SessionControlError("no", code="refused")

    monkeypatch.setattr(sc, "create_session", create)
    assert await batch.restart_unstarted(cut.state) == 1
    await asyncio.gather(*list(batch._TASKS))
    ((kw),) = asked
    assert (kw["backend"], kw["folder_id"], kw["folder_inherited"]) == (
        "picked-harness",
        "f-picked",
        False,
    )


@pytest.mark.asyncio
async def test_a_seed_that_could_not_be_saved_is_told_to_its_conductor(
    cut: _Cut, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id, worker = await cut.open()

    def full(*_a: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(batch, "spawn", lambda coro, clean=False: coro.close())
    saved = await handover.watch(
        cut.state, cut.key, _body(item_id), {"target": worker}, fence=None, attested=""
    )
    monkeypatch.setattr(batch, "store_specs", full)
    unsaved = await handover.watch(
        cut.state, cut.key, _body(item_id), {"target": worker}, fence=None, attested=""
    )
    batch.STARTS.done(CONDUCTOR, item_id)
    assert saved == "" and item_id in unsaved and worker in unsaved


@pytest.mark.asyncio
@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("path", ["own-last-step", "hand-over", "restart"])
async def test_a_seed_says_whether_its_conductor_was_clean_as_it_dispatched(
    cut: _Cut, path: str, clean: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clean conductor's seed leaves the worker's wake mark clean (``send_to_target``'s
    ``sender_clean``), whichever step sends it. The answer is never stored, so a seed the
    restart's passes send has none, as a restored queue entry on main."""
    item_id, worker = await cut.open()
    said: list[bool] = []

    async def send(state: Any, *, target: str, sender_clean: bool, **_kw: Any) -> dict[str, Any]:
        said.append(sender_clean)
        cut.state._slots[target].messages.append({"role": "user", "content": SEED})
        return {"target": target}

    monkeypatch.setattr(sc, "send_to_target", send)
    if path == "own-last-step":
        await handover.own_seed(item_id)(
            cut.state,
            caller_session_key=cut.key,
            target=worker,
            message=SEED,
            steer=False,
            caller_fenced=None,
            sender_clean=clean,
        )
    else:
        if path == "hand-over":
            monkeypatch.setattr(handover, "HANDOVER_SECS", 0)
        seen: dict[str, Any] = {"fence": None, "attested": "", "sender_clean": clean}
        await handover.watch(cut.state, cut.key, _body(item_id), {"target": worker}, **seen)
        if path == "restart":
            for task in list(batch._TASKS):  # the gateway stops inside the window
                task.cancel()
            await asyncio.gather(*list(batch._TASKS), return_exceptions=True)
            batch.STARTS.done(CONDUCTOR, item_id)
            assert await batch.restart_unstarted(cut.state) == 1
        await asyncio.gather(*list(batch._TASKS))
    assert said == [clean and path != "restart"]
    assert batch.SENDER_CLEAN.get() is False  # nothing leaks into the caller's context
