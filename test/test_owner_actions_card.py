"""The ``owner.action`` card: core's line, its one step, and a press that acts on what it showed.

What is pinned: the card's parameters are checked (a request id, a kind that asks, plain app
and tool names) and an agent cannot propose the kind; its title is core's line rebuilt from
the kind and the facts, and its one step is ``POST /api/owner-actions/perform`` with the
request id; it expires an hour after it was raised; the perform route runs only as an
admitted card step (``card_required``); a press resolves the facts again and acts only when
they equal the card's (``facts_changed`` otherwise, with a fresh card in the same chat); a
press after the tool stopped waiting still acts; the tool still waiting gets the outcome; a
second press is ``already_answered``; a cancelled card reads as the owner's no; and the
asking chat's next turn reads how the card ended.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_owner_action as card_kind
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.owner_actions import callers, cards, executor, request_kinds
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import VIA_CARD, Answerer

APP = "fleet-app"
#: The machine owner's own press.
BY_OWNER = Answerer(caller="local-app", host_owner=True)
FACTS = {
    "destination": "b@box",
    "port": 0,
    "user": "builder",
    "hostname": "box",
    "host_key_checked": True,
    "via_proxy": False,
}


def _params(**over: Any) -> dict[str, Any]:
    p = {
        "request_id": "0123456789ab",
        "kind": "host.attach",
        "app": APP,
        "app_label": "Fleet",
        "tool": "fleet_attach",
        "args": {"destination": "b@box", "port": 0, "label": ""},
        "facts": dict(FACTS),
    }
    p.update(over)
    return p


def _card(**over: Any) -> dict[str, Any]:
    return {
        "id": "cc_1",
        "kind": card_kind.KIND_OWNER_ACTION,
        "slot_key": "s1",
        "session_key": "dashboard:s1",
        "params": _params(**over),
    }


# ── the kind ──


def test_the_card_parameters_are_checked() -> None:
    assert catalog.validate_params(card_kind.KIND_OWNER_ACTION, _params()) == _params()
    for bad in (
        {"request_id": "nope"},
        {"kind": "host.check"},
        {"kind": "host.unknown"},
        {"app": "Fleet App"},
        {"extra": 1},
    ):
        with pytest.raises(catalog.CardCatalogError):
            catalog.validate_params(card_kind.KIND_OWNER_ACTION, _params(**bad))


def test_an_agent_cannot_propose_the_kind() -> None:
    assert card_kind.KIND_OWNER_ACTION in catalog.GATEWAY_RESOLVED_KINDS
    assert card_kind.KIND_OWNER_ACTION not in {k["id"] for k in catalog.list_kinds()}


def test_the_attach_card_says_its_risk_once_and_the_step_names_the_request() -> None:
    out: dict[str, Any] = {}
    card_kind.build_preview(_params(), {}, out)
    # An attach card says what attaching does once: the ssh facts are rows, and the risk
    # sentence is the body's (in the owner's language), not the title's too.
    assert out["title"] == "Let Fleet run a pod, a copy of Kiro Crew that does its work, on b@box."
    assert "can read and change" not in out["title"]
    rows = {c["label"]: c["after"] for c in out["changes"]}
    assert rows["App"] == "Fleet" and rows["SSH user"] == "builder"
    assert "Host key checked" in rows and "Asked by" not in rows
    assert card_kind.line(_params()).endswith(
        "A pod there runs as builder and can read and change that user's files."
    )
    assert out["apply"] == [
        {"method": "POST", "path": card_kind.PERFORM_ROUTE, "body": {"request_id": "0123456789ab"}}
    ]
    assert out["risk"] == "code_exec" and ("POST", card_kind.PERFORM_ROUTE) in catalog.HOOKED_ROUTES
    assert ("POST", card_kind.PERFORM_ROUTE) not in catalog.MEMORY_ROUTES


def test_the_attach_risk_sentence_is_at_most_fourteen_words() -> None:
    assert len(request_kinds.ATTACH_RISK.split()) <= 14


def test_the_card_expires_after_an_hour_and_others_keep_their_day() -> None:
    assert catalog.card_ttl_seconds(card_kind.KIND_OWNER_ACTION, 86400.0) == 3600.0
    assert catalog.card_ttl_seconds(catalog.KIND_SECRET_SAVE, 86400.0) == 86400.0


def test_the_next_turn_reads_how_the_card_ended(monkeypatch) -> None:
    title = card_kind.line(_params())

    def kind_for(app: str, kind: str) -> Any:
        raise AssertionError("the summary read the kind again")

    # The line the card showed, as saved: never one the app declared since, and no
    # manifest read on the event loop.
    monkeypatch.setattr(request_kinds, "kind_for", kind_for)
    assert catalog.result_summary(card_kind.KIND_OWNER_ACTION, _params(), "applied", title) == (
        f"The owner said yes, and it was done: {title}"
    )
    assert catalog.result_summary(
        card_kind.KIND_OWNER_ACTION, _params(), "cancelled", "Fleet asks to discard wt-1."
    ) == ("The owner did not say yes, so nothing was done: Fleet asks to discard wt-1.")


# ── the carrier ──


def test_the_carrier_raises_the_card_in_the_asking_chat(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    async def propose(state: Any, slot_key: str, sk: str, **kw: Any) -> dict:
        seen.update(slot_key=slot_key, sk=sk, **kw)
        return {"id": "cc_9"}

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.change_cards_propose.propose_in_slot", propose
    )
    req = cards._request_from_card(_card())
    req.card_id = ""
    assert asyncio.run(cards.CARRIER.ask(SimpleNamespace(), req)) is True
    assert req.card_id == "cc_9" and seen["slot_key"] == "s1" and seen["sk"] == "dashboard:s1"
    assert seen["kind"] == card_kind.KIND_OWNER_ACTION and seen["params"] == _params()
    assert cards.CARRIER.serves(callers.AskingChat(callers.OWNER_CHAT, "k", "s1"))
    assert not cards.CARRIER.serves(callers.AskingChat(callers.CHANNEL, "telegram:x"))


@pytest.mark.parametrize(
    "rec,state,code",
    [
        ({"status": "cancelled", "result": {"declined": True}}, "declined", None),
        ({"status": "cancelled"}, "owner_no_answer", "card_closed"),
        ({"status": "expired"}, "owner_no_answer", "card_closed"),
        ({"status": "pending"}, None, None),
    ],
)
def test_a_card_is_the_owners_no_only_when_they_declined_it(monkeypatch, rec, state, code) -> None:
    store = SimpleNamespace(get=lambda cid: rec, committed=lambda cid: True)
    monkeypatch.setattr("kiro_crew.dashboard.change_cards.card_store_for", lambda _state: store)
    req = cards._request_from_card(_card())
    ended = asyncio.run(cards.CARRIER.still_open(SimpleNamespace(), req))
    assert (ended and ended["state"], ended and ended.get("code")) == (state, code)


# ── the press ──


@pytest.fixture()
def acting(monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        calls.append((kind, args, actor))
        return 201, {"ok": True, "job_id": "j1"}

    async def resolve(state: Any, args: dict, app: str) -> dict:
        return dict(resolved)

    async def _approved(*_a: Any) -> bool:
        return True  # the owner approved the app's kind; a later press checks it again

    monkeypatch.setattr("kiro_crew.owner_actions.requests._may_ask", _approved)
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    resolved = dict(FACTS)
    monkeypatch.setattr(executor, "perform", perform)
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    calls.append(resolved)
    return calls


def test_a_press_acts_on_what_the_card_showed_and_answers_the_waiting_tool(acting) -> None:
    state = SimpleNamespace()

    async def scenario() -> tuple[tuple[int, dict], dict]:
        req = cards._request_from_card(_card())
        flow.remember(state, req)
        req.waiter = asyncio.get_running_loop().create_future()
        answer = await cards.perform_card(state, _card(), by=BY_OWNER)
        return answer, await req.waiter

    (status, body), waited = asyncio.run(scenario())
    assert status == 200 and body["owner_action"]["state"] == flow.DONE
    assert waited["state"] == flow.DONE and waited["via"] == VIA_CARD
    _kind, args, actor = acting[1]
    assert args["acknowledged"] is True and args["app"] == APP and actor.via == VIA_CARD


def test_a_late_press_still_acts(acting) -> None:
    status, body = asyncio.run(cards.perform_card(SimpleNamespace(), _card(), by=BY_OWNER))
    assert status == 200 and body["owner_action"]["result"]["job_id"] == "j1"


def test_a_changed_fact_refuses_and_asks_again(acting, monkeypatch) -> None:
    acting[0]["user"] = "root"
    asked: list[flow.OwnerRequest] = []

    async def ask(self: Any, state: Any, req: flow.OwnerRequest) -> bool:
        asked.append(req)
        req.card_id = "cc_2"
        return True

    monkeypatch.setattr(cards.CardCarrier, "ask", ask)
    state = SimpleNamespace()
    status, body = asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))
    assert status == 409 and body["code"] == flow.FACTS_CHANGED and len(acting) == 1
    (fresh,) = asked
    assert fresh.facts["user"] == "root" and "runs as root" in fresh.line
    assert body["owner_action"]["retry_card_id"] == "cc_2"
    assert body["owner_action"]["retry_request_id"] == fresh.id != "0123456789ab"


def test_a_second_press_is_already_answered(acting) -> None:
    state = SimpleNamespace()
    req = cards._request_from_card(_card())
    flow.remember(state, req)
    assert asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))[0] == 200
    status, body = asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))
    assert status == 409 and body["code"] == cards.ALREADY_ANSWERED and len(acting) == 2


def test_another_kind_of_card_performs_nothing(acting) -> None:
    status, body = asyncio.run(
        cards.perform_card(SimpleNamespace(), {**_card(), "kind": "secret.save"}, by=BY_OWNER)
    )
    assert status == 403 and body["code"] == cards.CARD_REQUIRED and len(acting) == 1


@pytest.mark.asyncio
async def test_the_perform_route_runs_only_as_an_admitted_card_step(monkeypatch) -> None:
    app = web.Application()
    app["state"] = SimpleNamespace()
    request = make_mocked_request("POST", route.PERFORM_PATH, app=app)
    resp = await route.api_owner_action_perform(request)
    assert resp.status == 403 and b"card_required" in resp.body
