"""Owner actions: where a channel question is asked, a teammate's Decline, and credentials.

What is pinned: a channel question is asked only in a conversation the channel's owner is
in; a teammate cannot Decline the owner's own question; a press on changed facts that
posted a new card tells the tool not to ask again; and a credential in the raw arguments or
in a fact past the shown cut is never echoed.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_owner_actions_card import _card
from test_owner_actions_teammates import TEAMMATE, _chat, _request, pressed  # noqa: F401

from kiro_crew.owner_actions import callers, cards, request_kinds
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import Answerer
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "fleet-app"
TOKEN = github_classic()
FACTS = {"destination": "b@box", "user": "builder"}


def _decl(name: str, *facts: str) -> Any:
    """An app kind's declaration, as far as its facts are read."""
    fields = {"name": name, "facts": list(facts)}
    return SimpleNamespace(**fields, declaration=lambda: fields)


def _req(**over: Any) -> flow.OwnerRequest:
    fields: dict[str, Any] = {
        "id": "0123456789ab",
        "kind": "host.attach",
        "app": APP,
        "tool": "fleet_attach",
        "args": {"destination": "b@box"},
        "facts": dict(FACTS),
        "line": "Fleet asks to attach b@box.",
        "session_key": "dashboard:s1",
        "slot_key": "s1",
        "app_label": "Fleet",
    }
    fields.update(over)
    return flow.OwnerRequest(**fields)


# ── the owner must be in the conversation asked ──


def test_telegram_asks_no_peer_but_the_owner_in_their_private_chat() -> None:
    from telegram_helpers import _dispatcher

    from kiro_crew.telegram.dispatch import spawn_approval

    d, cli, _sess = _dispatcher({7, 8})
    d._live_cfg().telegram.owner_user_id = 7
    key = d._session_key(("direct", "8"))
    assert asyncio.run(spawn_approval.deliver_owner_question(d, "r1", "line", key)) is None
    assert cli.sent == []
    assert spawn_approval._owner_can_answer(d, d._session_key(("direct", "7"))) is True


def test_discord_asks_no_peer_but_the_owner_on_a_direct_route() -> None:
    from test_discord_spawn_approval_delivery import _dispatcher

    from kiro_crew.discord import transport_dispatch_spawn_approval as spawn_approval

    d, cli, _ = _dispatcher({"u1", "u2"})
    d._live_cfg().discord.owner_id = "u1"
    key = d._session_key("u2")
    assert asyncio.run(spawn_approval.deliver_owner_question(d, "r1", "line", key)) is None
    assert getattr(cli, "sent", []) == []
    assert spawn_approval._owner_can_answer(d, d._session_key("u1")) is True


# ── a press on changed facts that posted a new card ──


def _spec(run: Any = None, facts: Any = None) -> Any:
    async def resolve(state: Any, args: dict, app: str) -> dict:
        return dict(facts if facts is not None else FACTS)

    return SimpleNamespace(
        resolve=resolve,
        secret="",
        run=run,
        question=True,
        line=lambda f, label: f"{label} asks again.",
    )


def test_a_new_card_on_changed_facts_tells_the_tool_not_to_ask_again(monkeypatch) -> None:
    async def spec_of(app: str, kind: str) -> Any:
        return _spec(facts={**FACTS, "user": "root"})

    async def ask(self: Any, state: Any, req: Any) -> bool:
        req.card_id = "cc_2"
        return True

    monkeypatch.setattr(cards, "spec_of", spec_of)
    monkeypatch.setattr(cards.CardCarrier, "ask", ask)
    card = {**_card(), "params": {**_card()["params"], "facts": dict(FACTS)}}
    status, body = asyncio.run(
        cards.perform_card(SimpleNamespace(), card, by=Answerer("local-app", True))
    )
    answer = body["owner_action"]
    assert status == 409 and answer["retry_card_id"] == "cc_2"
    assert answer["error"] != flow.sentence(flow.FACTS_CHANGED)
    assert answer["error"].endswith("do not ask again.") and body["error"] == answer["error"]


# ── a teammate's Decline ──


class _Store:
    def __init__(self, rec: dict[str, Any]) -> None:
        self.rec, self.cancelled = rec, 0

    async def warm(self) -> None:
        return None

    def get(self, card_id: str) -> dict[str, Any]:
        return self.rec

    def snapshot(self, rec: dict[str, Any]) -> dict[str, Any]:
        return dict(rec)

    def cancel(self, rec: dict[str, Any], revision: Any) -> None:
        self.cancelled += 1


async def _card_route(monkeypatch, path: str, rec: dict[str, Any]) -> tuple[int, dict, _Store]:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import change_cards as card_route

    store = _Store({**rec, "status": "pending", "revision": 1})

    async def owner(request: Any, operation: str) -> None:
        return None

    monkeypatch.setattr(card_route, "_require_owner", owner)
    monkeypatch.setattr(card_route, "_store", lambda request: store)
    monkeypatch.setattr(card_route, "_is_host_owner_browser", lambda request: False)
    monkeypatch.setattr(card_route, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: None))
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="", get_slot={"b1": _chat("b1", bot=True)}.get)
    app.router.add_post("/api/cards/{card_id}/cancel", card_route.api_cards_cancel)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            path.format(id=rec["id"]), json={"revision": 1, "params": rec["params"]}
        )
        body = await resp.json()
    return resp.status, body, store


@pytest.mark.asyncio
async def test_a_teammate_cannot_decline_the_owners_question_in_a_bots_chat(monkeypatch) -> None:
    rec = {**_card(), "slot_key": "b1"}
    status, body, store = await _card_route(monkeypatch, "/api/cards/{id}/cancel", rec)
    assert (status, body["code"]) == (403, "owner_only") and store.cancelled == 0


# ── credentials never echoed ──


def test_a_credential_in_the_raw_arguments_is_refused_before_any_check(monkeypatch) -> None:
    from kiro_crew.cloud import ssh_pod_transport

    def never(argv: list[str]) -> Any:
        raise AssertionError("the destination reached ssh")

    monkeypatch.setattr(ssh_pod_transport, "_local_call", never)
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({"host.attach"}))
    out = asyncio.run(
        flow.handle(
            SimpleNamespace(),
            app=APP,
            tool="fleet_attach",
            kind="host.attach",
            args={"destination": "a@b@" + TOKEN},
            chat=callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1"),
            wait_secs=0,
        )
    )
    assert out["code"] == flow.INVALID_ARGUMENT and TOKEN not in json.dumps(out)


def test_a_credential_past_the_shown_cut_of_a_fact_is_refused() -> None:
    from kiro_crew.owner_actions import app_kinds

    decl = _decl("do", "detail")
    with pytest.raises(request_kinds.BadRequest) as exc:
        app_kinds.facts_of(decl, {"facts": {"detail": "x" * 85 + " " + TOKEN}})
    assert exc.value.code == flow.INVALID_ARGUMENT and TOKEN[:12] not in exc.value.error


def test_a_list_fact_that_changed_past_the_shown_cut_has_another_digest() -> None:
    from kiro_crew.owner_actions import app_kinds

    decl = _decl("discard", "files")
    stem = "src/" + "a" * 150
    one = app_kinds.facts_of(decl, {"facts": {"files": [stem + "/one.py"]}})["files"]
    two = app_kinds.facts_of(decl, {"facts": {"files": [stem + "/two.py"]}})["files"]
    assert one["names"] == two["names"]
    assert one["digest"] != two["digest"]


def test_a_long_fact_that_changed_past_the_shown_cut_no_longer_compares_equal() -> None:
    from kiro_crew.owner_actions import app_kinds

    decl = _decl("cutover", "checkout")
    stem = "/srv/work/" + "a" * 150
    one = app_kinds.facts_of(decl, {"facts": {"checkout": stem + "/one"}})["checkout"]
    two = app_kinds.facts_of(decl, {"facts": {"checkout": stem + "/two"}})["checkout"]
    assert one != two
    assert app_kinds.facts_of(decl, {"facts": {"checkout": "/short"}})["checkout"] == "/short"
