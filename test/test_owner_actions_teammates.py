"""Shared Crew teammates in owner actions: whose yes it is, and what only the machine owner does.

What is pinned: every action row and notice names who gave the yes, never a flat ``owner``:
the person who pressed the card (their dashboard user, as the Security Event Log names a card
answer), or for a grant, a mode or a question-free read the person who sent the asking turn
(``system`` for a turn no person sent), each with whether that is the machine owner.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from test_owner_actions_card import FACTS, _card

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.owner_actions import callers, executor, notes, request_kinds
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import SYSTEM, VIA_CARD, Actor, Answerer
from kiro_crew.shared_crew.attribution import author_stamp
from kiro_crew.shared_crew.identity import local_operator_principal
from kiro_crew.shared_crew.owner import owner_subject

TEAMMATE = "alice-sub"


def _request(user: str, **attrs: Any) -> Any:
    from kiro_crew.dashboard.handlers.change_cards import HEADER_CARD_ID

    app: Any = {"state": SimpleNamespace(owner_id="")}
    request = make_mocked_request(
        "POST", route.PERFORM_PATH, headers={HEADER_CARD_ID: "cc_1"}, app=app
    )
    request["user"], request["app"] = user, ""
    for key, value in attrs.items():
        request[key] = value
    return request


def test_a_request_names_its_user_and_whether_that_is_the_machine_owner() -> None:
    assert Answerer.of_request(_request("local-app")) == Answerer("local-app", True)
    assert Answerer.of_request(_request(TEAMMATE)) == Answerer(TEAMMATE, False)
    assert Answerer.of_request(_request("local-app", internal_auth=True)).host_owner is False
    assert Actor.on_page(_request(TEAMMATE)).host_owner is False


@pytest.fixture()
def pressed(monkeypatch) -> dict[str, Any]:
    """The perform route as a card step admitted it, with the action and its facts faked."""
    from kiro_crew.dashboard import change_cards
    from kiro_crew.dashboard.handlers import change_cards as card_route

    seen: dict[str, Any] = {"actors": [], "noted": []}
    card = _card()

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        seen["actors"].append(actor)
        return 201, {"ok": True, "job_id": "j1"}

    async def resolve(state: Any, args: dict, app: str) -> dict:
        return dict(FACTS)

    store = SimpleNamespace(
        get=lambda cid: card if cid == card["id"] else None,
        add_result_data=lambda *a: seen["noted"].append(a),
    )

    async def _approved(*_a: Any) -> bool:
        return True  # the owner approved the app's kind; a later press checks it again

    monkeypatch.setattr("kiro_crew.owner_actions.requests._may_ask", _approved)
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(executor, "perform", perform)
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    monkeypatch.setattr(card_route, "is_admitted_card_step", lambda request: True)
    monkeypatch.setattr(change_cards, "card_store_for", lambda state: store)
    seen["card"] = card
    return seen


def test_a_teammates_press_is_done_and_named_as_theirs(pressed) -> None:
    resp = asyncio.run(route.api_owner_action_perform(_request(TEAMMATE)))
    assert resp.status == 200
    (actor,) = pressed["actors"]
    assert (actor.via, actor.caller, actor.host_owner) == (VIA_CARD, TEAMMATE, False)
    ((card_id, key, by),) = pressed["noted"]
    assert (card_id, key, by) == ("cc_1", "answered_by", {"caller": TEAMMATE, "owner": False})
    # The line the asking chat's next turn reads names them too.
    line = catalog.result_summary(
        pressed["card"]["kind"], pressed["card"]["params"], "applied", "t", result={key: by}
    )
    assert line.startswith(f"Teammate {TEAMMATE} said yes, and it was done")


def test_the_machine_owners_press_is_named_by_their_own_user(pressed) -> None:
    assert asyncio.run(route.api_owner_action_perform(_request("local-app"))).status == 200
    (actor,) = pressed["actors"]
    assert (actor.caller, actor.host_owner) == ("local-app", True)


def _teammate_slot(**over: Any) -> SimpleNamespace:
    row = {"role": "user", "meta": {"author": author_stamp(local_operator_principal(TEAMMATE))}}
    slot = SimpleNamespace(
        turn_running=True,
        _turn_user_sent=True,
        _turn_owner_sent=False,
        _turn_row=row,
        messages=[row],
    )
    slot.__dict__.update(over)
    return slot


def test_a_yes_no_person_gave_names_who_sent_the_asking_turn(monkeypatch) -> None:
    slot = _teammate_slot()
    state = SimpleNamespace(get_slot=lambda key: slot if key == "s1" else None)
    teammate = callers.AskingChat(callers.NOT_OWNER, "dashboard:s1", "s1")
    by = callers.turn_sender(state, teammate)
    # A row's author stamp carries the principal id, never the subject.
    assert by == Answerer(local_operator_principal(TEAMMATE).id, False)
    owners = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
    assert callers.turn_sender(state, owners) == Answerer(owner_subject(), True)
    slot._turn_user_sent = False
    background = callers.AskingChat(callers.ABSENT, "dashboard:s1", "s1")
    assert callers.turn_sender(state, background) == SYSTEM
    # A sub-agent's call: the turn of the chat it runs for, here the machine owner's.
    slot.__dict__.update(_turn_user_sent=True, _turn_owner_sent=True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.files._subagent_parent_session_key",
        lambda st, key: "dashboard:s1",
    )
    monkeypatch.setattr("kiro_crew.dashboard.session_control.caller_slot_key", lambda st, key: "s1")
    child = callers.AskingChat(callers.ABSENT, "subagent:c1")
    # Named by the run's own origin: a run the owner's mode-following turn started.
    run = SimpleNamespace(
        id="c1",
        done=False,
        conversation_key="",
        started=1.0,
        root_session_key="dashboard:s1",
        app="",
        _deny_follows_chat_mode=True,
    )
    state.subagents = SimpleNamespace(_agents={"c1": run})
    assert callers.turn_sender(state, child) == Answerer(owner_subject(), True)
    # One a teammate's turn started is nobody's yes, whoever sends the chat's turn now.
    run._deny_follows_chat_mode = False
    assert callers.turn_sender(state, child) == SYSTEM


async def _yes() -> bool:
    return True


def test_a_yes_with_no_presser_runs_as_the_turns_sender(monkeypatch) -> None:
    seen: list[Actor] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        seen.append(actor)
        return 201, {"ok": True}

    monkeypatch.setattr(flow, "_may_ask", lambda app, kind, args: _yes())
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(executor, "perform", perform)
    req = flow.OwnerRequest(
        id="r1",
        kind="host.attach",
        app="fleet-app",
        tool="fleet_attach",
        args={"destination": "b@box", "port": 0, "label": ""},
        facts=dict(FACTS),
        line="",
        session_key="dashboard:s1",
        slot_key="s1",
        turn_by=Answerer("p_teammate", False),
    )
    asyncio.run(flow.run_now(SimpleNamespace(), req, "grant:g1"))
    asyncio.run(flow.run_now(SimpleNamespace(), req, VIA_CARD, by=Answerer("local-app", True)))
    assert [(a.via, a.caller, a.host_owner) for a in seen] == [
        ("grant:g1", "p_teammate", False),
        (VIA_CARD, "local-app", True),
    ]


@pytest.mark.parametrize(
    ("actor", "said"),
    [
        (Actor(VIA_CARD, TEAMMATE, False), f"Teammate {TEAMMATE} said yes on the dashboard"),
        (
            Actor("channel:telegram", "local-app", True),
            "The owner (local-app) said yes on telegram",
        ),
        (
            Actor("mode:yolo", "local-app", True),
            "The chat's yolo mode said yes on a turn sent by the owner (local-app)",
        ),
        (
            Actor("grant:g1", "system", False),
            "Standing grant g1 said yes on a turn sent by no person (system)",
        ),
    ],
)
def test_a_notice_names_who_said_yes_and_how(actor: Actor, said: str) -> None:
    assert notes.said_yes(actor) == said
    req = SimpleNamespace(id="r1", line="Restart.", kind="gateway.restart")
    assert notes.restart_text(req, actor).startswith(f"{notes.PREFIX} {said} (request r1)")


# ── a teammate's press in a Bot's chat ──


def _chat(key: str, *, bot: bool) -> Any:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.members import DM_SLOT_MODE

    slot = _ChatSlot(key)
    if bot:
        slot.mode = DM_SLOT_MODE
    return slot


def test_a_teammate_answers_in_a_session_and_never_in_a_bots_chat() -> None:
    from kiro_crew.owner_actions import cards

    slots = {"s1": _chat("s1", bot=False), "b1": _chat("b1", bot=True)}
    state = SimpleNamespace(get_slot=slots.get)
    restart = {**_card(), "params": {**_card()["params"], "kind": "gateway.restart"}}
    assert cards.teammate_refusal(state, {**restart, "slot_key": "s1"}) == ""
    assert cards.teammate_refusal(state, {**restart, "slot_key": "b1"}) == cards.BOT_CHAT_OWNER_ONLY
    # A chat that cannot be found is read as a Bot's: only the machine owner answers there.
    assert (
        cards.teammate_refusal(state, {**restart, "slot_key": "gone"}) == cards.BOT_CHAT_OWNER_ONLY
    )
    # The refusal is the owner action card's own: no other kind is touched here.
    assert cards.teammate_refusal(state, {**_card(), "kind": "secret.save", "slot_key": "b1"}) == ""


@pytest.mark.parametrize(
    "kind, refusal",
    [
        ("gateway.cutover", "CUTOVER_OWNER_ONLY"),
        ("host.attach", "HOSTS_OWNER_ONLY"),
        ("host.detach", "HOSTS_OWNER_ONLY"),
        ("host.check", ""),
    ],
)
def test_a_card_whose_route_is_owner_only_is_the_machine_owners_in_every_chat(
    kind: str, refusal: str
) -> None:
    from kiro_crew.owner_actions import cards

    slots = {"s1": _chat("s1", bot=False)}
    state = SimpleNamespace(get_slot=slots.get)
    card = {**_card(), "slot_key": "s1"}
    card["params"] = {**card["params"], "kind": kind}
    assert cards.teammate_refusal(state, card) == (getattr(cards, refusal) if refusal else "")


class _OneCard:
    """The card store as the hook reads it, holding one pending card."""

    def __init__(self, rec: dict[str, Any]) -> None:
        self.rec, self.aborted, self.begun = rec, 0, 0

    async def warm(self) -> None:
        return None

    def get(self, card_id: str) -> dict[str, Any]:
        return self.rec

    def snapshot(self, rec: dict[str, Any]) -> dict[str, Any]:
        return dict(rec)

    def begin_step(self, rec: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.begun += 1
        return {"replay": False, "step": {"method": "POST", "path": route.PERFORM_PATH}}

    def step_evidence(self, rec: dict[str, Any], op: str) -> list:
        return []

    def abort_step(self, rec: dict[str, Any]) -> None:
        self.aborted += 1

    async def flush(self, **_kw: Any) -> None:
        return None


async def _press(
    monkeypatch, rec: dict[str, Any], path: str, slots: dict[str, Any], user: str = TEAMMATE
) -> tuple[int, dict[str, Any], list[str], _OneCard]:
    """Press *rec*'s step on *path* through the real card hook, as a teammate by default."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import change_cards as card_route

    store = _OneCard({**rec, "revision": 1})
    ran: list[str] = []

    async def step(request: web.Request) -> web.Response:
        ran.append(request.path)
        return web.json_response({"ok": True})

    @web.middleware
    async def person(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"], request["app"] = user, ""
        return await handler(request)

    monkeypatch.setattr(card_route, "card_store_for", lambda state: store)
    monkeypatch.setattr(card_route, "match_step", lambda *a, **k: None)
    # A Shared Crew teammate passes the owner gate but is not the host owner.
    monkeypatch.setattr(card_route, "_is_owner_browser", lambda request: True)
    monkeypatch.setattr(card_route, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: None))
    app = web.Application(middlewares=[person, card_route.change_card_middleware])
    app["state"] = SimpleNamespace(owner_id="", get_slot=slots.get)
    app.router.add_post(path, step)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            path,
            json={"request_id": "0123456789ab"},
            headers={
                card_route.HEADER_CARD_ID: rec["id"],
                card_route.HEADER_CARD_OP: "apply",
                card_route.HEADER_CARD_STEP: "0",
                card_route.HEADER_CARD_REVISION: "1",
            },
        )
        body = await resp.json()
    return resp.status, body, ran, store


@pytest.mark.asyncio
async def test_the_card_hook_refuses_a_teammates_press_in_a_bots_chat(monkeypatch) -> None:
    from kiro_crew.owner_actions import cards

    slots = {"b1": _chat("b1", bot=True)}
    rec = {**_card(), "slot_key": "b1"}
    rec["params"] = {**rec["params"], "kind": "gateway.restart"}
    status, body, ran, store = await _press(monkeypatch, rec, route.PERFORM_PATH, slots)
    assert (status, body["code"], body["error"]) == (403, "owner_only", cards.BOT_CHAT_OWNER_ONLY)
    # Nothing ran, and the card stays for the machine owner to answer.
    assert ran == [] and store.aborted == 1


# ── standing grants: made by the machine owner, ended or read by a teammate ──


def _grant_card(slot_key: str) -> dict[str, Any]:
    from kiro_crew.change_card_owner_kinds import KIND_GRANT

    return {"id": "cc_g", "kind": KIND_GRANT, "slot_key": slot_key, "params": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize("slot_key", ["s1", "b1"])
async def test_a_teammates_press_on_a_grant_card_is_refused_in_every_chat(
    monkeypatch, slot_key: str
) -> None:
    from kiro_crew.owner_actions import cards

    slots = {"s1": _chat("s1", bot=False), "b1": _chat("b1", bot=True)}
    rec = _grant_card(slot_key)
    status, body, ran, store = await _press(monkeypatch, rec, route.GRANTS_PATH, slots)
    assert (status, body["code"], body["error"]) == (403, "owner_only", cards.GRANT_OWNER_ONLY)
    assert ran == [] and store.aborted == 1


@pytest.mark.asyncio
async def test_a_grant_cards_plan_is_refused_in_the_grants_own_words(monkeypatch) -> None:
    from kiro_crew.owner_actions import cards
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(teammate_access, "is_shared_crew_teammate", lambda _request: True)
    step = {"method": "POST", "path": route.GRANTS_PATH, "body": {}}
    rec = {**_grant_card("s1"), "plan": {"apply": [step]}}
    slots = {"s1": _chat("s1", bot=False)}
    status, body, ran, _store = await _press(monkeypatch, rec, route.GRANTS_PATH, slots)
    assert (status, body["code"], body["error"]) == (403, "owner_only", cards.GRANT_OWNER_ONLY)
    assert ran == []


def test_only_the_grant_card_is_the_machine_owners_alone() -> None:
    from kiro_crew.change_card_owner_kinds import KIND_REVOKE
    from kiro_crew.owner_actions import cards

    state = SimpleNamespace(get_slot={"s1": _chat("s1", bot=False)}.get)
    assert cards.teammate_refusal(state, _grant_card("s1")) == cards.GRANT_OWNER_ONLY
    # Ending a grant only narrows what answers for the owner: a teammate may.
    revoke = {**_grant_card("s1"), "kind": KIND_REVOKE}
    assert cards.teammate_refusal(state, revoke) == ""


@pytest.mark.asyncio
async def test_a_teammate_reads_and_ends_grants_and_the_row_names_them(
    monkeypatch, tmp_path
) -> None:
    """Reading and revoking only narrow what answers for the owner, so the owner gate's
    teammate admission is all they need; the revoke row names the teammate."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.owner_actions import grants
    from kiro_crew.shared_crew import teammate_access

    rows: list[dict] = []
    monkeypatch.setattr(
        teammate_access, "is_shared_crew_teammate", lambda request: request["user"] == TEAMMATE
    )
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **k: rows.append(k))
    )
    store = grants.GrantStore(tmp_path / grants.STORE_NAME, key_source=lambda: b"k" * 32)
    made = store.add("fleet-app", "host.attach", {"destination": "*.lab"}, 30, None)

    @web.middleware
    async def teammate(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"], request["app"] = TEAMMATE, ""
        return await handler(request)

    app = web.Application(middlewares=[teammate])
    app["state"] = SimpleNamespace(owner_id="", owner_action_grants=store)
    app.router.add_get(route.GRANTS_PATH, route.api_owner_action_grants)
    app.router.add_post(route.REVOKE_PATH, route.api_owner_action_revoke)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get(route.GRANTS_PATH)
        assert listed.status == 200
        assert [g["id"] for g in (await listed.json())["grants"]] == [made["id"]]
        ended = await client.post(route.REVOKE_PATH, json={"id": made["id"]})
        assert ended.status == 200 and (await ended.json())["revoked"] == 1
    assert store.live() == []
    (row,) = [r for r in rows if r.get("operation") == "owner_action.revoke"]
    assert row["caller"] == TEAMMATE and row["outcome"] == "success"


# ── the request row: the transport and who sent the turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat_kind", "sent_by", "owner"),
    [(callers.NOT_OWNER, None, "no"), (callers.OWNER_CHAT, "owner-subject", "yes")],
    ids=["a teammates turn", "the owners turn"],
)
async def test_the_request_row_names_the_transport_and_who_sent_the_turn(
    monkeypatch, chat_kind: str, sent_by: Any, owner: str
) -> None:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    rows: list[dict] = []
    slot = _teammate_slot()
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **k: rows.append(k))
    )
    monkeypatch.setattr("kiro_crew.shared_crew.owner.owner_subject", lambda: "owner-subject")
    monkeypatch.setattr(route, "_tool_app", lambda name: ("fleet-app", True))
    monkeypatch.setattr(route, "approval_wait_limit", lambda: 60.0)

    async def asking(_request: Any) -> callers.AskingChat:
        return callers.AskingChat(chat_kind, "dashboard:s1", "s1")

    monkeypatch.setattr(callers, "asking_chat", asking)

    @web.middleware
    async def internal(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app["state"] = SimpleNamespace(get_slot=lambda key: slot if key == "s1" else None)
    app.router.add_post(route.REQUEST_PATH, route.api_owner_action_request)
    body = {"tool": "fleet_attach", "request": {"kind": "host.attach", "args": {}}, "wait_secs": 0}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(route.REQUEST_PATH, json=body)).status == 200
        # A refusal before the flow names them too.
        assert (await client.post(route.REQUEST_PATH, json={"tool": 1})).status == 400
    who = sent_by or local_operator_principal(TEAMMATE).id
    assert len(rows) == 2
    for row in rows:
        assert row["caller"] == "kirocrew-core" and row["operation"] == "owner_action.request"
        assert row["resources"].endswith(f" sent_by={who} owner={owner}")
