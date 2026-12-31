"""A secret or a credential never rides an owner action's arguments or facts.

What is pinned: core refuses a request whose arguments hold a key named like a secret, or
whose arguments or facts hold a recognizable credential, before any grant, mode, carrier
or action sees it; and a manifest cannot declare such a name.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

import pytest
from aiohttp import web

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_owner_action as card_kind
from kiro_crew.apps import owner_actions_manifest as block_mod
from kiro_crew.apps.owner_actions_sdk import AppOwnerActionsSDK
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.owner_actions import callers
from kiro_crew.owner_actions import requests as flow
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "fleet-app"
TOOL = "fleet_tool"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
BUILD = {
    "name": "main.pull_build",
    "verb": "build",
    "object": "main in its checkout",
    "risk": "low",
    "route": "/owner-actions/pull-build",
    "args": ["checkout"],
    "facts": ["checkout"],
}
BLOCK = {"kinds": ["main.pull_build"], "own": [BUILD]}

Route = Callable[[dict[str, Any]], Awaitable[web.Response]]


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _checked(body: dict[str, Any]) -> web.Response:
    return web.json_response({"facts": {"checkout": "/w/main"}})


async def _done(body: dict[str, Any]) -> web.Response:
    return web.json_response({"ok": True})


class _Registry:
    """One in-gateway app whose ``check`` and ``perform`` answers a test sets."""

    def __init__(self) -> None:
        self.check: Route = _checked
        self.perform: Route = _done
        self.phases: list[str] = []

    def serves(self, app: str, method: str, path: str) -> bool:
        return app == APP and method == "POST" and path == BUILD["route"]

    async def call_owner_action(self, app: str, path: str, request: Any) -> web.Response:
        body = await AppOwnerActionsSDK(app).call_of(request)
        assert body is not None
        self.phases.append(body["phase"])
        return await (self.check if body["phase"] == "check" else self.perform)(body)


class _Carrier:
    name = "fake"

    def __init__(self) -> None:
        self.asked: list[flow.OwnerRequest] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT

    async def ask(self, state: Any, req: Any) -> bool:
        req.card_id = "card-1"
        self.asked.append(req)
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: Any) -> Any:
        return None


@pytest.fixture()
def app_env(monkeypatch) -> SimpleNamespace:
    from kiro_crew.apps import hooks_integration, manager

    registry = _Registry()
    manifest = SimpleNamespace(extra={"ownerActions": BLOCK}, displayName="Fleet")
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: manifest if name == APP else None)
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: name == APP)
    monkeypatch.setattr(hooks_integration, "get_route_registry", lambda: registry)
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset(BLOCK["kinds"]))
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    carrier = _Carrier()
    monkeypatch.setattr(flow, "CARRIERS", [carrier])
    monkeypatch.setattr(flow, "DECIDERS", [])
    return SimpleNamespace(registry=registry, carrier=carrier, state=SimpleNamespace())


CHANNEL = callers.AskingChat(callers.CHANNEL, "telegram:k:direct:7", "s7")


def _ask(env: Any, args: Any, chat: callers.AskingChat = OWNER) -> dict[str, Any]:
    return _run(
        flow.handle(
            env.state, app=APP, tool=TOOL, kind=BUILD["name"], args=args, chat=chat, wait_secs=0
        )
    )


def _watch(env: Any, monkeypatch) -> list[str]:
    """Every surface that could see the request: a decider (a grant or a mode) and a
    carrier for the owner's chat and for a channel."""
    seen: list[str] = []

    async def decider(state: Any, req: Any, chat: Any) -> str:
        seen.append("decider")
        return ""

    class _Channel:
        name = "channel"

        def serves(self, chat: callers.AskingChat) -> bool:
            return chat.kind == callers.CHANNEL

        async def ask(self, state: Any, req: Any) -> bool:
            seen.append("channel")
            return True

    monkeypatch.setattr(flow, "DECIDERS", [decider])
    monkeypatch.setattr(flow, "CARRIERS", [env.carrier, _Channel()])
    return seen


# ── the request's arguments ──


@pytest.mark.parametrize("chat", [OWNER, CHANNEL], ids=["owner-chat", "channel"])
@pytest.mark.parametrize(
    "args",
    [{"checkout": {"password": "hunter2"}}, {"checkout": ["a", {"Token": "hunter2"}]}],
    ids=["nested-key", "key-in-list"],
)
def test_a_secret_named_argument_is_refused_before_anyone_sees_it(
    app_env, monkeypatch, chat, args
) -> None:
    seen = _watch(app_env, monkeypatch)
    out = _ask(app_env, args, chat)
    assert out["state"] == flow.REFUSED and out["code"] == flow.INVALID_ARGUMENT
    assert "hunter2" not in json.dumps(out)
    assert seen == [] and app_env.carrier.asked == [] and app_env.registry.phases == []


@pytest.mark.parametrize("chat", [OWNER, CHANNEL], ids=["owner-chat", "channel"])
def test_a_credential_in_the_arguments_is_refused_before_anyone_sees_it(
    app_env, monkeypatch, chat
) -> None:
    token = github_classic()
    seen = _watch(app_env, monkeypatch)
    out = _ask(app_env, {"checkout": token}, chat)
    assert out["state"] == flow.REFUSED and out["code"] == flow.INVALID_ARGUMENT
    assert token not in json.dumps(out)
    assert seen == [] and app_env.carrier.asked == []
    assert "perform" not in app_env.registry.phases


@pytest.mark.parametrize(
    "facts",
    [{"checkout": {"password": "x"}}, {"checkout": "token " + github_classic()}],
    ids=["secret-name", "credential"],
)
def test_a_check_answer_carrying_a_secret_is_refused(app_env, monkeypatch, facts) -> None:
    async def leaky(body: dict[str, Any]) -> web.Response:
        return web.json_response({"facts": facts})

    app_env.registry.check = leaky
    seen = _watch(app_env, monkeypatch)
    out = _ask(app_env, {"checkout": "main"}, CHANNEL)
    assert out["state"] == flow.REFUSED and out["code"] == flow.INVALID_ARGUMENT
    assert github_classic() not in json.dumps(out)
    assert seen == [] and "perform" not in app_env.registry.phases


@pytest.mark.parametrize("field", ["args", "facts"])
def test_a_manifest_that_names_a_secret_argument_or_fact_fails_to_parse(field) -> None:
    decl = {**BUILD, field: ["checkout", "password"]}
    block = block_mod.parse({"kinds": [decl["name"]], "own": [decl]})
    assert any("names a secret" in e for e in block.errors), block.errors
    assert block.app_kind(decl["name"]) is None


# ── an app's answers ──


# ── text Python could not decode ──


def _proposed(store: CardStore, params: dict[str, Any]) -> dict[str, Any]:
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
