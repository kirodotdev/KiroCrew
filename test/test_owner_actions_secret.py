"""The secret owner action: the pods' Kiro API key, typed by the owner into the card.

What is pinned: ``pod_sign_in.set_key`` asks only in the owner's dashboard chat, as an
``owner.action`` card whose step carries a typed fill; a channel conversation gets
``needs_dashboard`` and a sub-agent ``owner_absent``; no mode and no grant answers it; the
owner's press saves the key through the pod sign-in route's own decision, and the tool
reads ``{"saved": true}`` only; a planted key is in none of the tool's answer, the card
store's record, the audit rows, the transcript and the gateway log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
from kiro_crew.dashboard.handlers import agents, kas_login
from kiro_crew.dashboard.handlers import pod_sign_in as pod_route
from kiro_crew.owner_actions import callers, cards, grants, modes
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import Answerer
from kiro_crew.owner_actions.request_kinds import REQUEST_KINDS
from kiro_crew.testing.synthetic_credentials import synth

APP = "fleet-app"
TOOL = "fleet_key"
KIND = "pod_sign_in.set_key"
KEY = "ksk_" + synth(40, seed=11)
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
#: The machine owner's own press.
BY_OWNER = Answerer(caller="local-app", host_owner=True)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture()
def home(monkeypatch, tmp_path) -> SimpleNamespace:
    """A data home of its own and a recorded audit log, as the pod sign-in route tests use."""
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv(CRED_POD_KIRO_API_KEY, raising=False)
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kwargs: Any) -> None:
            rows.append(kwargs)

    monkeypatch.setattr(kas_login, "sel", lambda: _Sel())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    yield SimpleNamespace(path=crew, rows=rows)
    os.environ.pop(CRED_POD_KIRO_API_KEY, None)


class _Cards:
    """A card carrier that keeps the card it would raise, as the card store would."""

    name = "card"

    def __init__(self) -> None:
        self.cards: list[dict] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT

    async def ask(self, state: Any, req: flow.OwnerRequest) -> bool:
        from kiro_crew.change_card_owner_action import build_preview, clean_params

        params = clean_params(cards.card_params(req))
        out: dict[str, Any] = {}
        build_preview(params, {}, out)
        req.card_id = "card-1"
        self.cards.append(
            {
                "id": "card-1",
                "kind": "owner.action",
                "params": params,
                "preview": out,
                "slot_key": req.slot_key,
                "session_key": req.session_key,
            }
        )
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: flow.OwnerRequest) -> Any:
        return None


@pytest.fixture()
def env(monkeypatch) -> SimpleNamespace:
    carrier = _Cards()
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({KIND}))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [carrier])
    monkeypatch.setattr(flow, "DECIDERS", [grants.grant_decider, modes.mode_decider])
    monkeypatch.setattr(modes, "chat_mode", lambda state, chat: modes.MODE_YOLO)
    monkeypatch.setattr(grants, "store_for", lambda state: pytest.fail("a grant was read"))
    return SimpleNamespace(carrier=carrier, state=SimpleNamespace())


def _ask(env: SimpleNamespace, chat: callers.AskingChat = OWNER) -> dict:
    return _run(
        flow.handle(env.state, app=APP, tool=TOOL, kind=KIND, args={}, chat=chat, wait_secs=0)
    )


def test_the_key_is_asked_on_a_card_with_a_typed_field(env, home) -> None:
    out = _ask(env)
    assert out["state"] == flow.ASKED
    ((card,),) = [env.carrier.cards]
    (step,) = card["preview"]["apply"]
    assert step["fill"] == [{"field": "key", "source": "user"}]
    assert step["body"]["request_id"] == out["request_id"]
    assert "key" not in card["params"]["args"]


def test_a_channel_gets_needs_dashboard_and_a_sub_agent_owner_absent(env) -> None:
    out = _ask(env, callers.AskingChat(callers.CHANNEL, "telegram:1"))
    assert out["state"] == flow.REFUSED and out["code"] == flow.NEEDS_DASHBOARD
    out = _ask(env, callers.AskingChat(callers.ABSENT, "subagent:x"))
    assert out["state"] == flow.OWNER_ABSENT
    assert env.carrier.cards == []


def test_no_grant_covers_the_key() -> None:
    assert KIND not in grants.GRANTABLE
    assert modes.risk_of(KIND, {}, {}) == modes.OWNER_TYPES
    for mode in ("", modes.MODE_TRUST, modes.MODE_YOLO):
        assert modes.answers(mode, modes.OWNER_TYPES) is False


def test_the_press_saves_the_key_and_the_key_is_nowhere_else(env, home, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    asked = _ask(env)
    (card,) = env.carrier.cards
    status, body = _run(cards.perform_card(env.state, card, secret=KEY, by=BY_OWNER))
    assert status == 200, body
    assert body["owner_action"]["state"] == flow.DONE
    assert body["owner_action"]["result"] == {"saved": True}
    # Saved, through the pod sign-in route's own decision.
    assert KEY in (home.path / ".env").read_text(encoding="utf-8")
    assert pod_route.state().get("has_key") is True
    # And nowhere else.
    seen = json.dumps(
        [asked, body, card, home.rows, flow.find(env.state, asked["request_id"]).__dict__],
        default=str,
    )
    assert KEY not in seen
    assert KEY not in caplog.text


def test_a_save_that_raised_is_not_known_and_its_words_are_kept_nowhere(
    env, home, monkeypatch, caplog
) -> None:
    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        raise RuntimeError(f"cannot save {args['key']}")

    monkeypatch.setattr("kiro_crew.owner_actions.executor.perform", perform)
    caplog.set_level(logging.DEBUG)
    _ask(env)
    (card,) = env.carrier.cards
    status, body = _run(cards.perform_card(env.state, card, secret=KEY, by=BY_OWNER))
    assert status == 504 and body["code"] == flow.OUTCOME_UNKNOWN
    assert "raised RuntimeError" in caplog.text
    assert KEY not in caplog.text and KEY not in json.dumps(body)


def test_a_teammates_press_types_no_key(env, home) -> None:
    """Typing the pods' key is the machine owner's alone: a Shared Crew teammate's press on
    the card is refused, nothing is saved, and the refusal names the teammate."""
    _ask(env)
    (card,) = env.carrier.cards
    teammate = Answerer(caller="alice-sub", host_owner=False)
    status, body = _run(cards.perform_card(env.state, card, secret=KEY, by=teammate))
    assert status == 409 and body["code"] == "key_needs_owner", body
    assert body["owner_action"]["result"] == {"saved": False}
    assert not (home.path / ".env").exists()
    assert pod_route.state().get("has_key") is not True
    (row,) = [r for r in home.rows if r.get("outcome") == "denied"]
    assert row["caller"] == "alice-sub" and "via=card" in row["resources"]
    assert KEY not in json.dumps([body, home.rows], default=str)


def test_a_press_with_no_key_typed_saves_nothing(env, home) -> None:
    _ask(env)
    (card,) = env.carrier.cards
    status, body = _run(cards.perform_card(env.state, card, secret="", by=BY_OWNER))
    assert status == 400 and body["code"] == "invalid_argument"
    assert not (home.path / ".env").exists()


def test_the_line_says_what_the_key_does() -> None:
    line = REQUEST_KINDS[KIND].line({"has_key": True}, "Fleet")
    assert line.startswith("Fleet asks you to type a Kiro API key for pods")
    assert "replaces" in line


@pytest.mark.asyncio
async def test_the_perform_route_reads_the_typed_key_from_the_cards_step(
    env, home, monkeypatch, caplog
) -> None:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.change_card_owner_action import summary
    from kiro_crew.dashboard import change_cards
    from kiro_crew.dashboard.handlers import change_cards as card_route
    from kiro_crew.dashboard.handlers import owner_actions as route

    caplog.set_level(logging.DEBUG)
    asked = await flow.handle(
        env.state, app=APP, tool=TOOL, kind=KIND, args={}, chat=OWNER, wait_secs=0
    )
    (card,) = env.carrier.cards
    monkeypatch.setattr(card_route, "is_admitted_card_step", lambda request: True)
    noted: list[tuple] = []
    monkeypatch.setattr(
        change_cards,
        "card_store_for",
        lambda state: SimpleNamespace(
            get=lambda cid: card, add_result_data=lambda *a: noted.append(a)
        ),
    )

    @web.middleware
    async def read_first(request: web.Request, handler: Any) -> web.StreamResponse:
        await request.json()  # as the card hook reads it before the route
        # The machine owner's own dashboard request, as token auth publishes it.
        request["user"], request["app"] = "local-app", ""
        return await handler(request)

    app = web.Application(middlewares=[read_first])
    app["state"] = env.state
    app.router.add_post(route.PERFORM_PATH, route.api_owner_action_perform)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            route.PERFORM_PATH,
            json={"request_id": asked["request_id"], "key": KEY},
            headers={card_route.HEADER_CARD_ID: "card-1"},
        )
        text = await resp.text()
    assert resp.status == 200, text
    assert json.loads(text)["owner_action"]["result"] == {"saved": True}
    assert pod_route.state().get("has_key") is True
    # The card's summary names who pressed it.
    assert noted == [(card["id"], "answered_by", {"caller": "local-app", "owner": True})]
    transcript = summary(card["params"], "applied", noted[0][2])
    assert transcript.startswith("The owner (local-app) said yes")
    assert KEY not in text + transcript + json.dumps(home.rows) + caplog.text
