"""How an owner action's end is told when it is slow, refused, lost or asked twice.

What is pinned: an action that outlasts its tool's wait is ``approved``, never refused or
unanswered, and the asking chat hears the end; an end nobody knows is said as that, on the
tool, the card and the chat; a refused press leaves the question open; and the same question
asked twice is one card that every asking tool waits on.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from change_cards_helpers import SK, SLOT, FakeState
from test_owner_actions_card import BY_OWNER, _card, _params, acting  # noqa: F401

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_owner_action as card_kind
from kiro_crew.apps import owner_action_calls
from kiro_crew.apps.owner_actions_sdk import envelope
from kiro_crew.apps.route_registry import ROUTE_FAILED, RouteRegistry
from kiro_crew.dashboard.change_cards import CardError, CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.mcp_tools import app_tools_owner_actions as relay_mod
from kiro_crew.owner_actions import callers, cards, executor, notes
from kiro_crew.owner_actions import requests as flow
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

CHAT = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
PERFORM = {"owner_action": {"phase": "perform"}}


def _propose(store: CardStore, **over: Any) -> dict[str, Any]:
    params = _params(**over)
    return store.propose(
        slot_key="s1",
        session_key="dashboard:s1",
        kind=card_kind.KIND_OWNER_ACTION,
        params=params,
        reason="",
        preview=catalog.build_preview(card_kind.KIND_OWNER_ACTION, params, {}, {}),
        before={},
        context={},
    )


def _state() -> Any:
    return SimpleNamespace(_change_card_store=CardStore(None))


async def _granted(*_args: Any) -> str:
    return "grant:g1"


async def _ask(state: Any, chat: callers.AskingChat, **waits: float) -> dict[str, Any]:
    return await flow.handle(
        state,
        app="fleet-app",
        tool="fleet_attach",
        kind="host.attach",
        args={"destination": "b@box"},
        chat=chat,
        **waits,
    )


# ── an action that is slower than its tool ──


@pytest.fixture()
def slow(acting, monkeypatch) -> SimpleNamespace:  # noqa: F811
    """The action ends when the test says so; what the chat is told is kept."""
    world = SimpleNamespace(ends=asyncio.Event(), told=[], answer=(201, {"job_id": "j1"}))

    async def perform(*_args: Any) -> tuple[int, dict]:
        await world.ends.wait()
        if isinstance(world.answer, Exception):
            raise world.answer
        return world.answer

    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(notes, "leave", lambda state, req, text: world.told.append(text))
    monkeypatch.setattr(flow, "MIN_ACT_SECS", 0)
    return world


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((201, {"job_id": "j1"}), "It was done."),
        ((409, {"code": "pod_busy"}), "It was not done (pod_busy)."),
        (RuntimeError("cut"), "Whether it was done is not known"),
    ],
)
async def test_a_granted_action_goes_on_past_the_wait_and_the_chat_hears_its_end(
    slow, monkeypatch, answer, said
) -> None:
    monkeypatch.setattr(flow, "DECIDERS", [_granted])
    slow.answer = answer
    state = SimpleNamespace(get_slot=lambda key: None)
    out = await _ask(state, CHAT, wait_secs=0)
    assert out["state"] == flow.APPROVED and "still being done" in out["message"]
    assert slow.told == []
    (task,) = state.owner_action_tasks
    slow.ends.set()
    await asyncio.wait({task})
    await asyncio.sleep(0)
    (text,) = slow.told
    assert said in text and "ended after the tool stopped waiting" in text
    assert state.owner_action_tasks == set()


@pytest.mark.asyncio
async def test_a_yes_that_is_being_acted_on_is_not_called_no_answer(slow) -> None:
    state = _state()
    req = cards._request_from_card(_card())
    flow.remember(state, req)
    press = asyncio.ensure_future(cards.perform_card(state, _card(), by=BY_OWNER))
    await async_wait_until(lambda: req.acting, describe=lambda: f"press: {press}")
    out = await flow._wait(state, req, cards.CARRIER, 0)
    assert out["state"] == flow.APPROVED and "code" not in out
    slow.ends.set()
    assert (await press)[0] == 200 and req.acting is False


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["raised", "cancelled"])
async def test_a_press_that_was_cut_tells_the_tool_that_the_end_is_not_known(slow, cut) -> None:
    state = _state()
    req = cards._request_from_card(_card())
    flow.remember(state, req)
    press = asyncio.ensure_future(cards.perform_card(state, _card(), by=BY_OWNER))
    await async_wait_until(lambda: req.acting, describe=lambda: f"press: {press}")
    if cut == "raised":
        slow.answer = RuntimeError("cut")
        slow.ends.set()
        status, body = await press
        assert (status, body["code"]) == (504, flow.OUTCOME_UNKNOWN)
    else:
        press.cancel()
        with pytest.raises(asyncio.CancelledError):
            await press
    assert req.answer["state"] == flow.APPROVED and req.answer["code"] == flow.OUTCOME_UNKNOWN


@pytest.mark.asyncio
async def test_a_granted_action_that_raised_in_time_is_not_known_and_told_once(
    slow, monkeypatch
) -> None:
    monkeypatch.setattr(flow, "DECIDERS", [_granted])
    slow.answer = RuntimeError("cut")
    slow.ends.set()
    state = SimpleNamespace(get_slot=lambda key: None)
    out = await _ask(state, CHAT, wait_secs=0, act_secs=60)
    assert out["state"] == flow.APPROVED and out["code"] == flow.OUTCOME_UNKNOWN
    assert slow.told == [] and state.owner_action_tasks == set()


@pytest.mark.asyncio
async def test_a_request_that_was_cancelled_leaves_an_action_whose_end_is_told(
    slow, monkeypatch
) -> None:
    monkeypatch.setattr(flow, "DECIDERS", [_granted])
    state = SimpleNamespace(get_slot=lambda key: None)
    asked = asyncio.ensure_future(_ask(state, CHAT, wait_secs=0, act_secs=60))
    await async_wait_until(
        lambda: getattr(state, "owner_action_tasks", None), describe=lambda: f"ask: {asked}"
    )
    asked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asked
    (task,) = state.owner_action_tasks
    slow.ends.set()
    await asyncio.wait({task})
    await asyncio.sleep(0)
    assert ["It was done." in text for text in slow.told] == [True]


def test_a_post_with_no_answer_says_that_nothing_is_known(monkeypatch) -> None:
    lost = {"error": "timed out", "transport_error": True}
    monkeypatch.setattr(relay_mod.mcp_core, "_post", lambda *a, **k: lost)
    monkeypatch.setattr(relay_mod.mcp_core, "require_strict_session_key", lambda r: ("k", ""))
    tool = SimpleNamespace(
        decl=SimpleNamespace(timeout_seconds=FALLBACK_TIMEOUT_SECS, result="json")
    )
    out = relay_mod.relay("t", tool, envelope("host.attach", {}), 0.0)["owner_action"]
    assert out["state"] == "owner_no_answer" and out["message"] == relay_mod.NO_ANSWER


# ── an app that took the call and did not answer ──


@pytest.mark.parametrize("phase", ["check", "perform"])
@pytest.mark.parametrize("reached", [True, False])
def test_an_app_that_may_have_done_it_is_not_told_as_not_done(monkeypatch, phase, reached) -> None:
    import aiohttp

    from kiro_crew.apps import routes as routes_proxy

    class _Session:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        def post(self, *a: Any, **k: Any) -> Any:
            if reached:
                raise asyncio.TimeoutError
            raise aiohttp.ClientConnectorError(SimpleNamespace(ssl=None), OSError("refused"))

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(routes_proxy, "_resolve_app_backend_url", lambda app: "http://127.0.0.1:9")
    monkeypatch.setattr(routes_proxy, "_get_app_secret", lambda app: "s" * 32)
    payload = {"owner_action": {"phase": phase}}
    status, body = asyncio.run(owner_action_calls._to_backend("fleet-app", "/act", payload))
    unknown = reached and phase == "perform"
    assert (status, body["code"]) == (
        (504, flow.OUTCOME_UNKNOWN) if unknown else (502, "app_route_unavailable")
    )


@pytest.mark.parametrize("phase", ["check", "perform"])
def test_a_handler_in_the_gateway_that_raised_is_not_an_answer_of_its_app(phase) -> None:
    async def handler(*_args: Any) -> Any:
        raise RuntimeError("after the action")

    class _Registry(RouteRegistry):
        async def call_owner_action(self, app: str, route: str, request: Any) -> Any:
            found = SimpleNamespace(handler=handler, method="POST", path=route)
            return await self._call_handler(app, found, request, None)

    payload = {"owner_action": {"phase": phase}}
    status, body = asyncio.run(
        owner_action_calls._in_gateway(_Registry(web.Application()), "fleet-app", "/act", payload)
    )
    assert (status, body["code"]) == (
        (504, flow.OUTCOME_UNKNOWN) if phase == "perform" else (502, ROUTE_FAILED)
    )


def test_an_action_that_was_done_stays_done_when_its_answer_is_too_large() -> None:
    raw = b"x" * (owner_action_calls._MAX_ANSWER_BYTES + 1)
    performed = owner_action_calls._performs(PERFORM)
    assert owner_action_calls._parse(200, raw, performed=performed) == (200, {"truncated": True})
    assert owner_action_calls._parse(409, raw, performed=performed)[0] == 502
    assert owner_action_calls._parse(200, raw)[0] == 502


def test_a_card_whose_end_is_not_known_offers_no_retry_and_says_so() -> None:
    store = CardStore(None)
    rec = _propose(store)
    ended = {"state": flow.APPROVED, "code": flow.OUTCOME_UNKNOWN}
    body = {"code": flow.OUTCOME_UNKNOWN, "error": "not known", "owner_action": ended}
    store.record_failure(rec, op=catalog.OP_APPLY, index=0, status=504, body=body)
    assert rec["status"] == "partial" and rec["error"]["code"] == flow.OUTCOME_UNKNOWN
    assert "whether it was done is not known" in rec["result"]["summary"]
    # A refusal of the app's own, before the action, whatever code the app gave it.
    for code in ("pod_busy", flow.OUTCOME_UNKNOWN):
        other = _propose(store)
        refused = {"code": code, "error": "x", "owner_action": {"state": flow.REFUSED}}
        store.record_failure(other, op=catalog.OP_APPLY, index=0, status=409, body=refused)
        assert other["status"] == "failed" and "it was not done" in other["result"]["summary"]


# ── a refused press ──


def test_a_refused_press_can_be_pressed_again_and_a_done_one_cannot(
    acting, monkeypatch  # noqa: F811
) -> None:
    answers = [(409, {"code": "pod_busy", "error": "busy"}), (201, {"job_id": "j1"})]

    async def perform(*_args: Any) -> tuple[int, dict]:
        return answers.pop(0)

    monkeypatch.setattr(executor, "perform", perform)
    state = _state()
    flow.remember(state, cards._request_from_card(_card()))

    def press() -> tuple[int, dict]:
        return asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))

    assert press()[1]["code"] == "pod_busy"
    assert press()[0] == 200
    assert press()[1]["code"] == cards.ALREADY_ANSWERED and answers == []


def test_a_question_that_a_fresh_card_asks_is_closed(acting, monkeypatch) -> None:  # noqa: F811
    acting[0]["user"] = "root"
    asked: list[flow.OwnerRequest] = []

    async def ask(self: Any, state: Any, req: flow.OwnerRequest) -> bool:
        asked.append(req)
        return True

    monkeypatch.setattr(cards.CardCarrier, "ask", ask)
    state = _state()
    flow.remember(state, cards._request_from_card(_card()))
    first, repeat = [
        asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))[1] for _ in range(2)
    ]
    # The repeat does nothing and keeps saying why the first press did nothing.
    assert first["code"] == flow.FACTS_CHANGED and repeat == {
        "code": first["code"],
        "error": first["error"],
        "owner_action": first["owner_action"],
    }
    assert len(asked) == 1 and len(acting) == 1


# ── the same question twice ──


def test_the_same_question_is_one_card_whatever_its_request() -> None:
    store = CardStore(None)
    first = _propose(store)
    with pytest.raises(CardError) as twice:
        _propose(store, request_id="ba9876543210")
    assert twice.value.code == "duplicate_card" and first["id"] in twice.value.message
    assert _propose(store, args={"destination": "c@box", "port": 0, "label": ""})["id"]
    for value in (1, True):
        assert _propose(store, args={"destination": "d@box", "port": value, "label": ""})["id"]


def test_a_proposal_that_is_refused_closes_no_card(monkeypatch) -> None:
    store = CardStore(None)
    old = _refuse_its_press(store, _propose(store))
    monkeypatch.setattr("kiro_crew.dashboard.change_cards.CARD_RECORD_MAX", 10)
    with pytest.raises(CardError) as large:
        _propose(store, request_id="ba9876543210")
    assert large.value.code == "card_too_large" and old["status"] == "failed"


def test_a_card_being_applied_is_its_questions_card_past_its_expiry_too() -> None:
    now = [1000.0]
    store = CardStore(None, clock=lambda: now[0])
    card = _propose(store)
    store.begin_step(card, revision=card["revision"], op=catalog.OP_APPLY, index=0)
    now[0] = card["expires_at"] + 1
    with pytest.raises(CardError) as twice:
        _propose(store, request_id="ba9876543210")
    assert twice.value.code == "duplicate_card"


def test_a_card_of_another_kind_being_applied_ends_with_its_expiry() -> None:
    """Its apply can wait on the person (a sign-in), so a left one never blocks a new card."""
    now = [1000.0]
    store = CardStore(None, clock=lambda: now[0])
    params = {"path": "chat.verbosity", "value": "ultra-brief"}
    before = {"value": "standard"}
    card = store.propose(
        slot_key="s1",
        session_key="dashboard:s1",
        kind="setting.change",
        params=params,
        reason="",
        preview=catalog.build_preview("setting.change", params, before, {}),
        before=before,
        context={},
    )
    store.begin_step(card, revision=card["revision"], op=catalog.OP_APPLY, index=0)
    assert store.open_duplicate("s1", "setting.change", params) is card
    now[0] = card["expires_at"] + 1
    assert store.open_duplicate("s1", "setting.change", params) is None


@pytest.fixture()
def chat_with_cards(acting, monkeypatch, tmp_path) -> SimpleNamespace:  # noqa: F811
    """A chat whose owner actions go through the real proposal and the real card store."""
    monkeypatch.setattr(routes, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: None))
    monkeypatch.setattr(flow, "DECIDERS", [])
    monkeypatch.setattr(flow, "CARRIERS", [cards.CARRIER])
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    store = CardStore(tmp_path / "cards.json")
    chat = callers.AskingChat(callers.OWNER_CHAT, SK, SLOT)
    return SimpleNamespace(store=store, state=FakeState(store), chat=chat)


def _refuse_its_press(store: CardStore, card: dict[str, Any]) -> dict[str, Any]:
    rec = store.get(card["id"])
    store.begin_step(rec, revision=rec["revision"], op=catalog.OP_APPLY, index=0)
    store.add_result_data(rec["id"], card_kind.ANSWERED_BY, {"caller": "alice", "owner": True})
    body = {"code": "pod_busy", "error": "busy", "owner_action": {"state": flow.REFUSED}}
    store.record_failure(rec, op=catalog.OP_APPLY, index=0, status=409, body=body)
    assert rec["status"] == "failed"
    return rec


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_a_new_card_for_a_refused_question_closes_the_old_one(
    chat_with_cards, monkeypatch, saved
) -> None:
    """One question has one card that can act, and never none: the old card keeps its Retry
    when the new one could not be saved."""
    store, state, chat = chat_with_cards.store, chat_with_cards.state, chat_with_cards.chat
    await _ask(state, chat, wait_secs=0)
    old = _refuse_its_press(store, store.pending(SLOT)[0])
    real, failed = store.flush, []

    async def flush(*, strict: bool = False) -> None:
        if not saved and store._replaced:  # only the new card's own save
            failed.append(old["status"])
            raise CardError(503, "checkpoint_failed", "no space")
        await real(strict=strict)

    monkeypatch.setattr(store, "flush", flush)
    state.frames.clear()
    out = await _ask(state, chat, wait_secs=0)
    if not saved:
        assert failed == ["expired"]
        assert out["state"] == flow.REFUSED and old["status"] == "failed"
        drawn = [f["card"] for _kind, f in state.frames if "card" in f]
        assert [(c["id"], c["status"]) for c in drawn][-1] == (old["id"], "failed")
        store.begin_step(old, revision=old["revision"], op=catalog.OP_APPLY, index=0)
        assert (await cards.perform_card(state, old, by=BY_OWNER))[0] == 200
        assert store.take_replaced(out.get("card_id", "")) == [] and store._replaced == {}
        return
    assert out["state"] == flow.ASKED and out["card_id"] != old["id"]
    assert store._replaced == {}
    assert old["status"] == "expired" and old["reported_status"] == "expired"
    assert "said yes, but it was not done" in old["result"]["summary"]
    drawn = [f["card"] for _kind, f in state.frames if "card" in f]
    assert (old["id"], "expired") in [(c["id"], c["status"]) for c in drawn]
    with pytest.raises(CardError) as pressed:
        store.begin_step(old, revision=old["revision"], op=catalog.OP_APPLY, index=0)
    assert pressed.value.status == 409


@pytest.mark.asyncio
async def test_no_retry_runs_while_the_new_card_is_being_saved(
    chat_with_cards, monkeypatch
) -> None:
    store, state, chat = chat_with_cards.store, chat_with_cards.state, chat_with_cards.chat
    await _ask(state, chat, wait_secs=0)
    old = _refuse_its_press(store, store.pending(SLOT)[0])
    real, pressed = store.flush, []

    async def flush(*, strict: bool = False) -> None:
        if len(store.pending(SLOT)) == 2 and not pressed:
            with pytest.raises(CardError) as refused:
                store.begin_step(old, revision=old["revision"], op=catalog.OP_APPLY, index=0)
            pressed.append(refused.value.code)
        await real(strict=strict)

    monkeypatch.setattr(store, "flush", flush)
    assert (await _ask(state, chat, wait_secs=0))["state"] == flow.ASKED
    assert pressed == ["card_expired"] and old["status"] == "expired"


@pytest.mark.asyncio
async def test_a_tool_that_asks_after_the_expiry_joins_the_press_that_runs(
    slow, chat_with_cards
) -> None:
    store, state, chat = chat_with_cards.store, chat_with_cards.state, chat_with_cards.chat
    await _ask(state, chat, wait_secs=0)
    card = store.get(store.pending(SLOT)[0]["id"])
    req = flow.find(state, card["params"]["request_id"])
    store.begin_step(card, revision=card["revision"], op=catalog.OP_APPLY, index=0)
    press = asyncio.ensure_future(cards.perform_card(state, card, by=BY_OWNER))
    await async_wait_until(lambda: req.acting, describe=lambda: f"press: {press}")
    req.expires_at = card["expires_at"] = 1.0
    out = await flow._wait(
        state, await flow.ask_owner(state, cards.CARRIER, _again(req)), cards.CARRIER, 0
    )
    assert (out["state"], out["request_id"]) == (flow.APPROVED, req.id) and "code" not in out
    slow.ends.set()
    assert (await press)[0] == 200


def _again(req: flow.OwnerRequest) -> flow.OwnerRequest:
    """The same question as *req*, asked by another call."""
    return dataclasses.replace(
        req, id="ba9876543210", card_id="", acting=False, answer=None, waiter=None, waiting=0
    )


@pytest.mark.asyncio
async def test_the_same_question_joins_an_old_card_whose_retry_is_pressed(chat_with_cards) -> None:
    store, state, chat = chat_with_cards.store, chat_with_cards.state, chat_with_cards.chat
    await _ask(state, chat, wait_secs=0)
    old = _refuse_its_press(store, store.pending(SLOT)[0])
    flow.settle(
        state, old["params"]["request_id"], flow.outcome(flow.REFUSED, "host.attach", code="busy")
    )
    store.begin_step(old, revision=old["revision"], op=catalog.OP_APPLY, index=0)
    rid = old["params"]["request_id"]
    asked = asyncio.ensure_future(_ask(state, chat, wait_secs=60))
    await async_wait_until(
        lambda: asked.done() or flow.find(state, rid).waiting == 1, describe=lambda: f"ask: {asked}"
    )
    assert (await cards.perform_card(state, old, by=BY_OWNER))[0] == 200
    out = await asked
    assert (out["state"], out["request_id"]) == (flow.DONE, rid)
    assert old["status"] == "applying" and len(store.pending(SLOT)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["together", "later", "after a restart"])
async def test_the_same_question_twice_is_one_card_that_both_tools_wait_on(
    chat_with_cards, second
) -> None:
    """Through the real proposal: the second ask draws the waiting card again at the end of
    the chat, and one yes answers both."""
    store, state, chat = chat_with_cards.store, chat_with_cards.state, chat_with_cards.chat
    if second != "together":
        first = await _ask(state, chat, wait_secs=0)
        assert first["state"] == flow.ASKED
        state._slots[SLOT].append("assistant", "a long reply after the card", "msg msg-a")
    if second == "after a restart":
        state.owner_action_requests.clear()
    asks = [asyncio.ensure_future(_ask(state, chat, wait_secs=60)) for _ in range(2)]
    await async_wait_until(
        lambda: any(a.done() for a in asks)
        or any(r.waiting == 2 for r in getattr(state, "owner_action_requests", {}).values()),
        describe=lambda: f"asks: {asks}",
    )
    (card,) = store.pending(SLOT)
    shown = [m for m in state._slots[SLOT].messages if m.get("role") == "card"]
    assert state._slots[SLOT].messages[-1] is shown[-1]
    (req,) = state.owner_action_requests.values()
    assert req.id == card["params"]["request_id"]
    assert await cards.CARRIER.still_open(state, req) is None
    assert (await cards.perform_card(state, card, by=BY_OWNER))[0] == 200
    outs = await asyncio.gather(*asks)
    assert [(o["state"], o["request_id"]) for o in outs] == [(flow.DONE, req.id)] * 2
    assert req.waiter is None
